from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .config import load_config


def _brand_file(slug: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", slug) or ".." in slug:
        raise ValueError("ID бренда содержит недопустимые символы")
    root = Path(load_config()["brands_directory"]).resolve()
    folder = (root / slug).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():
        raise FileNotFoundError(f"Не найдена существующая папка бренда: {folder}")
    path = folder / "brand.json"
    if not path.is_file():
        raise FileNotFoundError(f"В профиле бренда нет brand.json: {path}")
    return path


def _write(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _palette(reference: Path, storyboard: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        from PIL import Image
    except ImportError:
        return []
    colors: Counter[tuple[int, int, int]] = Counter()
    for scene in storyboard.get("scenes", []):
        for value in scene.get("keyframes", []):
            image_path = (reference / value).resolve()
            if not image_path.is_relative_to(reference.resolve()) or not image_path.is_file():
                continue
            try:
                with Image.open(image_path) as image:
                    reduced = image.convert("RGB").resize((64, 64)).quantize(colors=8)
                    palette = reduced.getpalette() or []
                    for count, index in reduced.getcolors(64 * 64) or []:
                        offset = index * 3
                        if offset + 2 < len(palette):
                            colors[tuple(palette[offset:offset + 3])] += count
            except (OSError, ValueError):
                continue
    total = sum(colors.values()) or 1
    return [{"hex": "#%02X%02X%02X" % color, "sample_share": round(count / total, 4)}
            for color, count in colors.most_common(12)]


def build_style_profile(slug: str, references: list[Path]) -> dict[str, Any]:
    if not references:
        raise ValueError("Укажите хотя бы один reference analysis.json")
    brand_path = _brand_file(slug)
    brand = json.loads(brand_path.read_text(encoding="utf-8-sig"))
    ref_records: list[dict[str, Any]] = []
    durations: list[float] = []
    scene_total = cut_total = runtime_total = 0
    palette_counts: Counter[str] = Counter()
    for supplied in references:
        report_path = supplied.expanduser().resolve()
        if report_path.is_dir():
            report_path = report_path / "analysis.json"
        if not report_path.is_file():
            raise FileNotFoundError(f"Не найден пакет анализа референса: {report_path}")
        folder = report_path.parent
        analysis = json.loads(report_path.read_text(encoding="utf-8-sig"))
        storyboard_path = folder / "storyboard.json"
        storyboard = json.loads(storyboard_path.read_text(encoding="utf-8-sig")) if storyboard_path.is_file() else {"scenes": []}
        metadata_path = folder / "metadata.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig")) if metadata_path.is_file() else {}
        scenes = storyboard.get("scenes", [])
        seconds = [float(scene["duration_seconds"]) for scene in scenes if isinstance(scene.get("duration_seconds"), (int, float))]
        durations.extend(seconds)
        scene_total += len(scenes)
        cut_total += len(storyboard.get("transitions", []))
        runtime_total += int(float(metadata.get("duration_seconds", 0) or 0))
        for color in _palette(folder, storyboard):
            palette_counts[color["hex"]] += round(color["sample_share"] * 10_000)
        ref_records.append({"reference_id": analysis.get("reference_id", metadata.get("reference_id")),
                            "source_sha256": analysis.get("source_sha256", metadata.get("source_sha256")),
                            "analysis_path": str(report_path), "scene_count": len(scenes)})
    total_palette = sum(palette_counts.values()) or 1
    profile = {
        "version": 1,
        "references": ref_records,
        "measured": {"palette_samples": [{"hex": color, "sample_share": round(count / total_palette, 4)}
                                           for color, count in palette_counts.most_common(12)],
                     "average_scene_seconds": round(sum(durations) / len(durations), 3) if durations else None,
                     "scene_count": scene_total, "measured_cut_count": cut_total,
                     "reference_runtime_seconds": runtime_total},
        "fonts": {"status": "pending_agent_review", "families": []},
        "typography": {"headline_style": None, "subtitle_style": None, "safe_zones": None},
        "transitions": {"characterization": None}, "camera_motion": {"characterization": None},
        "zoom": None, "effects": None, "lighting": None, "color_grade": None,
        "sound_effects": None, "music": None, "narrative_structure": None,
        "opening_style": None, "ending_style": None, "cta_placement": None,
        "generation_guidance": {"images": None, "image_animation": None},
        "review_status": "pending_agent_review",
    }
    brand["style_profile"] = profile
    brand.setdefault("published_topics", [])
    _write(brand_path, brand)
    return profile


def add_published_topic(slug: str, title: str, *, category: str | None = None, date: str | None = None,
                        reference: str | None = None, hook: str | None = None, summary: str | None = None,
                        statistics: dict[str, float] | None = None) -> dict[str, Any]:
    if not title.strip():
        raise ValueError("title не может быть пустым")
    if statistics:
        for key, value in statistics.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Статистика {key} должна быть конечным неотрицательным числом")
    path = _brand_file(slug)
    brand = json.loads(path.read_text(encoding="utf-8-sig"))
    topics = brand.setdefault("published_topics", [])
    if not isinstance(topics, list):
        raise ValueError("brand.json published_topics должен быть списком")
    topic: dict[str, Any] = {"title": title.strip(), "category": category, "date": date,
                             "reference": reference, "hook": hook, "summary": summary}
    if statistics:
        topic["statistics"] = dict(statistics)
    existing = {str(item.get("title", "")).casefold() for item in topics if isinstance(item, dict)}
    if title.strip().casefold() in existing:
        raise ValueError("Такая тема уже есть в реестре опубликованных тем")
    topics.append(topic)
    _write(path, brand)
    return topic


def list_published_topics(slug: str) -> list[dict[str, Any]]:
    brand = json.loads(_brand_file(slug).read_text(encoding="utf-8-sig"))
    topics = brand.get("published_topics", [])
    if not isinstance(topics, list):
        raise ValueError("brand.json published_topics должен быть списком")
    return topics
