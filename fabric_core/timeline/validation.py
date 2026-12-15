from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from .models import PROJECT_ENGINES, PROJECT_MODES, project_file, scene_engine
from ..presets import creative_guardrail_issues, get_preset, transition_category, validate_preset

ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
XFADES = {"fade", "wipeleft", "wiperight", "slideleft", "slideright", "circleopen", "circleclose", "rectcrop",
          "distance", "fadeblack", "fadewhite", "fadegrays", "radial", "smoothleft", "smoothright", "smoothup",
          "smoothdown", "horzopen", "horzclose", "vertopen", "vertclose", "dissolve", "pixelize", "diagtl",
          "diagtr", "diagbl", "diagbr", "hblur", "zoomin"}


def validate_timeline(root: Path, data: dict[str, Any]) -> dict[str, Any]:
    if data.get("schema_version", 1) != 1:
        raise ValueError("Поддерживается schema_version: 1")
    engine = data.get("engine", "auto")
    if engine not in PROJECT_ENGINES:
        raise ValueError(f"Неподдерживаемый движок проекта: {engine}")
    mode = data.get("mode", "auto")
    if mode not in PROJECT_MODES:
        raise ValueError(f"Неподдерживаемый режим производства: {mode}")
    creative_preset = None
    if "creative_preset" in data:
        data["creative_preset"] = validate_preset(data["creative_preset"])
        if data["creative_preset"]:
            creative_preset = get_preset(data["creative_preset"])
            data["creative_guardrails"] = creative_preset["guardrails"]
    width, height = data.get("width"), data.get("height")
    if (not isinstance(width, int) or isinstance(width, bool) or not isinstance(height, int) or isinstance(height, bool)
            or width < 2 or height < 2 or width % 2 or height % 2):
        raise ValueError("width и height должны быть положительными чётными целыми числами")
    fps = data.get("fps")
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or not math.isfinite(fps) or fps not in {24, 25, 30, 50, 60}:
        raise ValueError("fps должен быть одним из поддерживаемых значений: 24, 25, 30, 50 или 60")
    scenes = data.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("scenes должен содержать хотя бы одну сцену")

    seen: set[str] = set()
    cursor = 0
    video_scenes: list[dict[str, Any]] = []
    overlay_scenes: list[dict[str, Any]] = []
    max_end = 0
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise ValueError(f"Сцена #{index + 1} должна быть JSON-объектом")
        scene_id = scene.get("id")
        if not isinstance(scene_id, str) or not ID.fullmatch(scene_id) or scene_id in seen:
            raise ValueError(f"Некорректный или повторный id сцены: {scene_id!r}")
        seen.add(scene_id)
        kind = scene.get("kind", "video")
        if kind not in {"video", "overlay"}:
            raise ValueError(f"Сцена {scene_id}: kind должен быть video или overlay")
        for field in ("hold_last_frame", "trim_source"):
            if field in scene and not isinstance(scene[field], bool):
                raise ValueError(f"Сцена {scene_id}: {field} должен быть логическим")
        if "software_gpu_compatible" in scene and not isinstance(scene["software_gpu_compatible"], bool):
            raise ValueError(f"Сцена {scene_id}: software_gpu_compatible должен быть логическим")
        if scene.get("hold_last_frame") and scene.get("trim_source"):
            raise ValueError(f"Сцена {scene_id}: hold_last_frame и trim_source нельзя включать одновременно")
        duration = scene.get("duration_frames")
        if not isinstance(duration, int) or isinstance(duration, bool) or duration <= 0:
            raise ValueError(f"Сцена {scene_id}: duration_frames должен быть положительным целым числом")
        start = scene.get("start_frame")
        if kind == "video" and start is None:
            start = cursor
        if not isinstance(start, int) or isinstance(start, bool) or start < 0:
            raise ValueError(f"Сцена {scene_id}: start_frame должен быть неотрицательным целым числом")
        scene["kind"] = kind
        scene["start_frame"] = start
        scene["engine"] = scene_engine(engine, scene)

        if scene["engine"] == "source":
            if not scene.get("source"):
                raise ValueError(f"Сцена {scene_id}: укажите относительный source внутри проекта")
            source = project_file(root, scene["source"], label=f"сцена {scene_id} / source")
            if kind == "overlay":
                raise ValueError(f"Сцена {scene_id}: для alpha overlay используйте HyperFrames-композицию")
            if source.suffix.lower() in {".mov", ".mp4", ".mkv", ".webm", ".avi", ".m4v"}:
                pass
            elif source.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                raise ValueError(f"Сцена {scene_id}: неподдерживаемый source-формат {source.suffix}")
        elif scene["engine"] == "hyperframes":
            if not scene.get("composition"):
                raise ValueError(f"HyperFrames-сцена {scene_id}: укажите composition HTML-файл")
            project_file(root, scene["composition"], label=f"сцена {scene_id} / composition")
        elif scene["engine"] == "remotion":
            if not scene.get("composition_id"):
                raise ValueError(f"Remotion-сцена {scene_id}: укажите composition_id")
            if scene.get("props"):
                project_file(root, scene["props"], label=f"сцена {scene_id} / props")

        assets = scene.get("assets", [])
        if not isinstance(assets, list) or any(not isinstance(item, str) for item in assets):
            raise ValueError(f"Сцена {scene_id}: assets должен быть списком относительных путей")
        for item in assets:
            project_file(root, item, label=f"сцена {scene_id} / asset")
        end = start + duration
        max_end = max(max_end, end)
        if kind == "video":
            video_scenes.append(scene)
            cursor = max(cursor, end)
        else:
            overlay_scenes.append(scene)

    if not video_scenes:
        raise ValueError("Нужна хотя бы одна полноэкранная video-сцена")
    video_scenes.sort(key=lambda item: item["start_frame"])
    transitions = data.get("transitions", [])
    if not isinstance(transitions, list):
        raise ValueError("transitions должен быть списком")
    transition_map: dict[tuple[str, str], dict[str, Any]] = {}
    for index, transition in enumerate(transitions):
        if not isinstance(transition, dict):
            raise ValueError(f"Переход #{index + 1} должен быть JSON-объектом")
        pair = (transition.get("from_scene"), transition.get("to_scene"))
        if pair in transition_map or not all(isinstance(item, str) for item in pair):
            raise ValueError(f"Переход #{index + 1}: некорректные или повторные from_scene/to_scene")
        frames = transition.get("duration_frames")
        name = transition.get("type", "fade")
        if not isinstance(frames, int) or isinstance(frames, bool) or frames <= 0:
            raise ValueError(f"Переход #{index + 1}: duration_frames должен быть положительным числом кадров")
        if name not in XFADES:
            raise ValueError(f"Переход #{index + 1}: неизвестный FFmpeg xfade {name!r}")
        if creative_preset:
            maximum = creative_preset["guardrails"]["transition_frames_max"]
            if frames > maximum:
                raise ValueError(f"Переход {pair[0]}→{pair[1]} превышает лимит профиля {data['creative_preset']}: "
                                 f"{frames} кадров вместо не более {maximum}")
            category = transition_category(name)
            allowed = creative_preset["guardrails"]["allowed_transition_categories"]
            if category not in allowed:
                raise ValueError(f"Переход {pair[0]}→{pair[1]}: категория {category!r} запрещена профилем "
                                 f"{data['creative_preset']}; допустимы {allowed}")
        assets = transition.get("assets", [])
        if not isinstance(assets, list) or any(not isinstance(value, str) for value in assets):
            raise ValueError(f"Переход #{index + 1}: assets должен быть списком относительных путей")
        for value in assets:
            project_file(root, value, label=f"transition[{index}] / asset")
        transition_map[pair] = transition

    covered = video_scenes[0]["duration_frames"]
    expected_start = video_scenes[0]["start_frame"] + video_scenes[0]["duration_frames"]
    if video_scenes[0]["start_frame"] != 0:
        raise ValueError("Первая полноэкранная сцена должна начинаться с кадра 0")
    allowed_pairs = set()
    for previous, scene in zip(video_scenes, video_scenes[1:]):
        pair = (previous["id"], scene["id"])
        allowed_pairs.add(pair)
        transition = transition_map.get(pair)
        if transition:
            overlap = transition["duration_frames"]
            if overlap >= min(previous["duration_frames"], scene["duration_frames"]):
                raise ValueError(f"Переход {previous['id']}→{scene['id']} должен быть короче обеих сцен")
            expected_start -= overlap
            covered += scene["duration_frames"] - overlap
        else:
            expected_start = previous["start_frame"] + previous["duration_frames"]
            covered += scene["duration_frames"]
        if scene["start_frame"] != expected_start:
            raise ValueError(f"Между сценами разрыв или наложение: сцена {scene['id']} не соответствует объявленному стыку/переходу (ожидался кадр {expected_start})")
        expected_start = scene["start_frame"] + scene["duration_frames"]
    unused = set(transition_map) - allowed_pairs
    if unused:
        raise ValueError(f"Переходы должны связывать соседние video-сцены: {sorted(unused)}")
    if creative_preset:
        issues = creative_guardrail_issues(data, data["creative_preset"])
        if issues:
            first = issues[0]
            timestamp = (f"на кадре {first['frame']} ({first['time_seconds']:.3f} с)" if first.get("frame") is not None
                         else "без заданного кадра")
            raise ValueError(f"Нарушение guardrail {first['rule']} в сцене {first['scene_id']} "
                             f"{timestamp}: фактически {first['actual']}, "
                             f"допустимо {first['allowed']}. {first['recommendation']}")
    if covered != max(scene["start_frame"] + scene["duration_frames"] for scene in video_scenes):
        raise ValueError("Сумма длительностей с overlap переходов не совпадает с последним кадром проекта")
    duration = data.get("duration_frames", covered)
    if not isinstance(duration, int) or duration != covered:
        raise ValueError(f"duration_frames проекта должен совпадать с длиной полноэкранных сцен: {covered}")
    for scene in overlay_scenes:
        if scene["start_frame"] + scene["duration_frames"] > duration:
            raise ValueError(f"Overlay {scene['id']} выходит за длительность проекта")
        if scene["engine"] != "hyperframes":
            raise ValueError(f"Overlay {scene['id']}: прозрачные вставки пока рендерятся HyperFrames в WebM alpha")

    audio_tracks = data.get("audio_tracks", [])
    if not isinstance(audio_tracks, list):
        raise ValueError("audio_tracks должен быть списком")
    scene_audio = data.get("scene_audio", "auto")
    if scene_audio not in {"auto", "include", "mute"}:
        raise ValueError("scene_audio должен быть auto, include или mute")
    audio_roles: set[str] = set()
    sfx_events = data.get("sfx_events", [])
    if not isinstance(sfx_events, list):
        raise ValueError("sfx_events должен быть списком")
    for index, event in enumerate(sfx_events):
        if not isinstance(event, dict) or not isinstance(event.get("category"), str) or not event["category"].strip():
            raise ValueError(f"SFX #{index + 1}: задайте category")
        frame = event.get("start_frame")
        if not isinstance(frame, int) or isinstance(frame, bool) or not 0 <= frame < duration:
            raise ValueError(f"SFX #{index + 1}: start_frame должен попадать внутрь проекта")
        scene_id = event.get("scene_id")
        if scene_id is not None and scene_id not in seen:
            raise ValueError(f"SFX #{index + 1}: не найдена сцена {scene_id!r}")
        if "duration_frames" in event and (not isinstance(event["duration_frames"], int) or isinstance(event["duration_frames"], bool)
                                           or event["duration_frames"] <= 0 or frame + event["duration_frames"] > duration):
            raise ValueError(f"SFX #{index + 1}: duration_frames выходит за проект или не является положительным целым числом")
        peak = event.get("peak_dbfs")
        if peak is not None and (not isinstance(peak, (int, float)) or isinstance(peak, bool) or not math.isfinite(peak) or peak > 0):
            raise ValueError(f"SFX #{index + 1}: peak_dbfs должен быть конечным числом не выше 0 dBFS")
    events = data.get("events", [])
    if not isinstance(events, list):
        raise ValueError("events должен быть списком")
    event_ids = [event.get("id") if isinstance(event, dict) else None for event in events]
    if (any(not isinstance(value, str) or not value for value in event_ids)
            or len(set(value for value in event_ids if isinstance(value, str))) != len(event_ids)):
        raise ValueError("events должен содержать объекты с уникальным непустым id")
    for index, track in enumerate(audio_tracks):
        if not isinstance(track, dict) or not track.get("source"):
            raise ValueError(f"Аудиодорожка #{index + 1}: укажите source")
        project_file(root, track["source"], label=f"audio_tracks[{index}]")
        if "start_event" in track and (not isinstance(track["start_event"], str) or not track["start_event"]):
            raise ValueError(f"Аудиодорожка #{index + 1}: start_event должен быть непустым id события")
        start = track.get("start_frame", 0)
        volume = track.get("volume", 1.0)
        if not isinstance(start, int) or isinstance(start, bool) or start < 0 or start >= duration:
            raise ValueError(f"Аудиодорожка #{index + 1}: некорректный start_frame")
        if not isinstance(volume, (int, float)) or isinstance(volume, bool) or not math.isfinite(volume) or volume < 0 or volume > 4:
            raise ValueError(f"Аудиодорожка #{index + 1}: volume должен быть от 0 до 4")
        for field in ("fade_in_frames", "fade_out_frames"):
            value = track.get(field, 0)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > duration:
                raise ValueError(f"Аудиодорожка #{index + 1}: {field} должен быть кадрами от 0 до длительности проекта")
        role = track.get("role", "other")
        if role not in {"voice", "music", "sfx", "other"}:
            raise ValueError(f"Аудиодорожка #{index + 1}: role должен быть voice, music, sfx или other")
        audio_roles.add(role)

    ducking = data.get("audio_ducking", {"enabled": False})
    if not isinstance(ducking, dict) or not isinstance(ducking.get("enabled", False), bool):
        raise ValueError("audio_ducking должен быть объектом с логическим enabled")
    if ducking.get("enabled"):
        if "music" in audio_roles and "voice" not in audio_roles:
            raise ValueError("audio_ducking при наличии music требует хотя бы одну audio_tracks с role voice")
        ranges = {"threshold": (0.001, 1.0), "ratio": (1.0, 20.0),
                  "attack_ms": (0.1, 5000.0), "release_ms": (1.0, 10000.0)}
        defaults = {"threshold": 0.04, "ratio": 4.0, "attack_ms": 20.0, "release_ms": 300.0}
        for field, (minimum, maximum) in ranges.items():
            value = ducking.get(field, defaults[field])
            if (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
                    or not minimum <= value <= maximum):
                raise ValueError(f"audio_ducking.{field} должен быть от {minimum} до {maximum}")
    elif creative_preset and creative_preset["guardrails"].get("voice_priority") and {"voice", "music"} <= audio_roles:
        raise ValueError(f"Профиль {data['creative_preset']} требует audio_ducking при совместных дорожках voice и music")
    data["audio_ducking"] = ducking
    data["scene_audio"] = scene_audio

    output = data.get("output", "output/final.mp4")
    out_path = Path(output)
    if out_path.is_absolute() or ".." in out_path.parts or out_path.suffix.lower() != ".mp4":
        raise ValueError("output должен быть относительным путём к MP4 внутри проекта")
    if not isinstance(data.get("audio_master", False), bool):
        raise ValueError("audio_master должен быть логическим true или false")
    data["duration_frames"] = duration
    data["transitions"] = transitions
    data["scenes"] = video_scenes + overlay_scenes
    return data
