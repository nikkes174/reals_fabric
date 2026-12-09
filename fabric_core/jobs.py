from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config

STATES = {"created", "analyzing", "planning", "awaiting_approval", "rendering", "quality_check", "completed", "failed", "cancelled"}
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def workspace() -> Path:
    p = load_config()["workspace"]
    p.mkdir(parents=True, exist_ok=True)
    return p


def job_dir(job_id: str, create: bool = False) -> Path:
    if not ID_RE.fullmatch(job_id) or ".." in job_id:
        raise ValueError("ID задачи может содержать латинские буквы, цифры, точку, дефис и подчёркивание")
    path = workspace() / "jobs" / job_id
    path.parent.mkdir(parents=True, exist_ok=True)
    if create:
        for d in ("input", "work", "output"):
            (path / d).mkdir(parents=True, exist_ok=True)
        if not (path / "job.json").exists():
            template = json.loads((Path(__file__).resolve().parents[1] / "examples" / "voiceover-job.json").read_text(encoding="utf-8"))
            template["id"] = job_id
            atomic_json(path / "job.json", template)
        if not (path / "status.json").exists():
            set_status(path, "created")
    if not path.is_dir():
        raise FileNotFoundError(f"Задача не найдена: {job_id}. Создайте её: python fabric.py create-job --id {job_id}")
    return path


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def set_status(path: Path, state: str, **extra) -> None:
    if state not in STATES:
        raise ValueError(f"Недопустимый статус: {state}")
    atomic_json(path / "status.json", {"status": state, "updated_at": datetime.now(timezone.utc).isoformat(), **extra})


def read_job(path: Path) -> dict:
    data = json.loads((path / "job.json").read_text(encoding="utf-8-sig"))
    validate_job(data, path)
    return data


def validate_job(data: dict, path: Path) -> None:
    schema_path = Path(__file__).resolve().parents[1] / "schemas" / "job.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    try:
        import jsonschema
        jsonschema.validate(data, schema)
    except ImportError:
        required = schema["required"]
        if not isinstance(data, dict) or any(k not in data for k in required):
            raise ValueError("job.json не соответствует обязательным полям схемы")
    except Exception as exc:
        raise ValueError(f"job.json не прошёл проверку схемы: {exc}") from exc
    if data.get("id") != path.name:
        raise ValueError("id в job.json должен совпадать с именем директории задачи")
    if data["mode"] != "voiceover":
        raise ValueError("Поддерживается режим voiceover")
    if not data["input"]["videos"] and not data["input"]["images"]:
        raise ValueError("Для режима voiceover укажите хотя бы одно видео или фотографию")
    output_name = data["output"]["filename"]
    if Path(output_name).name != output_name or output_name in (".", ".."):
        raise ValueError("output.filename должен быть именем MP4 без каталогов")
    for group in ("videos", "images"):
        for value in data["input"][group]:
            resolve_input(path, value)
    for key in ("voiceover", "music", "logo"):
        if data["input"].get(key):
            resolve_input(path, data["input"][key])


def resolve_input(path: Path, value: str) -> Path:
    rel = Path(value)
    if rel.is_absolute():
        result = rel.resolve()
    else:
        result = (path / rel).resolve()
        if not result.is_relative_to(path.resolve()):
            raise ValueError(f"Путь входного файла выходит из директории задачи: {value}")
    if not result.is_file():
        raise FileNotFoundError(f"Входной файл не найден: {result}")
    return result


def engine_edit(path: Path) -> Path:
    """The original engine expects edit/<id>; its adapter copy is project-local and task-scoped."""
    return workspace() / "edit" / path.name


def stage_inputs(path: Path, job: dict) -> dict[str, Path]:
    """Copy client assets into isolated work storage; source files are never changed."""
    dest = engine_edit(path)
    dest.mkdir(parents=True, exist_ok=True)
    source_map = {}
    entries = [("voice", job["input"]["voiceover"])]
    entries += [(f"video_{i + 1}", v) for i, v in enumerate(job["input"]["videos"])]
    entries += [(f"image_{i + 1}", v) for i, v in enumerate(job["input"]["images"])]
    for name, value in entries:
        src = resolve_input(path, value)
        target = dest / "sources" / f"{name}{src.suffix.lower()}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.stat().st_size != src.stat().st_size:
            shutil.copy2(src, target)
        source_map[name] = target
    if job["input"].get("music"):
        src = resolve_input(path, job["input"]["music"])
        target = dest / "sources" / f"music{src.suffix.lower()}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists(): shutil.copy2(src, target)
        source_map["music"] = target
    if job["input"].get("logo"):
        src = resolve_input(path, job["input"]["logo"])
        target = dest / "sources" / f"logo{src.suffix.lower()}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists(): shutil.copy2(src, target)
        source_map["logo"] = target
    return source_map
