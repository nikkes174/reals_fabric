from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from .models import PROJECT_ENGINES, PROJECT_MODES, project_file, scene_engine

ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_timeline(root: Path, data: dict[str, Any]) -> dict[str, Any]:
    if data.get("schema_version", 1) != 1:
        raise ValueError("Поддерживается schema_version: 1")
    engine = data.get("engine", "auto")
    if engine not in PROJECT_ENGINES:
        raise ValueError(f"Неподдерживаемый движок проекта: {engine}")
    mode = data.get("mode", "auto")
    if mode not in PROJECT_MODES:
        raise ValueError(f"Неподдерживаемый режим производства: {mode}")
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
    covered = 0
    for scene in video_scenes:
        if scene["start_frame"] != covered:
            raise ValueError(f"Между полноэкранными сценами есть разрыв или наложение у {scene['id']} (кадр {covered})")
        covered += scene["duration_frames"]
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
    for index, track in enumerate(audio_tracks):
        if not isinstance(track, dict) or not track.get("source"):
            raise ValueError(f"Аудиодорожка #{index + 1}: укажите source")
        project_file(root, track["source"], label=f"audio_tracks[{index}]")
        start = track.get("start_frame", 0)
        volume = track.get("volume", 1.0)
        if not isinstance(start, int) or start < 0 or start >= duration:
            raise ValueError(f"Аудиодорожка #{index + 1}: некорректный start_frame")
        if not isinstance(volume, (int, float)) or not math.isfinite(volume) or volume < 0 or volume > 4:
            raise ValueError(f"Аудиодорожка #{index + 1}: volume должен быть от 0 до 4")

    output = data.get("output", "output/final.mp4")
    out_path = Path(output)
    if out_path.is_absolute() or ".." in out_path.parts or out_path.suffix.lower() != ".mp4":
        raise ValueError("output должен быть относительным путём к MP4 внутри проекта")
    if not isinstance(data.get("audio_master", False), bool):
        raise ValueError("audio_master должен быть логическим true или false")
    data["duration_frames"] = duration
    data["scenes"] = video_scenes + overlay_scenes
    return data
