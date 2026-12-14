from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..config import ROOT, load_config
from ..timeline.models import load_timeline, project_file, scene_cache_key
from ..timeline.validation import validate_timeline
from .base import emit_output_line
from .hyperframes import HyperFramesEngine
from .remotion import RemotionEngine
from .base import EngineUnavailable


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

    def render(self, *, selected: list[str] | None = None) -> Path:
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
            version = self._engine_version(engine_name)
            key = scene_cache_key(self.root, self.timeline, scene, engine_name, version)
            suffix = ".webm" if scene["kind"] == "overlay" else (Path(scene.get("source", scene.get("composition", "clip.mp4"))).suffix.lower()
                      if engine_name == "source" else ".mp4")
            if suffix not in {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                suffix = ".mp4"
            cached = self.cache / f"{scene['id']}-{key}{suffix}"
            force = bool(selected and scene["id"] in selected)
            was_cached = cached.is_file() and not force
            if not cached.is_file() or force:
                tmp = cached.with_name(f".{cached.stem}.rendering{cached.suffix}")
                tmp.unlink(missing_ok=True)
                try:
                    if engine_name == "source":
                        source = project_file(self.root, scene["source"], label=f"сцена {scene['id']} / source")
                        shutil.copy2(source, tmp)
                    else:
                        self._adapters()[engine_name].render_scene(self.root, scene, tmp,
                                                                  fps=self.timeline["fps"], width=self.timeline["width"],
                                                                  height=self.timeline["height"], duration_frames=scene["duration_frames"])
                    if not tmp.is_file() or tmp.stat().st_size < 512:
                        raise RuntimeError(f"Сцена {scene['id']} не создала пригодный результат")
                    if scene["kind"] == "overlay":
                        media = _probe(tmp)
                        stream = next((item for item in media.get("streams", []) if item.get("codec_type") == "video"), None)
                        alpha = bool(stream and ("a" in str(stream.get("pix_fmt", "")).lower()
                                                 or str(stream.get("tags", {}).get("alpha_mode", "")) in {"1", "true"}))
                        if not alpha:
                            raise RuntimeError(f"Overlay {scene['id']} не содержит подтверждённый alpha-канал")
                    tmp.replace(cached)
                except Exception:
                    tmp.unlink(missing_ok=True)
                    raise
            rendered[scene["id"]] = cached
            print(f"{'Кэш' if was_cached else 'Рендер'}: {scene['id']} ({engine_name})")

        output = (self.root / self.timeline.get("output", "output/final.mp4")).resolve()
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
            self._assemble(rendered, temp_output)
            if self.timeline.get("audio_master", False):
                self._master_audio(temp_output)
            self._verify_output(temp_output)
            temp_output.replace(output)
        except Exception:
            temp_output.unlink(missing_ok=True)
            raise
        report = {"output": str(output), "engine": self.selected_engine(), "mode": self.timeline.get("mode", "auto"),
                  "duration_frames": self.timeline["duration_frames"], "fps": self.timeline["fps"],
                  "width": self.timeline["width"], "height": self.timeline["height"],
                  "audio_master": bool(self.timeline.get("audio_master", False)),
                  "scenes": [{"id": scene["id"], "engine": scene["engine"], "start_frame": scene["start_frame"],
                              "duration_frames": scene["duration_frames"], "cache_file": str(rendered[scene["id"]])}
                             for scene in self.timeline["scenes"]]}
        report_path = self.root / ".fabric" / "render-report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return output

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

    def _assemble(self, rendered: dict[str, Path], output: Path) -> None:
        videos = [scene for scene in self.timeline["scenes"] if scene["kind"] == "video"]
        overlays = [scene for scene in self.timeline["scenes"] if scene["kind"] == "overlay"]
        audio = self.timeline.get("audio_tracks", [])
        duration = self.timeline["duration_frames"] / self.timeline["fps"]
        size = [self.timeline["width"], self.timeline["height"]]

        if len(videos) == 1 and not overlays and not audio:
            scene = videos[0]
            media = _probe(rendered[scene["id"]]) if rendered[scene["id"]].suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"} else {}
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
        for scene in [*videos, *overlays]:
            file = rendered[scene["id"]]
            if scene["engine"] == "source" and file.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                inputs += ["-loop", "1", "-i", str(file)]
            else:
                inputs += ["-i", str(file)]
        for track in audio:
            inputs += ["-i", str(project_file(self.root, track["source"], label="audio"))]

        fps = int(self.timeline["fps"])
        width, height = size
        filters: list[str] = []
        base_labels: list[str] = []
        scene_input_indexes: dict[str, int] = {}
        for index, scene in enumerate(videos):
            scene_input_indexes[scene["id"]] = index
            frames = scene["duration_frames"]
            seconds = frames / fps
            label = f"base{index}"
            filters.append(f"[{index}:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                           f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,settb=1/{fps},"
                           f"tpad=stop_mode=clone:stop_duration={seconds:.9f},trim=end_frame={frames},setpts=PTS-STARTPTS,format=yuv420p[{label}]")
            base_labels.append(f"[{label}]")
        if len(base_labels) == 1:
            video_label = base_labels[0]
        else:
            filters.append(f"{''.join(base_labels)}concat=n={len(base_labels)}:v=1:a=0[vbase]")
            video_label = "[vbase]"

        for offset, scene in enumerate(overlays, start=len(videos)):
            scene_input_indexes[scene["id"]] = offset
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

        if audio:
            audio_labels = []
            for index, track in enumerate(audio, start=len(videos) + len(overlays)):
                start = track.get("start_frame", 0)
                label = f"a{index}"
                filters.append(f"[{index}:a]asetpts=PTS-STARTPTS+{start}/{fps}/TB,volume={float(track.get('volume', 1.0)):.6f},"
                               f"apad,atrim=duration={duration:.9f}[{label}]")
                audio_labels.append(f"[{label}]")
            if len(audio_labels) == 1:
                filters.append(f"{audio_labels[0]}anull[aout]")
            else:
                filters.append(f"{''.join(audio_labels)}amix=inputs={len(audio_labels)}:duration=longest:normalize=0:dropout_transition=0,"
                               f"atrim=duration={duration:.9f}[aout]")

        graph = ";".join(filters)
        args = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", graph,
                "-map", video_label, "-frames:v", str(self.timeline["duration_frames"]), "-r", str(fps),
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        if audio:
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
        if self.timeline.get("audio_tracks") and not audio:
            raise RuntimeError("В MP4 отсутствует заданная аудиодорожка")
