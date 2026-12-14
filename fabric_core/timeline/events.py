from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from .models import project_file


def _tokens(value: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.findall(r"[\w]+(?:['’][\w]+)?", normalized, flags=re.UNICODE)


def _read_json(root: Path, value: str, label: str) -> dict[str, Any]:
    path = project_file(root, value, label=label)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label}: неверный JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{label}: ожидался JSON-объект")
    return data


def resolve_timeline_events(root: Path, timeline: dict[str, Any]) -> list[dict[str, Any]]:
    events = timeline.get("events", [])
    if not isinstance(events, list):
        raise ValueError("events должен быть списком")
    fps = float(timeline["fps"])
    duration = int(timeline["duration_frames"])
    scenes = {scene["id"]: scene for scene in timeline["scenes"] if scene["kind"] == "video"}
    transcript_cache: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            raise ValueError(f"Событие #{index + 1} должно быть JSON-объектом")
        event_id = event.get("id")
        if not isinstance(event_id, str) or not event_id or event_id in seen:
            raise ValueError(f"Событие #{index + 1}: задайте уникальный непустой id")
        seen.add(event_id)
        anchor = event.get("anchor")
        if not isinstance(anchor, dict):
            raise ValueError(f"Событие {event_id}: anchor должен быть объектом")
        kind = anchor.get("type")
        offset = anchor.get("offset_frames", 0)
        if not isinstance(offset, int) or isinstance(offset, bool):
            raise ValueError(f"Событие {event_id}: offset_frames должен быть целым числом")
        frame: int
        label: str | None = None
        if kind == "frame":
            frame = anchor.get("frame")
            if not isinstance(frame, int) or isinstance(frame, bool):
                raise ValueError(f"Событие {event_id}: frame должен быть целым числом")
        elif kind == "time":
            seconds = anchor.get("seconds")
            if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or seconds < 0:
                raise ValueError(f"Событие {event_id}: seconds должен быть неотрицательным числом")
            frame = round(float(seconds) * fps)
        elif kind in {"word", "phrase"}:
            value = anchor.get("value")
            target = _tokens(value) if isinstance(value, str) else []
            if not target:
                raise ValueError(f"Событие {event_id}: для {kind} задайте непустое value")
            transcript_file = anchor.get("transcript", timeline.get("transcript_file"))
            if not isinstance(transcript_file, str) or not transcript_file:
                raise ValueError(f"Событие {event_id}: для {kind} укажите transcript или transcript_file")
            if transcript_file not in transcript_cache:
                transcript_cache[transcript_file] = _read_json(root, transcript_file, f"Событие {event_id} / transcript")
            transcript = transcript_cache[transcript_file]
            words = transcript.get("words") or []
            if words:
                tokens = [_tokens(str(item.get("word", ""))) for item in words]
                timing = [(float(item["start"]), float(item["end"])) for item in words]
            else:
                segments = transcript.get("segments") or []
                tokens = [_tokens(str(item.get("text", ""))) for item in segments]
                timing = [(float(item["start"]), float(item["end"])) for item in segments]
            flattened: list[str] = []
            owner: list[int] = []
            for token_index, unit in enumerate(tokens):
                flattened.extend(unit)
                owner.extend([token_index] * len(unit))
            matches: list[tuple[float, float]] = []
            for start in range(0, len(flattened) - len(target) + 1):
                if flattened[start:start + len(target)] == target:
                    first, last = owner[start], owner[start + len(target) - 1]
                    matches.append((timing[first][0], timing[last][1]))
            occurrence = anchor.get("occurrence")
            if not matches:
                raise ValueError(f"Событие {event_id}: фраза/слово {value!r} не найдены в транскрипции")
            if occurrence is None:
                if len(matches) != 1:
                    raise ValueError(f"Событие {event_id}: фраза/слово {value!r} неоднозначны ({len(matches)} совпадений); укажите occurrence")
                occurrence = 1
            if not isinstance(occurrence, int) or isinstance(occurrence, bool) or not 1 <= occurrence <= len(matches):
                raise ValueError(f"Событие {event_id}: occurrence должен быть от 1 до {len(matches)}")
            start, end = matches[occurrence - 1]
            seconds = start if anchor.get("edge", "start") == "start" else end
            frame = round(seconds * fps)
            label = value
        elif kind == "semantic_scene":
            scene_id = anchor.get("scene")
            scene = scenes.get(scene_id)
            if not scene:
                raise ValueError(f"Событие {event_id}: полноэкранная сцена {scene_id!r} не найдена")
            position = anchor.get("position", "start")
            if position == "start":
                frame = scene["start_frame"]
            elif position == "middle":
                frame = scene["start_frame"] + (scene["duration_frames"] - 1) // 2
            elif position == "end":
                frame = scene["start_frame"] + scene["duration_frames"] - 1
            else:
                raise ValueError(f"Событие {event_id}: position должен быть start, middle или end")
            label = scene_id
        elif kind == "music_accent":
            events_file = anchor.get("events_file", timeline.get("music_events_file"))
            if not isinstance(events_file, str) or not events_file:
                raise ValueError(f"Событие {event_id}: для music_accent требуется events_file с измеренными акцентами")
            data = _read_json(root, events_file, f"Событие {event_id} / music events")
            accents = data.get("accents", [])
            if not isinstance(accents, list) or not accents:
                raise ValueError(f"Событие {event_id}: в {events_file} нет измеренных music accents")
            occurrence = anchor.get("occurrence")
            if occurrence is None and len(accents) != 1:
                raise ValueError(f"Событие {event_id}: music accent неоднозначен ({len(accents)} кандидатов); укажите occurrence")
            occurrence = 1 if occurrence is None else occurrence
            if not isinstance(occurrence, int) or isinstance(occurrence, bool) or not 1 <= occurrence <= len(accents):
                raise ValueError(f"Событие {event_id}: occurrence выходит за список music accents")
            accent = accents[occurrence - 1]
            if accent.get("confidence", 0) < anchor.get("minimum_confidence", 0.8):
                raise ValueError(f"Событие {event_id}: измеренный музыкальный акцент имеет недостаточную уверенность")
            frame = round(float(accent["time"]) * fps)
            label = str(accent.get("label", "music accent"))
        else:
            raise ValueError(f"Событие {event_id}: неподдерживаемый anchor.type {kind!r}")
        frame += offset
        if frame < 0 or frame >= duration:
            raise ValueError(f"Событие {event_id}: итоговый кадр {frame} выходит за длительность проекта")
        results.append({"id": event_id, "anchor_type": kind, "label": label, "frame": frame,
                        "seconds": frame / fps, "source": anchor})
    return results
