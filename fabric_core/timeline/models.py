from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

PROJECT_TIMELINE = "fabric.timeline.json"
PROJECT_ENGINES = {"auto", "remotion", "hyperframes", "hybrid"}
SCENE_ENGINES = {"auto", "remotion", "hyperframes", "source"}
PROJECT_MODES = {"auto", "reels", "podcast", "talking_head", "voiceover", "motion", "promo",
                 "reference", "website", "presentation", "hybrid"}


def timeline_path(project: Path) -> Path:
    return project.expanduser().resolve() / PROJECT_TIMELINE


def load_timeline(project: Path) -> tuple[Path, dict[str, Any]]:
    root = project.expanduser().resolve()
    path = timeline_path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"Каталог проекта не найден: {root}")
    if not path.is_file():
        raise FileNotFoundError(f"Не найден {PROJECT_TIMELINE} в {root}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Не удалось прочитать {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{PROJECT_TIMELINE} должен содержать JSON-объект")
    return root, data


def project_file(root: Path, value: str, *, label: str, must_exist: bool = True) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: путь должен быть непустой строкой")
    candidate = Path(value)
    if candidate.is_absolute():
        raise ValueError(f"{label}: путь должен быть относительным к каталогу проекта")
    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"{label}: путь выходит за пределы проекта: {value}")
    if must_exist and not resolved.is_file():
        raise FileNotFoundError(f"{label}: файл не найден: {resolved}")
    return resolved


def scene_engine(project_engine: str, scene: dict[str, Any]) -> str:
    requested = scene.get("engine", "auto")
    if requested not in SCENE_ENGINES:
        raise ValueError(f"Сцена {scene.get('id', '?')}: неизвестный движок {requested!r}")
    if requested != "auto":
        return requested
    if scene.get("source"):
        return "source"
    composition = str(scene.get("composition", ""))
    if composition.lower().endswith((".html", ".htm")):
        return "hyperframes"
    if scene.get("composition_id"):
        return "remotion"
    if project_engine in {"remotion", "hyperframes"}:
        return project_engine
    raise ValueError(f"Сцена {scene.get('id', '?')}: задайте engine или путь к композиции")


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def scene_cache_key(root: Path, timeline: dict[str, Any], scene: dict[str, Any], engine_name: str,
                    engine_version: str) -> str:
    inputs: list[dict[str, str]] = []
    for field in ("composition", "props", "source"):
        value = scene.get(field)
        if value:
            file = project_file(root, str(value), label=f"сцена {scene['id']} / {field}")
            inputs.append({"path": file.relative_to(root).as_posix(), "sha256": file_digest(file)})
    for value in scene.get("assets", []):
        file = project_file(root, str(value), label=f"сцена {scene['id']} / asset")
        inputs.append({"path": file.relative_to(root).as_posix(), "sha256": file_digest(file)})
    payload: dict[str, Any] = {
        "engine": engine_name,
        "engine_version": engine_version,
        "scene": {key: value for key, value in scene.items() if key not in {"start_frame"}},
        "dependencies": inputs,
        "canvas": [timeline["width"], timeline["height"], timeline["fps"]],
    }
    if scene.get("kind", "video") == "overlay":
        payload["start_frame"] = scene["start_frame"]
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
