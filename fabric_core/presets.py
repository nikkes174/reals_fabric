from __future__ import annotations

import json
import math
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
        required = ("max_zoom", "max_speed", "max_acceleration", "allowed_animations", "spring_motion",
                    "max_camera_controllers", "camera_shake_allowed", "max_shake_intensity",
                    "allowed_transition_categories", "transition_frames_max", "fullscreen_height_ratio",
                    "safe_zone_ratio", "headline_font_px", "caption_font_px", "allowed_sfx_categories",
                    "forbidden_sfx_categories", "sfx_peak_dbfs_max", "sfx_max_events_per_10_seconds", "voice_priority")
        if not isinstance(guardrails, dict) or any(key not in guardrails for key in required):
            raise ValueError(f"Пресет {preset_id}: не заданы все параметры guardrails")
        max_zoom = guardrails["max_zoom"]
        if not isinstance(max_zoom, (int, float)) or isinstance(max_zoom, bool) or not 1 <= max_zoom <= 1.2:
            raise ValueError(f"Пресет {preset_id}: max_zoom должен быть от 1.00 до 1.20")
        if not isinstance(guardrails["spring_motion"], bool) or not isinstance(guardrails["camera_shake_allowed"], bool):
            raise ValueError(f"Пресет {preset_id}: spring_motion и camera_shake_allowed должны быть логическими")
        for key in ("allowed_animations", "allowed_transition_categories", "allowed_sfx_categories", "forbidden_sfx_categories"):
            if not isinstance(guardrails[key], list) or any(not isinstance(value, str) or not value for value in guardrails[key]):
                raise ValueError(f"Пресет {preset_id}: {key} должен быть списком непустых строк")
        for key in ("max_speed", "max_acceleration", "max_shake_intensity", "sfx_peak_dbfs_max"):
            value = guardrails[key]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                raise ValueError(f"Пресет {preset_id}: {key} должен быть конечным числом")
        for key in ("max_camera_controllers", "transition_frames_max", "sfx_max_events_per_10_seconds"):
            if not isinstance(guardrails[key], int) or isinstance(guardrails[key], bool) or guardrails[key] < 1:
                raise ValueError(f"Пресет {preset_id}: {key} должен быть положительным целым числом")
        for key in ("fullscreen_height_ratio", "headline_font_px", "caption_font_px"):
            value = guardrails[key]
            if (not isinstance(value, list) or len(value) != 2 or
                    any(not isinstance(part, (int, float)) or isinstance(part, bool) or not math.isfinite(part) for part in value) or
                    value[0] > value[1]):
                raise ValueError(f"Пресет {preset_id}: {key} должен содержать минимум и максимум")
        if (not isinstance(guardrails["safe_zone_ratio"], (int, float)) or isinstance(guardrails["safe_zone_ratio"], bool)
                or not math.isfinite(guardrails["safe_zone_ratio"]) or not 0 <= guardrails["safe_zone_ratio"] < 0.5):
            raise ValueError(f"Пресет {preset_id}: safe_zone_ratio должен быть от 0 до 0.5")
        if not isinstance(guardrails["voice_priority"], bool):
            raise ValueError(f"Пресет {preset_id}: voice_priority должен быть логическим")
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


_TRANSITION_CATEGORY = {
    "cut": "cut", "fade": "fade", "fadeblack": "fade", "fadewhite": "fade", "fadegrays": "fade",
    "dissolve": "dissolve", "wipeleft": "wipe", "wiperight": "wipe", "smoothleft": "wipe",
    "smoothright": "wipe", "smoothup": "wipe", "smoothdown": "wipe", "diagtl": "wipe", "diagtr": "wipe",
    "diagbl": "wipe", "diagbr": "wipe", "slideleft": "slide", "slideright": "slide", "circleopen": "shape",
    "circleclose": "shape", "rectcrop": "shape", "horzopen": "shape", "horzclose": "shape", "vertopen": "shape",
    "vertclose": "shape", "distance": "shape", "pixelize": "shape", "hblur": "blur", "radial": "radial", "zoomin": "zoom",
}


