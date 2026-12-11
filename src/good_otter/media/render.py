"""Assemble a 1080x1920 H.264 master. This module does not call a social network."""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from good_otter.agents.base import Boundary
from good_otter.db.models import MediaAsset, PipelineRun, Script, Storyboard, StoryboardScene, Video
from good_otter.db.session import get_session
from good_otter.media.providers import license_ok
from good_otter.media.store import StoreUnavailable, get_store
from good_otter.pipeline.results import StageContext, StageResult, StageStatus

WIDTH = 1080
HEIGHT = 1920


@dataclass(frozen=True)
class RenderSummary:
    blocked_reason: str | None = None
    rejected_reason: str | None = None
    music_omitted: bool = True


class VideoRenderingService(Boundary):
    name = "video_rendering"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = render_video(session, ctx.run_id)
            if summary.blocked_reason is None and summary.rejected_reason is None:
                session.commit()
            else:
                session.rollback()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        if summary.blocked_reason is not None:
            return StageResult(status=StageStatus.BLOCKED, reason=summary.blocked_reason)
        if summary.rejected_reason is not None:
            return StageResult(status=StageStatus.REJECTED, reason=summary.rejected_reason)
        flag = "omitted" if summary.music_omitted else "included"
        return StageResult(status=StageStatus.COMPLETED, reason=f"music_{flag}")


def render_video(session: Session, run_id) -> RenderSummary:
    run = session.get(PipelineRun, run_id)
    if run is None:
        return RenderSummary(blocked_reason="run_not_found")
    scenes = _scenes(session, run.id)
    if not scenes:
        return RenderSummary(blocked_reason="storyboard_required")
    assets = list(session.scalars(select(MediaAsset).where(MediaAsset.run_id == run.id)).all())
    voice = _one(assets, "voiceover")
    if voice is None or any(_scene_asset(assets, scene.id) is None for scene in scenes):
        return RenderSummary(blocked_reason="missing_assets")
    pictures = [_scene_asset(assets, scene.id) for scene in scenes]
    if voice is None or any(picture is None for picture in pictures):
        return RenderSummary(blocked_reason="missing_assets")
    if not license_ok(voice.license_kind, voice.license_ref) or any(
        not license_ok(picture.license_kind, picture.license_ref) for picture in pictures if picture is not None
    ):
        return RenderSummary(rejected_reason="empty_license")
    music = _licensed_music(assets)
    try:
        store = get_store()
        voice_bytes = store.get(voice.object_key)
        picture_bytes = [store.get(picture.object_key) for picture in pictures if picture is not None]
        music_bytes = store.get(music.object_key) if music is not None else None
    except StoreUnavailable:
        return RenderSummary(blocked_reason="missing_object_store")
    duration_ms = sum(scene.duration_ms for scene in scenes)
    try:
        master, thumbnail, subtitles = _encode(
            scenes,
            picture_bytes,
            voice_bytes,
            music_bytes,
            [scene.duration_ms for scene in scenes],
        )
    except RenderFailed:
        return RenderSummary(blocked_reason="render_failed")
    master_key = f"runs/{run.id}/master.mp4"
    thumbnail_key = f"runs/{run.id}/thumbnail.jpg"
    subtitle_key = f"runs/{run.id}/subtitles.srt"
    store.put(master_key, master)
    store.put(thumbnail_key, thumbnail)
    subtitle_hash = store.put(subtitle_key, subtitles)
    session.execute(delete(Video).where(Video.run_id == run.id))
    session.execute(delete(MediaAsset).where(MediaAsset.run_id == run.id, MediaAsset.kind == "subtitles"))
    session.flush()
    video = Video(
        run_id=run.id,
        master_object_key=master_key,
        thumbnail_object_key=thumbnail_key,
        duration_ms=duration_ms,
        music_omitted=music is None,
    )
    session.add(video)
    session.flush()
    session.add(
        MediaAsset(
            run_id=run.id,
            video_id=video.id,
            kind="subtitles",
            license_kind="generated",
            object_key=subtitle_key,
            content_hash=subtitle_hash,
            license_ref=f"render:{subtitle_hash[:16]}",
        )
    )
    session.flush()
    return RenderSummary(music_omitted=music is None)


class RenderFailed(RuntimeError):
    pass


