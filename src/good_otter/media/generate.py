"""Store voice and scene stills. Missing credentials do not write a stand-in file."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from good_otter.db.models import MediaAsset, PipelineRun, Script, Storyboard, StoryboardScene
from good_otter.media.providers import MediaUnavailable, get_provider, license_ref
from good_otter.media.store import StoreUnavailable, get_store
from good_otter.settings import (
    image_api_key,
    image_configured,
    image_provider,
    voice_api_key,
    voice_configured,
    voice_id,
    voice_provider,
)

MISSING_PROVIDER = "blocked_missing_provider"


@dataclass(frozen=True)
class GenerateSummary:
    blocked_reason: str | None = None
    asset_count: int = 0


def generate_media(session: Session, run_id) -> GenerateSummary:
    if not voice_configured():
        return GenerateSummary(blocked_reason=MISSING_PROVIDER)
    if not image_configured():
        return GenerateSummary(blocked_reason=MISSING_PROVIDER)
    run = session.get(PipelineRun, run_id)
    if run is None:
        return GenerateSummary(blocked_reason="run_not_found")
    scenes = _scenes(session, run.id)
    if not scenes:
        return GenerateSummary(blocked_reason="storyboard_required")
    try:
        store = get_store()
    except StoreUnavailable:
        return GenerateSummary(blocked_reason="missing_object_store")
    spoken = "\n".join(scene.spoken_text for scene in scenes)
    duration_ms = sum(scene.duration_ms for scene in scenes)
    provider_name = voice_provider() or ""
    image_name = image_provider() or ""
    try:
        voice = get_provider().synthesize(
            provider=provider_name,
            api_key=voice_api_key() or "",
            voice_id=voice_id() or "",
            text=spoken,
            duration_ms=duration_ms,
        )
        stills = [
            get_provider().still(provider=image_name, api_key=image_api_key() or "", prompt=scene.visual_prompt)
            for scene in scenes
        ]
    except MediaUnavailable:
        return GenerateSummary(blocked_reason="provider_unavailable")
    voice_license = license_ref(voice, provider_name)
    still_licenses = [license_ref(still, image_name) for still in stills]
    if voice_license is None or any(item is None for item in still_licenses) or not voice.body or any(not still.body for still in stills):
        return GenerateSummary(blocked_reason="empty_license")
    session.execute(
        delete(MediaAsset).where(
            MediaAsset.run_id == run.id,
            MediaAsset.kind.in_(("voiceover", "scene")),
        )
    )
    _put_asset(
        session,
        store,
        run_id=run.id,
        scene_id=None,
        kind="voiceover",
        key=f"runs/{run.id}/voiceover.wav",
        body=voice.body,
        license_kind=voice.license_kind,
        license_value=voice_license,
    )
    for scene, still, still_license in zip(scenes, stills, still_licenses, strict=True):
        _put_asset(
            session,
            store,
            run_id=run.id,
            scene_id=scene.id,
            kind="scene",
            key=f"runs/{run.id}/scenes/{scene.position}.png",
            body=still.body,
            license_kind=still.license_kind,
            license_value=still_license or "",
        )
    session.flush()
    return GenerateSummary(asset_count=1 + len(scenes))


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


def _put_asset(
    session: Session,
    store,
    *,
    run_id,
    scene_id,
    kind: str,
    key: str,
    body: bytes,
    license_kind: str,
    license_value: str,
) -> None:
    digest = store.put(key, body)
    session.add(
        MediaAsset(
            run_id=run_id,
            scene_id=scene_id,
            kind=kind,
            license_kind=license_kind,
            object_key=key,
            content_hash=digest,
            license_ref=license_value,
        )
    )
