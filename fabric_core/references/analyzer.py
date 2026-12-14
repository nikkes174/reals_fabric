from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import load_config
from ..engines.hyperframes import HyperFramesEngine


def analyze_reference(video: Path) -> Path:
    source = video.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Видео-референс не найдено: {source}")
    engine = HyperFramesEngine(load_config())
    status = engine.status()
    if not status.available:
        raise RuntimeError(f"Для анализа референса требуется HyperFrames: {status.detail}")
    report_dir = Path(load_config()["workspace"]) / "references" / source.stem
    report_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "source": str(source),
        "analysis_engine": "HyperFrames local CLI",
        "measurements": {},
        "limits": ["CLI определяет параметры, монтажные склейки и события; визуальную стилистику проверяет агент по кадрам.",
                   "Референс только читается; анализ не копирует его медиаматериалы в проект."],
    }
    for operation in ("probe", "cuts", "events"):
        try:
            raw = engine.measure(operation, source)
            report["measurements"][operation] = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"HyperFrames measure {operation} вернул не JSON") from exc
    destination = report_dir / "analysis.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return destination