def _encode(
    scenes: list[StoryboardScene],
    pictures: list[bytes],
    voice: bytes,
    music: bytes | None,
    durations_ms: list[int],
) -> tuple[bytes, bytes, bytes]:
    subtitles = _srt(scenes)
    with tempfile.TemporaryDirectory() as raw:
        work = Path(raw)
        image_paths = []
        for index, body in enumerate(pictures):
            path = work / f"scene-{index}.png"
            path.write_bytes(body)
            image_paths.append(path)
        voice_path = work / "voice.wav"
        voice_path.write_bytes(voice)
        srt_path = work / "captions.srt"
        srt_path.write_bytes(subtitles)
        music_path = None
        if music is not None:
            music_path = work / "music.wav"
            music_path.write_bytes(music)
        master_path = work / "master.mp4"
        thumbnail_path = work / "thumbnail.jpg"
        _run(
            _master_command(
                image_paths,
                voice_path,
                music_path,
                srt_path,
                master_path,
                [duration / 1000 for duration in durations_ms],
            )
        )
        _run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(master_path),
                "-frames:v",
                "1",
                str(thumbnail_path),
            ]
        )
        _assert_frame(master_path)
        return master_path.read_bytes(), thumbnail_path.read_bytes(), subtitles


def _master_command(
    images: list[Path],
    voice: Path,
    music: Path | None,
    srt: Path,
    master: Path,
    durations: list[float],
) -> list[str]:
    command = ["ffmpeg", "-y"]
    for image, duration in zip(images, durations, strict=True):
        command.extend(["-loop", "1", "-t", f"{duration:.3f}", "-i", str(image)])
    command.extend(["-i", str(voice)])
    if music is not None:
        command.extend(["-i", str(music)])
    filters = []
    for index in range(len(images)):
        filters.append(
            f"[{index}:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH}:{HEIGHT},fps=30,setsar=1[v{index}]"
        )
    concat_inputs = "".join(f"[v{index}]" for index in range(len(images)))
    filters.append(f"{concat_inputs}concat=n={len(images)}:v=1:a=0[vc]")
    filters.append(f"[vc]subtitles={_filter_path(srt)}[vout]")
    voice_index = len(images)
    duration = f"{sum(durations):.3f}"
    if music is None:
        filters.append(f"[{voice_index}:a]apad,atrim=0:{duration}[aout]")
    else:
        filters.append(f"[{voice_index}:a]apad,atrim=0:{duration}[voice]")
        filters.append(f"[{voice_index + 1}:a]atrim=0:{duration}[bed]")
        filters.append("[voice][bed]amix=inputs=2:duration=first:dropout_transition=0[aout]")
    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-t",
            duration,
            str(master),
        ]
    )
    return command


def _assert_frame(master: Path) -> None:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height",
            "-of",
            "csv=p=0",
            str(master),
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    if probe.returncode != 0:
        raise RenderFailed(probe.stderr[-400:])
    codec, width, height = [part.strip() for part in probe.stdout.strip().split(",")]
    if codec != "h264" or int(width) != WIDTH or int(height) != HEIGHT:
        raise RenderFailed(probe.stdout.strip())


def _run(command: list[str]) -> None:
    completed = subprocess.run(command, capture_output=True, check=False)
    if completed.returncode != 0:
        raise RenderFailed(completed.stderr[-400:])


def _filter_path(path: Path) -> str:
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _srt(scenes: list[StoryboardScene]) -> bytes:
    lines: list[str] = []
    cursor = 0
    for index, scene in enumerate(scenes, start=1):
        end = cursor + scene.duration_ms
        lines.append(str(index))
        lines.append(f"{_stamp(cursor)} --> {_stamp(end)}")
        lines.append(scene.spoken_text.strip())
        lines.append("")
        cursor = end
    return "\n".join(lines).encode()


def _stamp(milliseconds: int) -> str:
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _scenes(session: Session, run_id) -> list[StoryboardScene]:
    script = session.scalar(select(Script).where(Script.run_id == run_id))
    if script is None:
        return []
    board = session.scalar(select(Storyboard).where(Storyboard.script_id == script.id))
    if board is None:
        return []
    return list(
        session.scalars(
            select(StoryboardScene)
            .where(StoryboardScene.storyboard_id == board.id)
            .order_by(StoryboardScene.position)
        ).all()
    )


def _one(assets: list[MediaAsset], kind: str) -> MediaAsset | None:
    found = [asset for asset in assets if asset.kind == kind]
    if len(found) != 1:
        return None
    return found[0]


def _scene_asset(assets: list[MediaAsset], scene_id) -> MediaAsset | None:
    found = [asset for asset in assets if asset.kind == "scene" and asset.scene_id == scene_id]
    if len(found) != 1:
        return None
    return found[0]


def _licensed_music(assets: list[MediaAsset]) -> MediaAsset | None:
    for asset in assets:
        if asset.kind == "music" and license_ok(asset.license_kind, asset.license_ref):
            return asset
    return None
