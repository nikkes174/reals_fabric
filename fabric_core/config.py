from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "reels-fabric.example.json"
LOCAL = ROOT / "config" / "reels-fabric.json"


def load_config() -> dict:
    if not LOCAL.exists():
        LOCAL.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(EXAMPLE, LOCAL)
    data = json.loads(LOCAL.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("config/reels-fabric.json должен содержать JSON объект")
    for key in ("workspace", "remotion_project", "brands_directory", "assets_directory"):
        p = Path(data[key])
        data[key] = (ROOT / p).resolve() if not p.is_absolute() else p.resolve()
    return data


def resolve_repo_path(value: str | Path, *, base: Path = ROOT) -> Path:
    """Resolve a CLI path from the repository root unless the caller supplied an absolute path."""
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    return candidate.resolve()


def engine_settings(config: dict) -> dict:
    """Map only engine-consumed adapter settings to the legacy project settings."""
    return {
        "project_root": str(config["workspace"]),
        "remotion_dir": str(config["remotion_project"]),
        "assets_dir": str(config["assets_directory"]),
    }