def transition_category(name: str) -> str:
    return _TRANSITION_CATEGORY.get(name, "unknown")


def creative_guardrail_issues(timeline: dict[str, Any], preset_id: str) -> list[dict[str, Any]]:
    """Validate declared creative metrics. Arbitrary JS/React behavior is not inferred."""
    guard = get_preset(preset_id)["guardrails"]
    fps = float(timeline["fps"])
    issues: list[dict[str, Any]] = []

    def issue(scene_id: str, frame: int | None, rule: str, actual: Any, allowed: Any, fix: str) -> None:
        row = {"scene_id": scene_id, "frame": frame, "rule": rule, "actual": actual,
               "allowed": allowed, "recommendation": fix}
        if isinstance(frame, int):
            row["time_seconds"] = frame / fps
        issues.append(row)

    scenes = timeline.get("scenes", [])
    by_id = {scene["id"]: scene for scene in scenes}
    for transition in timeline.get("transitions", []):
        source = by_id.get(transition.get("from_scene"), {})
        category = transition_category(str(transition.get("type", "fade")))
        if category not in guard["allowed_transition_categories"]:
            issue(str(source.get("id", transition.get("from_scene", "?"))),
                  int(source.get("start_frame", 0) + source.get("duration_frames", 0) - transition.get("duration_frames", 0)),
                  "transition_category", category, guard["allowed_transition_categories"],
                  "Выберите разрешённую категорию или используйте чистую склейку.")

    for scene in scenes:
        sid, base = scene["id"], scene.get("start_frame", 0)
        metrics = scene.get("creative_metrics")
        if metrics is None:
            continue
        if not isinstance(metrics, dict):
            issue(sid, base, "creative_metrics_shape", type(metrics).__name__, "object", "Задайте creative_metrics JSON-объектом.")
            continue
        camera = metrics.get("camera", {})
        if not isinstance(camera, dict):
            issue(sid, base, "camera_metrics_shape", type(camera).__name__, "object", "Опишите параметры камеры объектом.")
            camera = {}
        for key, maximum in (("max_zoom", guard["max_zoom"]), ("max_speed", guard["max_speed"]),
                             ("max_acceleration", guard["max_acceleration"])):
            value = camera.get(key)
            if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool)
                                      or not math.isfinite(value) or
                                      (key == "max_zoom" and value < 1) or
                                      (key != "max_zoom" and value < 0) or value > maximum):
                issue(sid, base, f"camera_{key}", value, maximum, f"Уменьшите camera.{key} до {maximum} или ниже.")
        animations = camera.get("animation_types", [])
        if not isinstance(animations, list):
            animations = [animations]
        denied = sorted(set(map(str, animations)) - set(guard["allowed_animations"]))
        if denied:
            issue(sid, base, "camera_animation_type", denied, guard["allowed_animations"], "Замените анимацию на разрешённую.")
        if camera.get("spring") and camera.get("photo") and not guard["spring_motion"]:
            issue(sid, base, "photo_spring_motion", True, False, "Удалите spring-анимацию фотографии.")
        controllers = camera.get("controllers")
        if controllers is not None and (not isinstance(controllers, int) or isinstance(controllers, bool)
                                        or controllers < 1 or controllers > guard["max_camera_controllers"]):
            issue(sid, base, "camera_controller_count", controllers, guard["max_camera_controllers"], "Оставьте один контроллер камеры.")
        shake = camera.get("shake_intensity", 0)
        if shake and (not guard["camera_shake_allowed"] or not isinstance(shake, (int, float)) or
                      isinstance(shake, bool) or not math.isfinite(shake) or shake < 0 or
                      shake > guard["max_shake_intensity"]):
            issue(sid, base, "camera_shake_intensity", shake, guard["max_shake_intensity"], "Отключите или уменьшите тряску камеры.")

        graphics = metrics.get("graphics", {})
        if not isinstance(graphics, dict):
            issue(sid, base, "graphics_metrics_shape", type(graphics).__name__, "object", "Опишите графику объектом.")
            graphics = {}
        low, high = guard["fullscreen_height_ratio"]
        for item in graphics.get("fullscreen", []) if isinstance(graphics.get("fullscreen", []), list) else []:
            if not isinstance(item, dict):
                continue
            height = item.get("height_ratio")
            if height is not None and (not isinstance(height, (int, float)) or isinstance(height, bool) or not low <= height <= high):
                issue(sid, item.get("frame", base), "fullscreen_graphic_height_ratio", height, [low, high],
                      "Измените высоту графики в диапазон пресета.")
            x, y, width, height = (item.get(key, 0) for key in ("x", "y", "width_ratio", "height_ratio"))
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y, width, height)) and (
                    x < 0 or y < 0 or x + width > 1 or y + height > 1):
                issue(sid, item.get("frame", base), "graphic_out_of_frame", [x, y, width, height], [0, 1],
                      "Переместите графику целиком внутрь кадра.")

        boxes = graphics.get("text", []) if isinstance(graphics.get("text", []), list) else []
        safe = guard["safe_zone_ratio"]
        for index, box in enumerate(boxes):
            if not isinstance(box, dict):
                continue
            font = box.get("font_px")
            limits = guard["headline_font_px"] if box.get("kind") == "headline" else guard["caption_font_px"]
            if font is not None and (not isinstance(font, (int, float)) or isinstance(font, bool) or
                                     not math.isfinite(font) or not limits[0] <= font <= limits[1]):
                issue(sid, box.get("frame", base), "text_font_size", font, limits, "Измените размер шрифта по диапазону пресета.")
            x, y, width, height = (box.get(key) for key in ("x", "y", "width", "height"))
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                       for v in (x, y, width, height)):
                continue
            if x < safe or y < safe or x + width > 1 - safe or y + height > 1 - safe:
                issue(sid, box.get("frame", base), "text_safe_zone", [x, y, width, height], [safe, 1 - safe],
                      "Перенесите надпись внутрь безопасной зоны.")
            for other_index, other in enumerate(boxes[index + 1:], index + 1):
                if not isinstance(other, dict):
                    continue
                ox, oy, ow, oh = (other.get(key) for key in ("x", "y", "width", "height"))
                if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                       for v in (ox, oy, ow, oh)) and (
                        max(x, ox) < min(x + width, ox + ow) and max(y, oy) < min(y + height, oy + oh)):
                    issue(sid, box.get("frame", base), "text_overlap", [box.get("id", index), other.get("id", other_index)],
                          "no overlap", "Разнесите блоки текста.")

    sfx = timeline.get("sfx_events", [])
    if not isinstance(sfx, list):
        sfx = []
    sfx = [*sfx, *[track for track in timeline.get("audio_tracks", [])
                   if isinstance(track, dict) and track.get("role") == "sfx"]]
    for item in sfx:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category", "unknown")).lower()
        if category in guard["forbidden_sfx_categories"] or category not in guard["allowed_sfx_categories"]:
            issue(str(item.get("scene_id", "timeline")), item.get("start_frame"), "sfx_category", category,
                  guard["allowed_sfx_categories"], "Замените эффект на разрешённую категорию.")
        peak = item.get("peak_dbfs")
        if peak is not None and (not isinstance(peak, (int, float)) or isinstance(peak, bool) or
                                 not math.isfinite(peak) or peak > guard["sfx_peak_dbfs_max"]):
            issue(str(item.get("scene_id", "timeline")), item.get("start_frame"), "sfx_peak_dbfs", peak,
                  guard["sfx_peak_dbfs_max"], "Уменьшите пик эффекта.")
    window = round(10 * fps)
    for item in sfx:
        if not isinstance(item, dict) or not isinstance(item.get("start_frame"), int):
            continue
        start = item["start_frame"]
        count = sum(isinstance(other, dict) and isinstance(other.get("start_frame"), int)
                    and start <= other["start_frame"] < start + window for other in sfx)
        if count > guard["sfx_max_events_per_10_seconds"]:
            issue(str(item.get("scene_id", "timeline")), start, "sfx_density", count,
                  guard["sfx_max_events_per_10_seconds"], "Сократите количество эффектов в этом 10-секундном интервале.")
            break
    return issues
