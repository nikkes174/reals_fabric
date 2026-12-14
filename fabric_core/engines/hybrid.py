from __future__ import annotations

import json
import hashlib
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..config import ROOT, load_config
from ..timeline.models import file_digest, load_timeline, project_file, scene_cache_key
from ..timeline.events import resolve_timeline_events
from ..timeline.validation import validate_timeline
from .base import emit_output_line
from .hyperframes import HyperFramesEngine
from .remotion import RemotionEngine
from .base import EngineUnavailable

AUDIO_SAMPLE_RATE = 48_000


def _tool(name: str) -> str:
    local = ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / (name + (".exe" if __import__("os").name == "nt" else ""))
    found = shutil.which(name)
    if local.is_file():
        return str(local)
    if found:
        return found
    raise EngineUnavailable(f"Не найден {name}; установите его через setup.ps1")


def _probe(path: Path) -> dict[str, Any]:
    result = subprocess.run([_tool("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                            text=True, encoding="utf-8", errors="replace", capture_output=True)
    if result.returncode:
        raise RuntimeError(f"ffprobe не прочитал {path}: {result.stderr[-2000:]}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe вернул некорректный JSON для {path}") from exc


def _ratio(value: str | None) -> float:
    try:
        numerator, denominator = str(value).split("/", 1)
        return float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _is_still(path: Path) -> bool:
    return path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _decoded_alpha(path: Path) -> bool:
    """Confirm transparent and visible pixels in decoded frames, not just a codec flag."""
    media = _probe(path)
    stream = next((item for item in media.get("streams", []) if item.get("codec_type") == "video"), None)
    if not stream:
        return False
    try:
        duration = float(stream.get("duration") or media.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    positions = sorted({0.0, max(0.0, duration * 0.5), max(0.0, duration - 0.02)})
    for position in positions:
        decoder = ["-c:v", "libvpx-vp9"] if path.suffix.lower() == ".webm" else []
        result = subprocess.run([_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", *decoder, "-ss", f"{position:.6f}",
                                "-i", str(path), "-frames:v", "1", "-vf", "format=rgba", "-f", "rawvideo", "pipe:1"],
                               capture_output=True, timeout=30)
        data = result.stdout
        if result.returncode or len(data) < 4:
            continue
        alphas = data[3::4]
        if any(alpha > 4 for alpha in alphas) and any(alpha < 250 for alpha in alphas):
            return True
    return False


def _cleanup_project_cache_temporaries(root: Path) -> None:
    cache = (root / ".fabric" / "cache").resolve()
    if not cache.is_dir():
        return
    for temporary in cache.rglob("*rendering*"):
        resolved = temporary.resolve()
        if temporary.is_symlink() or not resolved.is_relative_to(cache):
            continue
        if temporary.is_dir():
            shutil.rmtree(temporary)
        elif temporary.is_file():
            temporary.unlink(missing_ok=True)


class HybridRenderer:
    """Render each timeline scene with its declared engine, then assemble locally with FFmpeg."""

    def __init__(self, project: Path, *, engine_override: str | None = None):
        self.root, raw = load_timeline(project)
        if engine_override:
            raw["engine"] = engine_override
        self.timeline = validate_timeline(self.root, raw)
        self.adapters: dict[str, Any] | None = None
        self.cache = self.root / ".fabric" / "cache" / "scenes"
        self.cache.mkdir(parents=True, exist_ok=True)
        self._expected_audio = False

    def selected_engine(self) -> str:
        names = {scene["engine"] for scene in self.timeline["scenes"] if scene["engine"] != "source"}
        if len(names) > 1:
            return "hybrid"
        if names:
            return next(iter(names))
        return "source"

    def _engine_version(self, name: str) -> str:
        if name == "source":
            return "local-media-v1"
        adapter = self._adapters()[name]
        status = adapter.status()
        if not status.available:
            raise EngineUnavailable(f"Движок {name} недоступен: {status.detail}")
        return status.version or "unknown"

    def _adapters(self) -> dict[str, Any]:
        if self.adapters is None:
            config = load_config()
            self.adapters = {"hyperframes": HyperFramesEngine(config), "remotion": RemotionEngine(config)}
        return self.adapters

    def render(self, *, selected: list[str] | None = None, output_override: Path | None = None,
               performance: str = "balanced") -> Path:
        if performance not in {"low", "balanced", "high", "auto"}:
            raise ValueError("performance должен быть low, balanced, high или auto")
        state_path = self.root / ".fabric" / "render-state.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        if state_path.exists():
            try:
                prior = json.loads(state_path.read_text(encoding="utf-8"))
                os.kill(int(prior["pid"]), 0)
            except (OSError, SystemError, ValueError, KeyError, TypeError):
                state_path.unlink(missing_ok=True)
                _cleanup_project_cache_temporaries(self.root)
            else:
                raise RuntimeError("В этом проекте уже запущен рендер; отмените его через fabric.py cancel --project")
        state_path.write_text(json.dumps({"pid": os.getpid(), "project": str(self.root),
                                          "started_at": __import__("time").time(), "argv": sys.argv,
                                          "cwd": str(Path.cwd().resolve()),
                                          "output_override": str(output_override.resolve()) if output_override else None},
                                         indent=2), encoding="utf-8")
        try:
            return self._render_work(selected=selected, output_override=output_override, performance=performance)
        finally:
            state_path.unlink(missing_ok=True)

    def _render_work(self, *, selected: list[str] | None, output_override: Path | None, performance: str) -> Path:
        resolved_events = resolve_timeline_events(self.root, self.timeline)
        event_frames = {event["id"]: event["frame"] for event in resolved_events}
        for track in self.timeline.get("audio_tracks", []):
            event_id = track.get("start_event")
            if event_id is not None:
                if event_id not in event_frames:
                    raise ValueError(f"Аудиодорожка ссылается на неразрешённое событие {event_id!r}")
                track["_resolved_start_frame"] = event_frames[event_id]
        event_path = self.root / ".fabric" / "resolved-events.json"
        event_path.parent.mkdir(parents=True, exist_ok=True)
        event_path.write_text(json.dumps(resolved_events, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        scene_ids = {scene["id"] for scene in self.timeline["scenes"]}
        if selected:
            unknown = sorted(set(selected) - scene_ids)
            if unknown:
                raise ValueError(f"Не найдены сцены: {', '.join(unknown)}")
        for name in {scene["engine"] for scene in self.timeline["scenes"]} - {"source"}:
            status = self._adapters()[name].status()
            if not status.available:
                raise EngineUnavailable(f"Движок {name} недоступен: {status.detail}")
        for name in {scene["engine"] for scene in self.timeline["scenes"]} - {"source"}:
            self._adapters()[name].validate(self.root)

        rendered: dict[str, Path] = {}
        for scene in self.timeline["scenes"]:
            engine_name = scene["engine"]
            if engine_name == "source":
                self._validate_source_duration(project_file(self.root, scene["source"], label=f"сцена {scene['id']} / source"), scene)
            version = self._engine_version(engine_name)
            remotion_root = self._adapters()["remotion"].project if engine_name == "remotion" else None
            key = scene_cache_key(self.root, self.timeline, scene, engine_name, version, remotion_root=remotion_root)
            suffix = ".webm" if scene["kind"] == "overlay" else (Path(scene.get("source", scene.get("composition", "clip.mp4"))).suffix.lower()
                      if engine_name == "source" else ".mp4")
            if suffix not in {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                suffix = ".mp4"
            cached = self.cache / f"{scene['id']}-{key}{suffix}"
            force = bool(selected and scene["id"] in selected)
            was_cached = cached.is_file() and not force and self._valid_cached_scene(cached, scene)
            if cached.is_file() and not was_cached and not force:
                cached.unlink()
            if not cached.is_file() or force:
                tmp = cached.with_name(f".{cached.stem}.rendering{cached.suffix}")
                tmp.unlink(missing_ok=True)
                try:
                    if engine_name == "source":
                        source = project_file(self.root, scene["source"], label=f"сцена {scene['id']} / source")
                        self._validate_source_duration(source, scene)
                        shutil.copy2(source, tmp)
                    else:
                        self._adapters()[engine_name].render_scene(self.root, scene, tmp,
                                                                  fps=self.timeline["fps"], width=self.timeline["width"],
                                                                  height=self.timeline["height"], duration_frames=scene["duration_frames"],
                                                                  performance=performance)
                    if not tmp.is_file() or tmp.stat().st_size < 512:
                        raise RuntimeError(f"Сцена {scene['id']} не создала пригодный результат")
                    if not self._valid_cached_scene(tmp, scene):
                        raise RuntimeError(f"Результат сцены {scene['id']} не совпадает с длительностью таймлайна или alpha-данные не подтверждены")
                    tmp.replace(cached)
                except Exception:
                    tmp.unlink(missing_ok=True)
                    raise
            rendered[scene["id"]] = cached
            print(f"{'Кэш' if was_cached else 'Рендер'}: {scene['id']} ({engine_name})")

        output = (output_override.resolve() if output_override else
                  (self.root / self.timeline.get("output", "output/final.mp4")).resolve())
        if not output.is_relative_to(self.root):
            raise ValueError("Путь финального видео выходит за пределы проекта")
        source_files: set[Path] = set()
        for scene in self.timeline["scenes"]:
            for key in ("source", "composition", "props"):
                if scene.get(key):
                    source_files.add(project_file(self.root, scene[key], label=f"сцена {scene['id']} / {key}"))
            source_files.update(project_file(self.root, item, label=f"сцена {scene['id']} / asset")
                                for item in scene.get("assets", []))
        source_files.update(project_file(self.root, track["source"], label="audio") for track in self.timeline.get("audio_tracks", []))
        if output in source_files:
            raise ValueError("Финальное видео не может перезаписывать исходный материал")
        output.parent.mkdir(parents=True, exist_ok=True)
        temp_output = output.with_name(f".{output.stem}.rendering{output.suffix}")
        temp_output.unlink(missing_ok=True)
        try:
            self._assemble(rendered, temp_output, performance=performance)
            if self.timeline.get("audio_master", False):
                self._master_audio(temp_output)
            self._verify_output(temp_output)
            temp_output.replace(output)
        except Exception:
            temp_output.unlink(missing_ok=True)
            raise
        assembly_dependencies = []
        for transition_index, transition in enumerate(self.timeline.get("transitions", [])):
            for value in transition.get("assets", []):
                dependency = project_file(self.root, value, label=f"transition[{transition_index}] / asset")
                assembly_dependencies.append({"path": dependency.relative_to(self.root).as_posix(),
                                              "sha256": file_digest(dependency), "kind": "transition"})
        for track in self.timeline.get("audio_tracks", []):
            dependency = project_file(self.root, track["source"], label="audio")
            assembly_dependencies.append({"path": dependency.relative_to(self.root).as_posix(),
                                          "sha256": file_digest(dependency), "kind": "audio"})
        for scene in self.timeline["scenes"]:
            cached = rendered[scene["id"]]
            assembly_dependencies.append({"path": str(cached), "sha256": file_digest(cached), "kind": "scene_cache"})
        assembly_signature = hashlib.sha256(json.dumps({"dependencies": assembly_dependencies,
            "transitions": self.timeline.get("transitions", []), "audio": self.timeline.get("audio_tracks", []),
            "scenes": [{"id": scene["id"], "start_frame": scene["start_frame"],
                        "duration_frames": scene["duration_frames"], "kind": scene["kind"]}
                       for scene in self.timeline["scenes"]],
            "canvas": [self.timeline["width"], self.timeline["height"], self.timeline["fps"]]},
            ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        report = {"output": str(output), "engine": self.selected_engine(), "mode": self.timeline.get("mode", "auto"),
                  "duration_frames": self.timeline["duration_frames"], "fps": self.timeline["fps"],
                  "width": self.timeline["width"], "height": self.timeline["height"],
                  "performance": performance,
                  "audio_master": bool(self.timeline.get("audio_master", False)),
                  "transitions": self.timeline.get("transitions", []),
                  "assembly_key": assembly_signature, "assembly_dependencies": assembly_dependencies,
                  "resolved_events": resolved_events,
                  "scenes": [{"id": scene["id"], "engine": scene["engine"], "start_frame": scene["start_frame"],
                              "duration_frames": scene["duration_frames"], "cache_file": str(rendered[scene["id"]])}
                             for scene in self.timeline["scenes"]]}
        report_path = self.root / ".fabric" / "render-report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report["quality_control"] = self._write_quality_report(output)
        quality_path = self.root / ".fabric" / "quality-report.json"
        quality_path.write_text(json.dumps(report["quality_control"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return output

    def _write_quality_report(self, output: Path) -> dict[str, Any]:
        media = _probe(output)
        video = next(item for item in media.get("streams", []) if item.get("codec_type") == "video")
        audio = next((item for item in media.get("streams", []) if item.get("codec_type") == "audio"), None)
        duration = float(media.get("format", {}).get("duration", 0) or 0)
        frames_dir = self.root / ".fabric" / "qc" / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        sampled: list[Path] = []
        total = self.timeline["duration_frames"]
        sample_frames = sorted({min(total - 1, round(total * fraction)) for fraction in (0.0, 0.2, 0.4, 0.6, 0.8, 0.96)})
        for frame in sample_frames:
            target = frames_dir / f"frame-{frame:06d}.jpg"
            result = subprocess.run([_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-ss",
                                     f"{frame / self.timeline['fps']:.6f}", "-i", str(output), "-frames:v", "1",
                                     "-q:v", "3", str(target)], capture_output=True, timeout=45)
            if result.returncode == 0 and target.is_file() and target.stat().st_size:
                sampled.append(target)
        contact_sheet: str | None = None
        try:
            from PIL import Image, ImageDraw
            if sampled:
                columns, cell_w, cell_h = 3, 360, 700
                rows = (len(sampled) + columns - 1) // columns
                sheet = Image.new("RGB", (columns * cell_w, rows * cell_h), "#111827")
                draw = ImageDraw.Draw(sheet)
                for index, frame_path in enumerate(sampled):
                    with Image.open(frame_path) as source:
                        image = source.convert("RGB")
                        image.thumbnail((cell_w - 12, cell_h - 48))
                        x, y = (index % columns) * cell_w, (index // columns) * cell_h
                        sheet.paste(image, (x + (cell_w - image.width) // 2, y))
                        draw.text((x + 8, y + cell_h - 30), frame_path.stem, fill="white")
                target = self.root / ".fabric" / "qc" / "contact-sheet.jpg"
                sheet.save(target, "JPEG", quality=88)
                sheet.close()
                contact_sheet = str(target)
        except ImportError:
            pass
        return {"technical_status": "passed", "checks": {"format": "MP4", "video_codec": video.get("codec_name"),
                "width": video.get("width"), "height": video.get("height"), "fps": _ratio(video.get("avg_frame_rate")),
                "duration_seconds": duration, "audio_codec": audio.get("codec_name") if audio else None,
                "audio_present": bool(audio), "expected_audio_present": not self._expected_audio or bool(audio)},
                "sampled_frames": [str(path) for path in sampled], "contact_sheet": contact_sheet,
                "visual_review_status": "pending_visual_inspection",
                "visual_findings": [],
                "note": "FFprobe и контактный лист подтверждают технические параметры и дают кадры для осмотра; автоматическая визуальная проверка качества не выполнена."}

    def _valid_cached_scene(self, path: Path, scene: dict[str, Any]) -> bool:
        if not path.is_file() or path.stat().st_size < 512:
            return False
        if _is_still(path):
            return scene["kind"] == "video"
        try:
            media = _probe(path)
            stream = next((item for item in media.get("streams", []) if item.get("codec_type") == "video"), None)
            if not stream:
                return False
            duration = float(stream.get("duration") or media.get("format", {}).get("duration") or 0)
            expected = scene["duration_frames"] / self.timeline["fps"]
            frame_tolerance = max(0.5 / self.timeline["fps"], 0.005)
            if not math.isfinite(duration) or duration + frame_tolerance < expected:
                if not (scene.get("engine") == "source" and scene.get("hold_last_frame", False)):
                    return False
            if scene.get("kind") == "overlay" and duration + frame_tolerance < expected:
                return False
            if scene.get("engine") != "source":
                if stream.get("width") != self.timeline["width"] or stream.get("height") != self.timeline["height"]:
                    return False
                scene_fps = _ratio(stream.get("avg_frame_rate") or stream.get("r_frame_rate"))
                if scene_fps and abs(scene_fps - self.timeline["fps"]) > 0.01:
                    return False
            return scene["kind"] != "overlay" or _decoded_alpha(path)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return False

    def _validate_source_duration(self, source: Path, scene: dict[str, Any]) -> None:
        if _is_still(source):
            return
        media = _probe(source)
        video = next((item for item in media.get("streams", []) if item.get("codec_type") == "video"), None)
        if not video:
            raise ValueError(f"Источник сцены {scene['id']} не содержит видеодорожку")
        actual = float(video.get("duration") or media.get("format", {}).get("duration") or 0)
        expected = scene["duration_frames"] / self.timeline["fps"]
        tolerance = max(0.5 / self.timeline["fps"], 0.005)
        if actual + tolerance < expected and not scene.get("hold_last_frame", False):
            raise ValueError(f"Источник сцены {scene['id']} короче таймлайна ({actual:.3f} с вместо {expected:.3f} с); задайте hold_last_frame явно, если нужен стоп-кадр")
        if actual > expected + tolerance and not scene.get("trim_source", False):
            raise ValueError(f"Источник сцены {scene['id']} длиннее таймлайна ({actual:.3f} с вместо {expected:.3f} с); задайте trim_source явно, если нужно обрезать клип")

    def _master_audio(self, source: Path) -> None:
        """Use the existing Reels Fabric two-pass audio master on the assembled video."""
        script = ROOT / "plugins" / "it-reelsmaker" / "skills" / "it-reelsmaker" / "scripts" / "master_audio.py"
        if not script.is_file():
            raise FileNotFoundError(f"Скрипт мастеринга Reels Fabric не найден: {script}")
        with tempfile.TemporaryDirectory(prefix=".fabric-audio-", dir=source.parent) as directory:
            mastered = Path(directory) / "mastered.mp4"
            args = [sys.executable, str(script), str(source), "--output", str(mastered), "--no-sfx"]
            result = subprocess.run(args, cwd=ROOT, text=True, encoding="utf-8", errors="replace", capture_output=True)
            for line in result.stdout.splitlines(keepends=True):
                emit_output_line(line)
            if result.returncode:
                raise RuntimeError(f"Мастеринг аудио завершился с кодом {result.returncode}:\n{result.stderr[-3000:]}")
            if not mastered.is_file() or mastered.stat().st_size < 1024:
                raise RuntimeError("master_audio.py завершился без пригодного MP4")
            self._verify_output(mastered)
            mastered.replace(source)

    def _assemble(self, rendered: dict[str, Path], output: Path, *, performance: str = "balanced") -> None:
        videos = [scene for scene in self.timeline["scenes"] if scene["kind"] == "video"]
        overlays = [scene for scene in self.timeline["scenes"] if scene["kind"] == "overlay"]
        audio = self.timeline.get("audio_tracks", [])
        duration = self.timeline["duration_frames"] / self.timeline["fps"]
        size = [self.timeline["width"], self.timeline["height"]]
        scene_media: dict[str, dict[str, Any]] = {}
        for scene in videos:
            file = rendered[scene["id"]]
            if file.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                scene_media[scene["id"]] = _probe(file)
        scene_audio_mode = self.timeline.get("scene_audio", "auto")
        include_scene_audio = scene_audio_mode == "include" or (scene_audio_mode == "auto" and not audio)
        has_scene_audio = {
            scene["id"]: any(stream.get("codec_type") == "audio"
                             for stream in scene_media.get(scene["id"], {}).get("streams", []))
            for scene in videos
        }
        self._expected_audio = bool(audio) or (include_scene_audio and any(has_scene_audio.values()))

        if len(videos) == 1 and not self.timeline.get("transitions") and not overlays and not audio and (include_scene_audio or not has_scene_audio[videos[0]["id"]]):
            scene = videos[0]
            media = scene_media.get(scene["id"], {})
            stream = next((item for item in media.get("streams", []) if item.get("codec_type") == "video"), None)
            actual_duration = float(media.get("format", {}).get("duration", 0) or 0)
            if (stream and rendered[scene["id"]].suffix.lower() in {".mp4", ".m4v"}
                    and stream.get("codec_name") == "h264" and stream.get("width") == size[0] and stream.get("height") == size[1]
                    and abs(_ratio(stream.get("avg_frame_rate")) - self.timeline["fps"]) < 0.01
                    and abs(actual_duration - duration) <= 1 / self.timeline["fps"]):
                shutil.copy2(rendered[scene["id"]], output)
                return

        ffmpeg = _tool("ffmpeg")
        inputs: list[str] = []
        scene_input_indexes: dict[str, int] = {}
        overlay_input_indexes: dict[str, int] = {}
        for scene in [*videos, *overlays]:
            file = rendered[scene["id"]]
            index = len(scene_input_indexes) + len(overlay_input_indexes)
            if scene["engine"] == "source" and file.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                inputs += ["-loop", "1", "-i", str(file)]
            else:
                if scene["kind"] == "overlay" and file.suffix.lower() == ".webm":
                    inputs += ["-c:v", "libvpx-vp9"]
                inputs += ["-i", str(file)]
            if scene["kind"] == "video":
                scene_input_indexes[scene["id"]] = index
            else:
                overlay_input_indexes[scene["id"]] = index
        audio_input_indexes: list[int] = []
        for track in audio:
            audio_path = project_file(self.root, track["source"], label="audio")
            audio_media = _probe(audio_path)
            if not any(stream.get("codec_type") == "audio" for stream in audio_media.get("streams", [])):
                raise ValueError(f"Файл аудиодорожки не содержит аудио: {track['source']}")
            audio_input_indexes.append(len(scene_input_indexes) + len(overlay_input_indexes) + len(audio_input_indexes))
            inputs += ["-i", str(audio_path)]

        fps = int(self.timeline["fps"])
        width, height = size
        filters: list[str] = []
        base_labels: list[str] = []
        for index, scene in enumerate(videos):
            index = scene_input_indexes[scene["id"]]
            frames = scene["duration_frames"]
            label = f"base{index}"
            hold = bool(scene.get("hold_last_frame", False))
            hold_seconds = frames / fps
            filters.append(f"[{index}:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                           f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,settb=1/{fps},"
                           f"{'tpad=stop_mode=clone:stop_duration=' + format(hold_seconds, '.9f') + ',' if hold else ''}"
                           f"trim=end_frame={frames},setpts=PTS-STARTPTS,format=yuv420p[{label}]")
            base_labels.append(f"[{label}]")
        transition_map = {(item["from_scene"], item["to_scene"]): item for item in self.timeline.get("transitions", [])}
        video_label = base_labels[0]
        composed_frames = videos[0]["duration_frames"]
        for scene_index in range(1, len(videos)):
            prior_scene, next_scene = videos[scene_index - 1], videos[scene_index]
            next_label = base_labels[scene_index]
            transition = transition_map.get((prior_scene["id"], next_scene["id"]))
            if transition:
                overlap = transition["duration_frames"]
                seconds = overlap / fps
                offset = (composed_frames - overlap) / fps
                output_label = f"vxfade{scene_index}"
                filters.append(f"{video_label}{next_label}xfade=transition={transition.get('type', 'fade')}:"
                               f"duration={seconds:.9f}:offset={offset:.9f}[{output_label}]")
                video_label = f"[{output_label}]"
                composed_frames += videos[scene_index]["duration_frames"] - overlap
            else:
                output_label = f"vconcat{scene_index}"
                filters.append(f"{video_label}{next_label}concat=n=2:v=1:a=0[{output_label}]")
                video_label = f"[{output_label}]"
                composed_frames += videos[scene_index]["duration_frames"]

        for scene in overlays:
            offset = overlay_input_indexes[scene["id"]]
            start = scene["start_frame"]
            end = start + scene["duration_frames"]
            prior = video_label[1:-1]
            current = f"vout{offset}"
            overlay = f"ov{offset}"
            filters.append(f"[{offset}:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                           f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black@0,setsar=1,settb=1/{fps},"
                           f"setpts=PTS-STARTPTS+{start},format=rgba[{overlay}]")
            filters.append(f"[{prior}][{overlay}]overlay=0:0:eof_action=pass:shortest=0:"
                           f"enable='between(t,{start / fps:.9f},{end / fps:.9f})'[{current}]")
            video_label = f"[{current}]"

        audio_labels: list[str] = []
        audio_roles: dict[str, list[str]] = {"voice": [], "music": [], "sfx": [], "other": []}
        if include_scene_audio:
            for scene in videos:
                if not has_scene_audio.get(scene["id"]):
                    continue
                index = scene_input_indexes[scene["id"]]
                start = scene["start_frame"]
                delay_samples = round(start * AUDIO_SAMPLE_RATE / fps)
                scene_duration = scene["duration_frames"] / fps
                label = f"sceneaudio{index}"
                filters.append(
                    f"[{index}:a:0]aresample={AUDIO_SAMPLE_RATE},"
                    f"aformat=sample_fmts=fltp:sample_rates={AUDIO_SAMPLE_RATE}:channel_layouts=stereo,"
                    f"asetpts=PTS-STARTPTS,atrim=duration={scene_duration:.9f},"
                    f"adelay={delay_samples}S:all=1,volume=1.000000,apad,"
                    f"atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[{label}]"
                )
                audio_labels.append(f"[{label}]")
                audio_roles["other"].append(f"[{label}]")

        for track_number, track in enumerate(audio):
            index = audio_input_indexes[track_number]
            start = track.get("_resolved_start_frame", track.get("start_frame", 0))
            delay_samples = round(start * AUDIO_SAMPLE_RATE / fps)
            label = f"audio{track_number}"
            chain = [
                f"[{index}:a:0]aresample={AUDIO_SAMPLE_RATE}",
                f"aformat=sample_fmts=fltp:sample_rates={AUDIO_SAMPLE_RATE}:channel_layouts=stereo",
                "asetpts=PTS-STARTPTS",
                f"adelay={delay_samples}S:all=1",
                f"volume={float(track.get('volume', 1.0)):.6f}",
            ]
            fade_in = track.get("fade_in_frames", 0)
            fade_out = track.get("fade_out_frames", 0)
            if fade_in:
                chain.append(f"afade=t=in:st={start / fps:.9f}:d={fade_in / fps:.9f}")
            if fade_out:
                fade_start = max(0.0, duration - fade_out / fps)
                chain.append(f"afade=t=out:st={fade_start:.9f}:d={fade_out / fps:.9f}")
            chain += ["apad", f"atrim=duration={duration:.9f}", "asetpts=PTS-STARTPTS"]
            filters.append(f"{','.join(chain)}[{label}]")
            routed = f"[{label}]"
            role = track.get("role", "other")
            audio_roles.setdefault(role, []).append(routed)
            audio_labels.append(routed)

        ducking = self.timeline.get("audio_ducking", {})
        if ducking.get("enabled"):
            voices = audio_roles.get("voice", [])
            if voices:
                if len(voices) == 1:
                    filters.append(f"{voices[0]}asplit=2[voicekeep][voiceside]")
                else:
                    filters.append(f"{''.join(voices)}amix=inputs={len(voices)}:duration=longest:normalize=0,"
                                   "asplit=2[voicekeep][voiceside]")
                    audio_labels = [label for label in audio_labels if label not in voices]
                    audio_labels.append(voice_mix)
                voice_sidechain = "[voiceside]"
                if len(voices) == 1:
                    audio_labels = ["[voicekeep]" if label == voices[0] else label for label in audio_labels]
                ducked_music: dict[str, str] = {}
                for index, label in enumerate(audio_roles.get("music", [])):
                    output_label = f"duckedmusic{index}"
                    filters.append(
                        f"{label}{voice_sidechain}sidechaincompress="
                        f"threshold={float(ducking.get('threshold', 0.04)):.6f}:"
                        f"ratio={float(ducking.get('ratio', 4.0)):.6f}:"
                        f"attack={float(ducking.get('attack_ms', 20)):.3f}:"
                        f"release={float(ducking.get('release_ms', 300)):.3f}[{output_label}]"
                    )
                    ducked_music[label] = f"[{output_label}]"
                if ducked_music:
                    audio_labels = [ducked_music.get(label, label) for label in audio_labels]

        if audio_labels:
            if len(audio_labels) == 1:
                filters.append(f"{audio_labels[0]}atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[aout]")
            else:
                filters.append(f"{''.join(audio_labels)}amix=inputs={len(audio_labels)}:duration=longest:normalize=0:dropout_transition=0,"
                               f"atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[aout]")

        graph = ";".join(filters)
        preset, crf = {"low": ("ultrafast", "28"), "balanced": ("medium", "20"),
                       "high": ("slow", "16"), "auto": ("fast", "20")}[performance]
        args = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", graph,
                "-map", video_label, "-frames:v", str(self.timeline["duration_frames"]), "-r", str(fps),
                "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        if audio_labels:
            args += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
        args += ["-t", f"{duration:.9f}", str(output)]
        result = subprocess.run(args, text=True, encoding="utf-8", errors="replace", capture_output=True)
        if result.returncode:
            raise RuntimeError(f"Итоговая сборка FFmpeg не удалась: {result.stderr[-4000:]}")

    def _verify_output(self, output: Path) -> None:
        if not output.is_file() or output.stat().st_size < 1024:
            raise RuntimeError(f"Финальный файл не создан или слишком мал: {output}")
        media = _probe(output)
        video = next((item for item in media.get("streams", []) if item.get("codec_type") == "video"), None)
        audio = next((item for item in media.get("streams", []) if item.get("codec_type") == "audio"), None)
        if not video or video.get("width") != self.timeline["width"] or video.get("height") != self.timeline["height"]:
            raise RuntimeError("Финальный MP4 не прошёл проверку разрешения ffprobe")
        if abs(_ratio(video.get("avg_frame_rate")) - self.timeline["fps"]) > 0.01:
            raise RuntimeError("Финальный MP4 не прошёл проверку FPS ffprobe")
        expected = self.timeline["duration_frames"] / self.timeline["fps"]
        actual = float(media.get("format", {}).get("duration", 0) or 0)
        if not math.isfinite(actual) or abs(actual - expected) > max(1 / self.timeline["fps"], 0.03):
            raise RuntimeError(f"Длительность MP4 не совпала с таймлайном: {actual:.3f} вместо {expected:.3f} с")
        if self._expected_audio and not audio:
            raise RuntimeError("В MP4 отсутствует заданная аудиодорожка")


def cancel_project_render(project: Path) -> None:
    """Stop only the recorded Reels Fabric owner process and its process tree."""
    root, _ = load_timeline(project)
    state_path = root / ".fabric" / "render-state.json"
    if not state_path.is_file():
        raise FileNotFoundError(f"Для проекта {root} нет активного рендера")
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        pid = int(state["pid"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Файл состояния рендера повреждён; процессы не остановлены") from exc
    if Path(state.get("project", "")).resolve() != root or pid <= 0 or pid == os.getpid():
        raise RuntimeError("Состояние рендера не принадлежит указанному проекту")

    try:
        import psutil
    except ImportError as exc:
        raise RuntimeError("Безопасная остановка процесса проекта требует установленный psutil") from exc
    try:
        owner = psutil.Process(pid)
        arguments = owner.cmdline()
        lowered = [part.lower().replace("/", "\\") for part in arguments]
        if not any(Path(part).name.lower() == "fabric.py" for part in arguments) or "render" not in lowered:
            raise RuntimeError("PID не подтверждён как команда fabric.py render; процессы не остановлены")
        started_at = float(state.get("started_at", 0) or 0)
        if started_at and abs(owner.create_time() - started_at) > 15:
            raise RuntimeError("PID был переиспользован другим процессом; процессы не остановлены")
        try:
            project_index = arguments.index("--project")
            supplied_project = Path(arguments[project_index + 1])
        except (ValueError, IndexError):
            raise RuntimeError("В команде владельца нет аргумента --project; процессы не остановлены")
        if not supplied_project.is_absolute():
            supplied_project = Path(owner.cwd()) / supplied_project
        if supplied_project.resolve() != root:
            raise RuntimeError("PID принадлежит другому проекту; процессы не остановлены")
        if os.name == "nt":
            stopped = subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"], capture_output=True,
                                     text=True, timeout=30)
            if stopped.returncode:
                raise RuntimeError(f"Не удалось остановить дерево PID {pid}: {stopped.stderr[-1000:]}")
        else:
            children = owner.children(recursive=True)
            owner.terminate()
            for process in children:
                try:
                    process.terminate()
                except psutil.NoSuchProcess:
                    pass
            _, alive = psutil.wait_procs(children + [owner], timeout=5)
            for process in alive:
                process.kill()
    except psutil.NoSuchProcess:
        raise RuntimeError("Записанный процесс уже завершился; процессы не остановлены")

    _cleanup_project_cache_temporaries(root)
    timeline_data = json.loads((root / "fabric.timeline.json").read_text(encoding="utf-8-sig"))
    output_value = state.get("output_override") or str(root / timeline_data.get("output", "output/final.mp4"))
    output = Path(output_value).resolve()
    if output.is_relative_to(root):
        partial_output = output.with_name(f".{output.stem}.rendering{output.suffix}")
        partial_output.unlink(missing_ok=True)
    state_path.unlink(missing_ok=True)
