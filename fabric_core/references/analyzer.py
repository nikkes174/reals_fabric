from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import zipfile
from pathlib import Path
from typing import Any

from ..config import ROOT, load_config
from ..engines.hyperframes import HyperFramesEngine


def _tool(name: str) -> str:
    executable = name + (".exe" if __import__("os").name == "nt" else "")
    local = ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / executable
    if local.is_file():
        return str(local)
    from shutil import which
    found = which(name)
    if found:
        return found
    raise RuntimeError(f"Не найден {name}; выполните setup.ps1")


def _run_ffmpeg(args: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess[bytes]:
    result = subprocess.run([_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", *args],
                            capture_output=True, timeout=timeout)
    if result.returncode:
        details = result.stderr.decode("utf-8", "replace")[-2500:]
        raise RuntimeError(f"FFmpeg не выполнил локальный анализ: {details}")
    return result


def _probe(source: Path) -> dict[str, Any]:
    result = subprocess.run([_tool("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(source)],
                            capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError(f"FFprobe не прочитал референс: {result.stderr.decode('utf-8', 'replace')[-2000:]}")
    return json.loads(result.stdout.decode("utf-8", "replace"))


def _fraction(value: Any) -> float:
    try:
        first, second = str(value).split("/", 1)
        return float(first) / float(second)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _timecode(frame: int, fps: int) -> str:
    hours, remainder = divmod(frame, fps * 3600)
    minutes, remainder = divmod(remainder, fps * 60)
    seconds, frames = divmod(remainder, fps)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{frames:02d}"


def _json_measure(engine: HyperFramesEngine, operation: str, source: Path) -> dict[str, Any]:
    raw = engine.measure(operation, source)
    try:
        return {"status": "ok", "data": json.loads(raw)}
    except json.JSONDecodeError:
        return {"status": "invalid_json", "raw": raw[-4000:]}


def _find_cut_times(value: Any) -> list[float]:
    found: list[float] = []
    time_keys = {"time", "timestamp", "pts_time", "cut_time", "start_time", "seconds"}
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in time_keys and isinstance(item, (int, float)) and not isinstance(item, bool):
                found.append(float(item))
            else:
                found.extend(_find_cut_times(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_find_cut_times(item))
    return [time for time in found if math.isfinite(time) and time >= 0]


def _ffmpeg_cuts(source: Path, threshold: float = 0.35) -> list[float]:
    result = subprocess.run([_tool("ffmpeg"), "-hide_banner", "-i", str(source), "-an", "-vf",
                            f"select='gt(scene,{threshold})',showinfo", "-f", "null", "-"],
                           capture_output=True, timeout=300)
    if result.returncode not in (0, 1):
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-2500:])
    text = result.stderr.decode("utf-8", "replace")
    return [float(item) for item in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", text)]


def _extract_frame(source: Path, frame: int, fps: int, target: Path) -> bool:
    target.parent.mkdir(parents=True, exist_ok=True)
    timestamp = max(0.0, frame / fps)
    try:
        _run_ffmpeg(["-ss", f"{timestamp:.6f}", "-i", str(source), "-frames:v", "1", "-q:v", "2", str(target)], timeout=90)
    except RuntimeError:
        return False
    return target.is_file() and target.stat().st_size > 0


def _contact_sheet(paths: list[Path], destination: Path, *, columns: int = 4) -> bool:
    if not paths:
        return False
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    opened: list[tuple[Path, Any]] = []
    try:
        for path in paths:
            image = Image.open(path).convert("RGB")
            image.thumbnail((360, 640))
            opened.append((path, image.copy()))
        if not opened:
            return False
        thumb_w, thumb_h = 360, 680
        rows = (len(opened) + columns - 1) // columns
        sheet = Image.new("RGB", (columns * thumb_w, rows * thumb_h), "#111827")
        draw = ImageDraw.Draw(sheet)
        for index, (path, image) in enumerate(opened):
            x, y = (index % columns) * thumb_w, (index // columns) * thumb_h
            sheet.paste(image, (x, y))
            draw.text((x + 6, y + 644), path.stem, fill="white")
        destination.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(destination, "JPEG", quality=88)
        return True
    finally:
        for image in opened:
            image[1].close()


def _measure_camera_motion(source: Path, start_frame: int, end_frame: int) -> dict[str, Any]:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"status": "unavailable", "reason": "OpenCV не установлен; движение камеры оставлено неизвестным"}
    capture = cv2.VideoCapture(str(source))
    if not capture.isOpened():
        return {"status": "unavailable", "reason": "OpenCV не открыл локальное видео"}
    span = max(0, end_frame - start_frame - 2)
    positions = sorted({start_frame + 1 + round((span - 1) * part / 4) for part in range(5)}) if span else []
    samples: list[tuple[float, float, float, float, float]] = []
    try:
        for frame in positions:
            capture.set(cv2.CAP_PROP_POS_FRAMES, frame)
            ok_a, first = capture.read()
            ok_b, second = capture.read()
            if not ok_a or not ok_b:
                continue
            gray_a = cv2.cvtColor(first, cv2.COLOR_BGR2GRAY)
            gray_b = cv2.cvtColor(second, cv2.COLOR_BGR2GRAY)
            points_a = cv2.goodFeaturesToTrack(gray_a, maxCorners=250, qualityLevel=0.01, minDistance=8)
            if points_a is None or len(points_a) < 6:
                continue
            points_b, status, _ = cv2.calcOpticalFlowPyrLK(gray_a, gray_b, points_a, None)
            if points_b is None or status is None:
                continue
            keep = status.reshape(-1) == 1
            if int(keep.sum()) < 6:
                continue
            matrix, inliers = cv2.estimateAffinePartial2D(points_a[keep], points_b[keep], method=cv2.RANSAC,
                                                          ransacReprojThreshold=3.0)
            if matrix is None or inliers is None or int(inliers.sum()) < 4:
                continue
            scale = math.hypot(float(matrix[0, 0]), float(matrix[1, 0]))
            rotation = math.degrees(math.atan2(float(matrix[1, 0]), float(matrix[0, 0])))
            samples.append((float(matrix[0, 2]), float(matrix[1, 2]), (scale - 1.0) * 100.0,
                            rotation, float(inliers.mean())))
    finally:
        capture.release()
    if not samples:
        return {"status": "not_measurable", "method": "sparse optical flow + RANSAC affine fit",
                "reason": "В сцене не найдено достаточно устойчивых точек движения"}
    values = np.asarray(samples, dtype=np.float64)
    return {"status": "measured_camera_motion_proxy", "method": "sparse optical flow + RANSAC affine fit",
            "samples": len(samples), "median_translation_px_per_frame": [round(float(np.median(values[:, 0])), 3),
                                                                           round(float(np.median(values[:, 1])), 3)],
            "median_scale_percent_per_frame": round(float(np.median(values[:, 2])), 4),
            "median_rotation_degrees_per_frame": round(float(np.median(values[:, 3])), 4),
            "median_inlier_ratio": round(float(np.median(values[:, 4])), 3),
            "caveat": "Глобальный affine flow — оценка движения камеры; крупные движущиеся объекты могут влиять на оценку."}


def _transcribe(audio: Path, config: dict[str, Any], report_dir: Path) -> dict[str, Any]:
    settings = config.get("transcription", {})
    model_name = str(settings.get("model", "small"))
    home = Path.home()
    hf_home = Path(os.environ.get("HF_HOME", home / ".cache" / "huggingface"))
    hf_model = hf_home / "hub" / f"models--Systran--faster-whisper-{model_name}" / "snapshots"
    configured_path = Path(model_name).expanduser()
    if not configured_path.is_absolute():
        configured_path = ROOT / configured_path
    candidates = [configured_path, ROOT / "runtime" / "models" / model_name,
                  ROOT / "runtime" / "models" / f"faster-whisper-{model_name}",
                  Path(config["workspace"]) / "models" / model_name,
                  home / ".cache" / "faster-whisper" / model_name]
    if hf_model.is_dir():
        candidates.extend(path for path in hf_model.iterdir() if path.is_dir())
    model_path = next((path for path in candidates if path.is_dir() and (path / "model.bin").is_file()), None)
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return {"status": "unavailable", "reason": "faster-whisper не установлен в активной среде; сеть не использовалась", "segments": [], "words": []}
    if model_path is None:
        return {"status": "model_not_found_local", "model": model_name,
                "reason": "Локальная модель Faster Whisper не найдена; автоматическая загрузка отключена", "segments": [], "words": []}
    try:
        model = WhisperModel(str(model_path), device=str(settings.get("device", "cpu")),
                             compute_type=str(settings.get("compute_type", "int8")), local_files_only=True)
        segments, info = model.transcribe(str(audio), language=settings.get("language") or None, word_timestamps=True,
                                          vad_filter=True)
        transcript_segments: list[dict[str, Any]] = []
        words: list[dict[str, Any]] = []
        for segment in segments:
            value = {"start": float(segment.start), "end": float(segment.end), "text": segment.text.strip()}
            transcript_segments.append(value)
            for word in segment.words or []:
                word_value = {"start": float(word.start), "end": float(word.end), "word": word.word.strip()}
                value.setdefault("words", []).append(word_value)
                words.append(word_value)
        return {"status": "ok", "language": getattr(info, "language", None), "segments": transcript_segments, "words": words}
    except Exception as exc:
        return {"status": "error", "reason": f"Локальная транскрипция не завершилась: {exc}", "segments": [], "words": []}


def _srt_time(seconds: float) -> str:
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    whole, millis = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole:02d},{millis:03d}"


def _write_srt(transcript: dict[str, Any], target: Path) -> None:
    entries = transcript.get("words") or transcript.get("segments") or []
    lines: list[str] = []
    for index, item in enumerate(entries, 1):
        text = item.get("word", item.get("text", "")).strip()
        if not text:
            continue
        lines.extend([str(index), f"{_srt_time(float(item['start']))} --> {_srt_time(float(item['end']))}", text, ""])
    target.write_text("\n".join(lines), encoding="utf-8")


def _copy_or_extract_audio(source: Path, destination: Path, has_audio: bool) -> bool:
    if not has_audio:
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        _run_ffmpeg(["-i", str(source), "-map", "0:a:0", "-vn", "-ac", "2", "-ar", "48000",
                     "-c:a", "pcm_s16le", "-y", str(destination)], timeout=600)
    except RuntimeError:
        destination.unlink(missing_ok=True)
        return False
    return destination.is_file() and destination.stat().st_size > 44


def _zip_reference(report_dir: Path, reference_id: str, *, include_audio: bool) -> Path:
    destination = report_dir.parent / f"{reference_id}-analysis.zip"
    temporary = destination.with_suffix(".zip.tmp")
    if temporary.exists():
        temporary.unlink()
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(report_dir.rglob("*")):
            if not path.is_file() or (path.name == "audio.wav" and not include_audio):
                continue
            archive.write(path, path.relative_to(report_dir).as_posix())
    temporary.replace(destination)
    return destination


def analyze_reference(video: Path, *, export: bool = False, include_audio: bool = False) -> Path:
    source = video.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Видео-референс не найдено: {source}")
    config = load_config()
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    source_hash = digest.hexdigest()
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", source.stem).strip("-._") or "reference"
    reference_id = f"{safe_stem}-{source_hash[:12]}"
    report_dir = Path(config["workspace"]) / "references" / reference_id
    frames_dir, transitions_dir = report_dir / "frames", report_dir / "transitions"
    frames_dir.mkdir(parents=True, exist_ok=True)
    transitions_dir.mkdir(parents=True, exist_ok=True)

    probed = _probe(source)
    video_stream = next((item for item in probed.get("streams", []) if item.get("codec_type") == "video"), None)
    if not video_stream:
        raise ValueError(f"В файле отсутствует видеодорожка: {source}")
    fps = max(1, round(_fraction(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")) or 30))
    duration = float(probed.get("format", {}).get("duration") or video_stream.get("duration") or 0)
    if duration <= 0:
        raise ValueError("Не удалось определить длительность видео")
    duration_frames = max(1, round(duration * fps))
    metadata = {"reference_id": reference_id, "source_name": source.name, "source_sha256": source_hash,
                "duration_seconds": duration, "duration_frames": duration_frames, "fps": fps,
                "width": video_stream.get("width"), "height": video_stream.get("height"),
                "video_codec": video_stream.get("codec_name"), "pixel_format": video_stream.get("pix_fmt"),
                "audio_streams": [item for item in probed.get("streams", []) if item.get("codec_type") == "audio"],
                "probe": probed}
    (report_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    measurements: dict[str, Any] = {}
    engine = HyperFramesEngine(config)
    status = engine.status()
    if status.available:
        for operation in ("probe", "cuts", "events", "frames"):
            try:
                measurements[operation] = _json_measure(engine, operation, source)
            except Exception as exc:
                measurements[operation] = {"status": "unavailable", "reason": str(exc)}
    else:
        measurements["hyperframes"] = {"status": "unavailable", "reason": status.detail}

    cut_times: list[float] = []
    if measurements.get("cuts", {}).get("status") == "ok":
        cut_times = _find_cut_times(measurements["cuts"]["data"])
    cut_source = "hyperframes" if cut_times else "ffmpeg_scene_detect"
    if not cut_times:
        try:
            cut_times = _ffmpeg_cuts(source)
        except Exception as exc:
            measurements["ffmpeg_cuts"] = {"status": "unavailable", "reason": str(exc)}
    boundaries = sorted({0, duration_frames, *(max(1, min(duration_frames - 1, round(time * fps))) for time in cut_times)})
    scene_items: list[dict[str, Any]] = []
    keyframes: list[Path] = []
    for index, (start, end) in enumerate(zip(boundaries, boundaries[1:]), 1):
        if end <= start:
            continue
        midpoint = start + (end - start - 1) // 2
        frame_path = frames_dir / f"scene-{index:03d}-frame-{midpoint:06d}.jpg"
        available = _extract_frame(source, midpoint, fps, frame_path)
        if available:
            keyframes.append(frame_path)
        scene_items.append({"id": f"scene-{index:03d}", "start_frame": start, "end_frame": end,
                            "end_frame_inclusive": end - 1, "start_timecode": _timecode(start, fps),
                            "end_timecode": _timecode(end, fps), "duration_frames": end - start,
                            "duration_seconds": (end - start) / fps,
                            "keyframes": [frame_path.relative_to(report_dir).as_posix()] if available else [],
                            "speech": None, "measured_characteristics": {"cut_detection": cut_source,
                                                                          "camera_motion": _measure_camera_motion(source, start, end)},
                            "visual_analysis": {"status": "pending_agent_review"},
                            "recreation_recommendations": []})

    transition_items: list[dict[str, Any]] = []
    for index, frame in enumerate(boundaries[1:-1], 1):
        before = transitions_dir / f"transition-{index:03d}-before-{frame - 1:06d}.jpg"
        after = transitions_dir / f"transition-{index:03d}-after-{frame:06d}.jpg"
        before_ok = _extract_frame(source, frame - 1, fps, before)
        after_ok = _extract_frame(source, frame, fps, after)
        transition_items.append({"frame": frame, "timecode": _timecode(frame, fps),
                                 "before": before.relative_to(report_dir).as_posix() if before_ok else None,
                                 "after": after.relative_to(report_dir).as_posix() if after_ok else None,
                                 "measurement": "scene_cut_boundary", "visual_type": "pending_agent_review"})

    audio_path = report_dir / "audio.wav"
    audio_streams = metadata["audio_streams"]
    audio_ready = _copy_or_extract_audio(source, audio_path, bool(audio_streams))
    if audio_ready:
        transcript = _transcribe(audio_path, config, report_dir)
    else:
        transcript = {"status": "no_audio_track", "segments": [], "words": []}
    (report_dir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_srt(transcript, report_dir / "transcript.srt")
    for scene in scene_items:
        start, end = scene["start_frame"] / fps, scene["end_frame"] / fps
        overlaps = [item for item in transcript.get("segments", []) if float(item.get("end", 0)) > start and float(item.get("start", 0)) < end]
        if overlaps:
            scene["speech"] = " ".join(item.get("text", "").strip() for item in overlaps).strip()

    storyboard = {"reference_id": reference_id, "fps": fps, "source_sha256": source_hash,
                  "scenes": scene_items, "transitions": transition_items,
                  "music_accents": {"status": "not_classified", "reason": "Энергетические пики не объявляются музыкальными акцентами без достоверной классификации"}}
    (report_dir / "scenes.json").write_text(json.dumps(scene_items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (report_dir / "storyboard.json").write_text(json.dumps(storyboard, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_lines = [f"# Раскадровка: {source.name}", "", f"Reference ID: `{reference_id}`", "",
                f"FPS: {fps}; длительность: {duration:.3f} с", ""]
    for scene in scene_items:
        md_lines.extend([f"## {scene['id']} — {scene['start_timecode']}–{scene['end_timecode']}", "",
                         f"Ключевой кадр: {', '.join(scene['keyframes']) or 'не извлечён'}",
                         f"Речь: {scene['speech'] or 'нет распознанного фрагмента'}",
                         "Визуальная оценка и рекомендации: ожидают проверки по кадрам.", ""])
    (report_dir / "storyboard.md").write_text("\n".join(md_lines), encoding="utf-8")
    contact_sheet_ok = _contact_sheet(keyframes, report_dir / "contact_sheet.jpg")
    report = {"reference_id": reference_id, "source": str(source), "source_sha256": source_hash,
              "analysis_engine": "HyperFrames local CLI + FFmpeg + local Faster Whisper when installed",
              "measurements": measurements, "cut_detection": cut_source,
              "scene_count": len(scene_items), "audio_extracted": audio_ready,
              "transcription_status": transcript.get("status"), "contact_sheet_created": contact_sheet_ok,
              "limits": ["Визуальный смысл, стиль и типографику нужно подтвердить просмотром извлечённых кадров.",
                         "Классификация типа перехода и движения камеры не выдумывается; неподдержанные измерения отмечены отдельно.",
                         "Исходный референс только читается и не копируется в каталог результатов."]}
    if export:
        report["export_zip"] = str(report_dir.parent / f"{reference_id}-analysis.zip")
    (report_dir / "analysis.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if export:
        _zip_reference(report_dir, reference_id, include_audio=include_audio)
    return report_dir / "analysis.json"
