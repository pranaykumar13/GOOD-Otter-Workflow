"""Apply the Alembic schema once per process. The database URL comes from the environment."""

from __future__ import annotations

import sys
from pathlib import Path

_ready = False


def _project_file(name: str) -> Path | None:
    candidates = [Path.cwd() / name]
    candidates.extend(parent / name for parent in Path(__file__).resolve().parents)
    for entry in sys.path:
        if entry:
            candidates.append(Path(entry) / name)
    for path in candidates:
        if path.is_file():
            return path
    return None


def ensure_schema() -> None:
    global _ready
    if _ready:
        return
    from alembic import command
    from alembic.config import Config

    ini = _project_file("alembic.ini")
    if ini is None:
        raise RuntimeError("alembic.ini is missing")
    config = Config(str(ini))
    config.set_main_option("script_location", str(ini.parent / "alembic"))
    command.upgrade(config, "head")
    _ready = True
