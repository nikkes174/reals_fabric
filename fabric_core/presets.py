from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import ROOT

PRESET_FILE = ROOT / "config" / "creative-presets.json"
PRESET_IDS = ("interior_premium", "expert_reels", "product_advertising", "cinematic", "sports_dynamic")
LEGACY_STYLES = {"premium", "dynamic", "advertising"}


def load_presets(path: Path = PRESET_FILE) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("presets"), dict):
        raise ValueError(f"Некорректный каталог пресетов: {path}")
    presets = data["presets"]
    if set(presets) != set(PRESET_IDS):
        raise ValueError(f"Каталог должен содержать пресеты: {', '.join(PRESET_IDS)}")
    for preset_id, item in presets.items():
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) and item[key]
                                                 for key in ("label", "description")):
            raise ValueError(f"Пресет {preset_id}: нужны label и description")
        if item.get("legacy_style") not in LEGACY_STYLES or not isinstance(item.get("reelkit"), dict):
            raise ValueError(f"Пресет {preset_id}: некорректное соответствие существующему ReelKit")
        if any(not isinstance(item["reelkit"].get(key), str) or not item["reelkit"][key]
               for key in ("style", "intensity", "scene_tone", "profile", "subtitles")):
            raise ValueError(f"Пресет {preset_id}: reelkit должен задавать style, intensity, scene_tone, profile и subtitles")
        guardrails = item.get("guardrails")
        if not isinstance(guardrails, dict) or guardrails.get("spring_motion") is not False:
            raise ValueError(f"Пресет {preset_id}: spring_motion должен быть выключен")
        max_zoom = guardrails.get("max_zoom")
        if not isinstance(max_zoom, (int, float)) or isinstance(max_zoom, bool) or not 1 <= max_zoom <= 1.1:
            raise ValueError(f"Пресет {preset_id}: max_zoom должен быть от 1.00 до 1.10")
    return presets


def get_preset(preset_id: str) -> dict[str, Any]:
    presets = load_presets()
    if preset_id not in presets:
        raise ValueError(f"Неизвестный пресет {preset_id!r}; доступны: {', '.join(presets)}")
    return presets[preset_id]


def validate_preset(preset_id: str | None) -> str | None:
    if preset_id is not None:
        get_preset(preset_id)
    return preset_id
