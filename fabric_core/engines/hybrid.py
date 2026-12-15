from __future__ import annotations

import json
import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from ..config import ROOT, load_config
from ..timeline.models import file_digest, load_timeline, project_file, scene_cache_key
from ..timeline.events import resolve_timeline_events
from ..timeline.validation import validate_timeline
from ..presets import creative_guardrail_issues, get_preset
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


def _probe_details(path: Path) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    try:
        command = [_tool("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]
        result = subprocess.run(command, text=True, encoding="utf-8", errors="replace", capture_output=True)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return None, {"command": None, "returncode": None, "stdout": "", "stderr": str(exc), "error": str(exc)}
    details: dict[str, Any] = {"command": command, "returncode": result.returncode,
                               "stdout": result.stdout, "stderr": result.stderr}
    if result.returncode:
        details["error"] = "ffprobe returned a non-zero exit code"
        return None, details
    try:
        return json.loads(result.stdout), details
    except json.JSONDecodeError as exc:
        details["error"] = f"ffprobe returned invalid JSON: {exc}"
        return None, details


def _probe(path: Path) -> dict[str, Any]:
    media, details = _probe_details(path)
    if media is None:
        tail = str(details.get("stderr", ""))[-2000:]
        raise RuntimeError(f"ffprobe не прочитал {path}: {details.get('error', 'ошибка')} {tail}")
    return media


def _audio_loudness(path: Path, target_lufs: float = -14.0) -> dict[str, Any]:
    """Measure integrated loudness and true peak without changing the rendered audio."""
    command = [_tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
               "-af", "ebur128=peak=true", "-f", "null", "-"]
    try:
        result = subprocess.run(command, text=True, encoding="utf-8", errors="replace", capture_output=True,
                                timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "error": str(exc)}
    diagnostics = (result.stderr or "")[-12000:]
    if result.returncode:
        return {"status": "unavailable", "error": f"FFmpeg ebur128 завершился с кодом {result.returncode}",
                "stderr": diagnostics}
    integrated = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS", diagnostics)
    peaks = re.findall(r"\bPeak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", diagnostics)
    if not integrated or not peaks:
        if re.search(r"\bI:\s*-inf\s*LUFS", diagnostics, re.IGNORECASE):
            return {"status": "review", "error": "Дорожка содержит тишину или уровень ниже порога измерения",
                    "integrated_lufs": None, "true_peak_dbfs": None, "target_lufs": target_lufs}
        return {"status": "unavailable", "error": "ebur128 не вернул итоговые LUFS и true peak",
                "stderr": diagnostics}
    lufs, peak = float(integrated[-1]), float(peaks[-1])
    return {"status": "passed" if abs(lufs - target_lufs) <= 2 and peak <= -1 else "review",
            "integrated_lufs": lufs, "target_lufs": target_lufs, "tolerance_lu": 2.0,
            "true_peak_dbfs": peak, "true_peak_ceiling_dbfs": -1.0}


def _ratio(value: str | None) -> float:
    try:
        numerator, denominator = str(value).split("/", 1)
        return float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _is_still(path: Path) -> bool:
    return path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _alpha_frame_flags(data: bytes, width: int = 64, height: int = 114) -> tuple[int, int, int, bool]:
    """Return decoded frame count, visible frames, transparent frames, and a partial-frame flag."""
    frame_size = width * height * 4
    frames = visible_frames = transparent_frames = 0
    for offset in range(0, len(data) - frame_size + 1, frame_size):
        alpha = data[offset + 3:offset + frame_size:4]
        frames += 1
        if any(value > 4 for value in alpha):
            visible_frames += 1
        if any(value < 250 for value in alpha):
            transparent_frames += 1
    return frames, visible_frames, transparent_frames, bool(len(data) % frame_size)


def _alpha_decode_command(path: Path, position: float | None = None) -> list[str]:
    decoder = ["-c:v", "libvpx-vp9"] if path.suffix.lower() == ".webm" else []
    command = [_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", *decoder]
    if position is not None:
        command += ["-ss", f"{position:.6f}"]
    command += ["-i", str(path), "-map", "0:v:0", "-an", "-sn"]
    if position is not None:
        command += ["-frames:v", "1"]
    else:
        command += ["-fps_mode", "passthrough"]
    command += ["-vf", "scale=64:114:flags=area,format=rgba", "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"]
    return command


def _alpha_sample(path: Path, position: float, timeout: float = 30) -> tuple[int, int, int, str | None]:
    try:
        result = subprocess.run(_alpha_decode_command(path, position), capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 0, 0, 0, str(exc)
    if result.returncode:
        return 0, 0, 0, result.stderr.decode("utf-8", "replace")[-2000:]
    frames, visible, transparent, partial = _alpha_frame_flags(result.stdout)
    if partial:
        return frames, visible, transparent, "FFmpeg returned an incomplete RGBA frame"
    return frames, visible, transparent, None


def _inspect_decoded_alpha(path: Path, media: dict[str, Any], event_times: list[float] | None = None) -> dict[str, Any]:
    """Verify decoded VP9/RGBA alpha across graphic events, then across the full track if needed."""
    stream = next((item for item in media.get("streams", []) if item.get("codec_type") == "video"), None)
    if stream is None:
        return {"valid": False, "reason": "видеодорожка отсутствует для alpha-декодирования"}
    try:
        duration = float(stream.get("duration") or media.get("format", {}).get("duration") or 0)
        fps = _ratio(stream.get("avg_frame_rate") or stream.get("r_frame_rate"))
    except (TypeError, ValueError):
        duration, fps = 0.0, 0.0
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0

    # Event anchors and HyperFrames clip start times are useful hints. They are only
    # an optimization: if they do not prove both states, every decoded frame is scanned.
    positions: list[float] = []
    step = 1.0 / fps if fps > 0 else 1.0 / 30.0
    for event_time in event_times or []:
        try:
            anchor = float(event_time)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(anchor) or anchor < 0 or (duration and anchor >= duration):
            continue
        for position in (anchor, anchor + step, anchor + 3 * step, anchor + 0.1):
            if not duration or position < duration:
                positions.append(max(0.0, position))
    positions = sorted(set(positions))[:24]
    visible_frames = transparent_frames = 0
    event_decode_errors: list[str] = []
    for position in positions:
        frames, visible, transparent, error = _alpha_sample(path, position)
        visible_frames += visible
        transparent_frames += transparent
        if error:
            event_decode_errors.append(error)
        if visible_frames and transparent_frames:
            return {"valid": True, "method": "event_samples", "frames_sampled": len(positions),
                    "visible_samples": visible_frames, "transparent_samples": transparent_frames}

    timeout = min(300.0, max(30.0, duration * 2.0 + 15.0))
    try:
        result = subprocess.run(_alpha_decode_command(path), capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"valid": False, "reason": f"ошибка декодирования FFmpeg: {exc}",
                "event_decode_errors": event_decode_errors}
    stderr = result.stderr.decode("utf-8", "replace")[-2000:]
    if result.returncode:
        return {"valid": False, "reason": f"ошибка декодирования FFmpeg (код {result.returncode}): {stderr}",
                "event_decode_errors": event_decode_errors}
    frames, visible, transparent, partial = _alpha_frame_flags(result.stdout)
    if partial:
        return {"valid": False, "reason": "ошибка декодирования FFmpeg: получен неполный RGBA-кадр",
                "decoded_frames": frames, "event_decode_errors": event_decode_errors}
    if frames == 0:
        return {"valid": False, "reason": f"ошибка декодирования FFmpeg: не получено ни одного кадра. {stderr}",
                "event_decode_errors": event_decode_errors}
    diagnostics = {"method": "full_track_downscaled", "decoded_frames": frames,
                   "visible_frames": visible, "transparent_frames": transparent,
                   "sample_size": [64, 114], "event_decode_errors": event_decode_errors}
    if transparent == 0:
        return {"valid": False, "reason": f"прозрачность отсутствует: во всех {frames} кадрах alpha >= 250",
                **diagnostics}
    if visible == 0:
        return {"valid": False, "reason": f"прозрачная дорожка не содержит видимых пикселей ни в одном из {frames} кадров",
                **diagnostics}
    return {"valid": True, **diagnostics}


def _decoded_alpha(path: Path, event_times: list[float] | None = None) -> bool:
    """Confirm real decoded transparency and visible content, including sparse events."""
    try:
        media = _probe(path)
        return bool(_inspect_decoded_alpha(path, media, event_times).get("valid"))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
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


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _render_owner_alive(state: dict[str, Any]) -> bool:
    try:
        pid = int(state["pid"])
    except (KeyError, TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        import psutil
        process = psutil.Process(pid)
        expected_start = state.get("process_started_at")
        if expected_start is not None and abs(process.create_time() - float(expected_start)) > 1.0:
            return False
        return process.is_running()
    except ImportError:
        try:
            os.kill(pid, 0)
            return True
        except (OSError, SystemError):
            return False
    except (psutil.NoSuchProcess, psutil.ZombieProcess, ValueError, TypeError):
        return False


class HybridRenderer:
    """Render each timeline scene with its declared engine, then assemble locally with FFmpeg."""

    def __init__(self, project: Path, *, engine_override: str | None = None):
        self.root, raw = load_timeline(project)
        if engine_override:
            raw["engine"] = engine_override
        try:
            self.timeline = validate_timeline(self.root, raw)
        except Exception as exc:
            preset_id = raw.get("creative_preset")
            if isinstance(preset_id, str):
                try:
                    issues = creative_guardrail_issues(raw, preset_id)
                except Exception:
                    issues = []
                if issues:
                    report = {"creative_preset": preset_id, "pre_render_status": "failed",
                              "visual_review_status": "not_started", "findings": issues,
                              "note": "Проверены только заявленные метрики; произвольный JS/React автоматически не анализируется."}
                    _atomic_json(self.root / ".fabric" / "quality-report.json", report)
            raise
        self.adapters: dict[str, Any] | None = None
        self.cache = self.root / ".fabric" / "cache" / "scenes"
        self.cache.mkdir(parents=True, exist_ok=True)
        self._expected_audio = False
        self._render_token: str | None = None
        self._render_state_path: Path | None = None
        self._job_state: dict[str, Any] | None = None
        self._completed_scenes: list[str] = []
        self._creative_preflight: dict[str, Any] = {"status": "not_configured", "findings": [], "unverified_scenes": []}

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
        token = uuid.uuid4().hex
        try:
            import psutil
            process_started_at = psutil.Process(os.getpid()).create_time()
        except (ImportError, OSError):
            process_started_at = None
        owner = {"pid": os.getpid(), "project": str(self.root), "started_at": time.time(),
                 "process_started_at": process_started_at, "owner_token": token, "phase": "starting",
                 "argv": sys.argv, "cwd": str(Path.cwd().resolve()),
                 "output_override": str(output_override.resolve()) if output_override else None}
        for _ in range(3):
            try:
                descriptor = os.open(state_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    prior = json.loads(state_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise RuntimeError(f"Файл блокировки рендера повреждён; сохранён для проверки: {state_path}") from exc
                if _render_owner_alive(prior):
                    raise RuntimeError("В этом проекте уже запущен рендер; отмените его через fabric.py cancel --project")
                state_path.unlink(missing_ok=True)
                _cleanup_project_cache_temporaries(self.root)
                continue
            else:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(owner, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                break
        else:
            raise RuntimeError("Не удалось эксклюзивно захватить блокировку рендера")

        self._render_token = token
        self._render_state_path = state_path
        self._completed_scenes = []
        state_history_path = self.root / ".fabric" / "job-state.json"
        try:
            history = json.loads(state_history_path.read_text(encoding="utf-8")).get("attempts", [])
        except (OSError, ValueError, AttributeError):
            history = []
        if not isinstance(history, list):
            history = []
        for prior_attempt in history:
            if isinstance(prior_attempt, dict) and prior_attempt.get("status") == "running":
                prior_attempt["status"] = "interrupted"
                prior_attempt["finished_at"] = time.time()
                prior_attempt["error"] = "Процесс завершился до записи результата; успешные кэши сцен сохраняются для продолжения."
        attempt = {"id": os.environ.get("REALS_FABRIC_ATTEMPT_ID") or token,
                   "runner_job_id": os.environ.get("REALS_FABRIC_RUNNER_JOB_ID"),
                   "timeline_sha256": file_digest(self.root / "fabric.timeline.json"), "started_at": owner["started_at"], "status": "running",
                   "phase": "starting", "completed_scenes": []}
        history.append(attempt)
        self._job_state = {"schema_version": 1, "project": str(self.root), "status": "running",
                           "attempts": history[-20:]}
        _atomic_json(state_history_path, self._job_state)
        try:
            self._record_progress("preflight")
            result = self._render_work(selected=selected, output_override=output_override, performance=performance)
            self._record_progress("completed", status="completed", output=str(result))
            return result
        except BaseException as exc:
            self._record_progress("failed", status="failed", error=str(exc)[-4000:])
            raise
        finally:
            try:
                current = json.loads(state_path.read_text(encoding="utf-8"))
                if current.get("owner_token") == token:
                    state_path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
            self._render_token = None
            self._render_state_path = None
            self._job_state = None

    def _record_progress(self, phase: str, *, current_scene: str | None = None,
                         status: str | None = None, error: str | None = None, output: str | None = None) -> None:
        now = time.time()
        if self._render_state_path and self._render_token:
            try:
                owner = json.loads(self._render_state_path.read_text(encoding="utf-8"))
                if owner.get("owner_token") == self._render_token:
                    owner.update({"phase": phase, "current_scene": current_scene,
                                  "completed_scenes": self._completed_scenes, "updated_at": now})
                    _atomic_json(self._render_state_path, owner)
            except (OSError, ValueError):
                pass
        if self._job_state is None or not self._job_state.get("attempts"):
            return
        attempt = self._job_state["attempts"][-1]
        attempt.update({"phase": phase, "current_scene": current_scene,
                        "completed_scenes": list(self._completed_scenes), "updated_at": now})
        if status:
            attempt["status"] = status
            attempt["finished_at"] = now
            self._job_state["status"] = status
        if error:
            attempt["error"] = error
        if output:
            attempt["output"] = output
            attempt["output_sha256"] = file_digest(Path(output))
        _atomic_json(self.root / ".fabric" / "job-state.json", self._job_state)

    def _render_work(self, *, selected: list[str] | None, output_override: Path | None, performance: str) -> Path:
        resolved_events = resolve_timeline_events(self.root, self.timeline)
        self._creative_preflight = self._creative_preflight_report()
        failed_sfx = [item for item in self._creative_preflight.get("sfx_level_checks", []) if item["status"] == "failed"]
        if failed_sfx:
            _atomic_json(self.root / ".fabric" / "quality-report.json", {
                "creative_preset": self.timeline.get("creative_preset"), "pre_render_status": "failed",
                "sfx_level_checks": self._creative_preflight["sfx_level_checks"],
                "findings": self._creative_preflight["findings"], "visual_review_status": "not_started"})
            first = failed_sfx[0]
            raise ValueError(f"SFX {first['source']} превышает лимит пресета: {first['adjusted_peak_dbfs']:.2f} "
                             f"dBFS, допустимо {first['maximum_dbfs']:.2f} dBFS. Уменьшите громкость дорожки.")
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
            self._record_progress("rendering_scene", current_scene=scene["id"])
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
            event_times = self._scene_event_times(scene, resolved_events) if scene["kind"] == "overlay" else None
            force = bool(selected and scene["id"] in selected)
            was_cached = False
            if cached.is_file() and not force:
                cached_validation = self._inspect_cached_scene(cached, scene, event_times)
                was_cached = bool(cached_validation["valid"])
                if not was_cached:
                    failed = self._preserve_failed_scene(cached, scene, cached_validation)
                    print(f"Кэш сцены {scene['id']} отклонён: {cached_validation['reason']}; сохранён {failed}")
            if not cached.is_file() or force:
                tmp = cached.with_name(f".{cached.stem}.rendering{cached.suffix}")
                if tmp.is_file():
                    stale = self._preserve_failed_scene(tmp, scene, {
                        "valid": False, "reason_code": "orphaned_temporary", "reason":
                        "Временный файл найден до нового запуска; он сохранён для диагностики.",
                    })
                    print(f"Старый временный файл сцены {scene['id']} сохранён: {stale}")
                try:
                    if engine_name == "source":
                        source = project_file(self.root, scene["source"], label=f"сцена {scene['id']} / source")
                        self._validate_source_duration(source, scene)
                        shutil.copy2(source, tmp)
                    else:
                        preset_id = self.timeline.get("creative_preset")
                        self._adapters()[engine_name].render_scene(self.root, scene, tmp,
                                                                  fps=self.timeline["fps"], width=self.timeline["width"],
                                                                  height=self.timeline["height"], duration_frames=scene["duration_frames"],
                                                                  performance=performance,
                                                                  creative_preset=preset_id,
                                                                  guardrails=get_preset(preset_id)["guardrails"] if preset_id else {})
                    if not tmp.is_file():
                        raise RuntimeError(f"Сцена {scene['id']} не создала файл результата")
                    validation = self._inspect_cached_scene(tmp, scene, event_times)
                    if not validation["valid"]:
                        failed = self._preserve_failed_scene(tmp, scene, validation)
                        if engine_name == "hyperframes":
                            self._adapters()[engine_name].record_render_failure(scene["id"], str(validation["reason"]))
                        raise RuntimeError(f"Результат сцены {scene['id']} отклонён: {validation['reason']}. "
                                           f"Результат и вывод FFprobe сохранены в {failed}")
                    tmp.replace(cached)
                    if engine_name == "hyperframes":
                        self._adapters()[engine_name].record_render_success(scene)
                except Exception as exc:
                    if tmp.is_file():
                        failed = self._preserve_failed_scene(tmp, scene, {
                            "valid": False, "reason_code": "render_error", "reason": str(exc),
                        })
                        print(f"Диагностический файл сцены {scene['id']} сохранён: {failed}")
                    raise
            rendered[scene["id"]] = cached
            if scene["id"] not in self._completed_scenes:
                self._completed_scenes.append(scene["id"])
            self._record_progress("scene_complete")
            print(f"{'Кэш' if was_cached else 'Рендер'}: {scene['id']} ({engine_name})")

        self._record_progress("assembling")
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
        if temp_output.is_file():
            self._preserve_failed_render(temp_output, "Незавершённый временный MP4 найден перед новой сборкой.")
        try:
            self._assemble(rendered, temp_output, performance=performance)
            if self.timeline.get("audio_master", False):
                self._master_audio(temp_output)
            self._verify_output(temp_output)
            temp_output.replace(output)
        except Exception as exc:
            if temp_output.is_file():
                self._preserve_failed_render(temp_output, str(exc))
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
        preset_id = self.timeline.get("creative_preset")
        report = {"output": str(output), "engine": self.selected_engine(), "mode": self.timeline.get("mode", "auto"),
                  "creative_preset": preset_id,
                  "creative_preset_guardrails": get_preset(preset_id)["guardrails"] if preset_id else None,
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
        self._record_progress("quality_control")
        report["quality_control"] = self._write_quality_report(output, resolved_events)
        quality_path = self.root / ".fabric" / "quality-report.json"
        quality_path.write_text(json.dumps(report["quality_control"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return output

    def _preserve_failed_render(self, path: Path, reason: str) -> Path:
        destination_dir = self.root / ".fabric" / "failed-renders"
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / f"{path.stem}-{time.time_ns()}{path.suffix or '.bin'}"
        path.replace(destination)
        _, probe = _probe_details(destination)
        details = {"artifact": destination.name, "original_name": path.name,
                   "reason": reason, "ffprobe": probe}
        diagnostic = destination.with_name(destination.name + ".diagnostic.json")
        diagnostic.write_text(json.dumps(details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return destination

    def _creative_preflight_report(self) -> dict[str, Any]:
        preset_id = self.timeline.get("creative_preset")
        if not preset_id:
            return {"status": "not_configured", "findings": [], "unverified_scenes": []}
        findings: list[dict[str, Any]] = []
        unverified = [scene["id"] for scene in self.timeline["scenes"] if not scene.get("creative_metrics")]
        unscanned = [scene["id"] for scene in self.timeline["scenes"] if not scene.get("composition")]
        sfx_checks: list[dict[str, Any]] = []
        ceiling = float(get_preset(preset_id)["guardrails"]["sfx_peak_dbfs_max"])
        for track in self.timeline.get("audio_tracks", []):
            if track.get("role") != "sfx":
                continue
            source = project_file(self.root, track["source"], label="SFX audio")
            measured = _audio_loudness(source)
            source_peak = measured.get("true_peak_dbfs")
            gain = float(track.get("volume", 1.0))
            actual_peak = (float(source_peak) + 20 * math.log10(gain)) if isinstance(source_peak, (int, float)) and gain > 0 else None
            frame = track.get("_resolved_start_frame", track.get("start_frame", 0))
            check = {"source": track["source"], "scene_id": "timeline", "frame": frame,
                     "time_seconds": frame / self.timeline["fps"] if isinstance(frame, int) else None,
                     "category": track.get("category", "unknown"), "source_true_peak_dbfs": source_peak,
                     "gain": gain, "adjusted_peak_dbfs": actual_peak, "maximum_dbfs": ceiling,
                     "status": "unavailable" if actual_peak is None else "passed" if actual_peak <= ceiling else "failed"}
            sfx_checks.append(check)
            if check["status"] == "failed":
                findings.append({"scene_id": "timeline", "frame": frame, "time_seconds": check["time_seconds"],
                                 "rule": "sfx_peak_dbfs", "actual": actual_peak, "allowed": ceiling,
                                 "recommendation": f"Уменьшите volume дорожки {track['source']} до разрешённого пика."})
        placeholder_patterns = (("ReelKit template", "service_template_text"), ("lorem ipsum", "placeholder_text"),
                                ("replace with your", "placeholder_text"), ("your text here", "placeholder_text"))
        for scene in self.timeline["scenes"]:
            composition = scene.get("composition")
            if not composition:
                continue
            path = project_file(self.root, composition, label=f"сцена {scene['id']} / composition")
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for marker, rule in placeholder_patterns:
                match = re.search(re.escape(marker), content, re.IGNORECASE)
                if match:
                    findings.append({"scene_id": scene["id"], "frame": scene["start_frame"], "rule": rule,
                                     "time_seconds": scene["start_frame"] / self.timeline["fps"],
                                     "actual": marker, "allowed": "no visible template/placeholder copy",
                                     "recommendation": "Удалите служебный текст или замените его содержимым проекта.",
                                     "source_file": composition})
        preflight_status = ("failed" if any(item["status"] == "failed" for item in sfx_checks) else
                            "review" if findings or unverified or any(item["status"] == "unavailable" for item in sfx_checks)
                            else "passed")
        return {"status": preflight_status, "findings": findings, "sfx_level_checks": sfx_checks,
                "unverified_scenes": unverified, "unscanned_scenes": unscanned,
                "verification_scope": "creative_metrics are author-declared; arbitrary JavaScript/React is not statically analyzed"}

    def _event_sync_report(self, resolved_events: list[dict[str, Any]]) -> dict[str, Any]:
        fps = float(self.timeline["fps"])
        audio_frames = {track.get("start_event"): track.get("_resolved_start_frame", track.get("start_frame", 0))
                       for track in self.timeline.get("audio_tracks", []) if track.get("start_event")}
        event_frames = {event["id"]: int(event["frame"]) for event in resolved_events}
        comparisons: list[dict[str, Any]] = []
        unpaired: list[str] = []
        for scene in self.timeline["scenes"]:
            composition = scene.get("composition")
            if not composition:
                continue
            path = project_file(self.root, composition, label=f"сцена {scene['id']} / composition")
            try:
                html = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for tag in re.findall(r"<[^>]+>", html):
                event_match = re.search(r"data-fabric-event-id=['\"]([^'\"]+)['\"]", tag, re.IGNORECASE)
                start_match = re.search(r"data-start=['\"]([^'\"]+)['\"]", tag, re.IGNORECASE)
                if not event_match or not start_match:
                    continue
                event_id = event_match.group(1)
                try:
                    visual_frame = int(scene["start_frame"]) + round(float(start_match.group(1)) * fps)
                except (TypeError, ValueError):
                    unpaired.append(event_id)
                    continue
                expected_frame = event_frames.get(event_id)
                audio_frame = audio_frames.get(event_id, expected_frame)
                if expected_frame is None or audio_frame is None:
                    unpaired.append(event_id)
                    continue
                delta = abs(visual_frame - int(audio_frame))
                comparisons.append({"event_id": event_id, "scene_id": scene["id"], "visual_frame": visual_frame,
                                    "audio_frame": int(audio_frame), "delta_frames": delta,
                                    "status": "passed" if delta <= 1 else "failed"})
        return {"status": ("failed" if any(row["status"] == "failed" for row in comparisons) else
                            "passed" if comparisons and not unpaired else "unverified"),
                "tolerance_frames": 1, "comparisons": comparisons, "unpaired_event_ids": sorted(set(unpaired)),
                "note": "Сверяются только элементы с data-fabric-event-id и заявленные таймкоды audio_tracks/events."}

    def _write_quality_report(self, output: Path, resolved_events: list[dict[str, Any]]) -> dict[str, Any]:
        media = _probe(output)
        video = next(item for item in media.get("streams", []) if item.get("codec_type") == "video")
        audio = next((item for item in media.get("streams", []) if item.get("codec_type") == "audio"), None)
        duration = float(media.get("format", {}).get("duration", 0) or 0)
        audio_quality: dict[str, Any] | None = None
        if audio:
            try:
                target_lufs = float(load_config().get("render", {}).get("target_lufs", -14))
            except (OSError, ValueError, TypeError, AttributeError):
                target_lufs = -14.0
            audio_quality = _audio_loudness(output, target_lufs)
        preset_id = self.timeline.get("creative_preset")
        sfx_checks = [dict(item) for item in self._creative_preflight.get("sfx_level_checks", [])]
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
        peak = audio_quality.get("true_peak_dbfs") if audio_quality else None
        clipping_status = ("not_applicable" if peak is None else "failed" if peak >= 0 else
                           "review" if peak > -1 else "passed")
        creative_findings = list(self._creative_preflight.get("findings", []))
        if clipping_status == "failed":
            creative_findings.append({"scene_id": "timeline", "frame": None, "time_seconds": None,
                                      "rule": "audio_clipping", "actual": peak, "allowed": "< 0 dBFS",
                                      "recommendation": "Уменьшите общий уровень и повторите мастеринг."})
        for check in sfx_checks:
            if check["status"] == "failed":
                source_track = next((track for track in self.timeline.get("audio_tracks", [])
                                     if track.get("source") == check["source"] and track.get("role") == "sfx"), {})
                frame = source_track.get("_resolved_start_frame", source_track.get("start_frame"))
                creative_findings.append({"scene_id": "timeline", "frame": frame,
                                          "time_seconds": frame / self.timeline["fps"] if isinstance(frame, int) else None,
                                          "rule": "sfx_peak_dbfs", "actual": check["adjusted_peak_dbfs"],
                                          "allowed": check["maximum_dbfs"],
                                          "recommendation": "Уменьшите громкость SFX и повторите рендер."})
        creative_findings.extend({"scene_id": row.get("scene_id", "timeline"), "frame": row.get("audio_frame"),
                                  "time_seconds": row.get("audio_frame") / self.timeline["fps"] if row.get("audio_frame") is not None else None,
                                  "rule": "visual_audio_event_sync", "actual": row.get("delta_frames"),
                                  "allowed": 1, "recommendation": "Сдвиньте визуальное событие к опорному аудиособытию."}
                                 for row in self._event_sync_report(resolved_events)["comparisons"]
                                 if row["status"] == "failed")
        return {"technical_status": "passed", "checks": {"format": "MP4", "video_codec": video.get("codec_name"),
                "width": video.get("width"), "height": video.get("height"), "fps": _ratio(video.get("avg_frame_rate")),
                "duration_seconds": duration, "audio_codec": audio.get("codec_name") if audio else None,
                "audio_present": bool(audio), "expected_audio_present": not self._expected_audio or bool(audio)},
                "audio_quality": audio_quality,
                "audio_review_status": (audio_quality.get("status") if audio_quality else "not_applicable"),
                "audio_clipping_status": clipping_status,
                "sfx_level_checks": sfx_checks,
                "event_sync": self._event_sync_report(resolved_events),
                "creative_qc": {"status": ("failed" if creative_findings else
                                              "review" if self._creative_preflight["status"] == "review" or
                                              clipping_status == "review" or any(row["status"] == "unavailable" for row in sfx_checks) else "passed"),
                                "pre_render_status": self._creative_preflight["status"],
                                "declared_metric_scope": self._creative_preflight.get("verification_scope"),
                                "unverified_scenes": self._creative_preflight.get("unverified_scenes", []),
                                "unscanned_scenes": self._creative_preflight.get("unscanned_scenes", []),
                                "findings": creative_findings,
                                "actual_ocr_text_overlap": "not_measured",
                                "actual_camera_zoom": "not_measured_by_available_ffmpeg_filters",
                                "template_scan": "partial" if self._creative_preflight.get("unscanned_scenes") else "completed"},
                "sampled_frames": [str(path) for path in sampled], "contact_sheet": contact_sheet,
                "visual_review_status": "pending_visual_inspection",
                "visual_findings": [],
                "note": "FFprobe и контактный лист подтверждают технические параметры и дают кадры для осмотра; автоматическая визуальная проверка качества не выполнена."}

    def _scene_event_times(self, scene: dict[str, Any], resolved_events: list[dict[str, Any]]) -> list[float]:
        """Collect event anchors and local HyperFrames clip starts as alpha-sampling hints."""
        fps = float(self.timeline["fps"])
        start_frame = int(scene["start_frame"])
        end_frame = start_frame + int(scene["duration_frames"])
        positions = [(int(event["frame"]) - start_frame) / fps for event in resolved_events
                     if start_frame <= int(event["frame"]) < end_frame]
        composition = scene.get("composition")
        if isinstance(composition, str):
            html_path = project_file(self.root, composition, label=f"сцена {scene['id']} / composition")
            try:
                html = html_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                html = ""
            for tag in re.findall(r"<[^>]+>", html):
                if "data-track-index" not in tag or "data-duration" not in tag:
                    continue
                match = re.search(r"\bdata-start\s*=\s*['\"]([^'\"]+)['\"]", tag, re.IGNORECASE)
                if not match:
                    continue
                try:
                    position = float(match.group(1))
                except ValueError:
                    continue
                if math.isfinite(position) and 0 <= position < scene["duration_frames"] / fps:
                    positions.append(position)
        return sorted(set(positions))

    def _preserve_failed_scene(self, path: Path, scene: dict[str, Any], inspection: dict[str, Any]) -> Path | None:
        if not path.is_file():
            return None
        if "ffprobe" not in inspection:
            _, probe_details = _probe_details(path)
            inspection = {**inspection, "ffprobe": probe_details}
        destination_dir = self.root / ".fabric" / "failed-scenes"
        destination_dir.mkdir(parents=True, exist_ok=True)
        suffix = path.suffix or ".bin"
        destination = destination_dir / f"{scene['id']}-{time.time_ns()}{suffix}"
        path.replace(destination)
        details = {
            "scene_id": scene.get("id"),
            "scene_engine": scene.get("engine"),
            "scene_kind": scene.get("kind"),
            "artifact": destination.name,
            "original_temporary_name": path.name,
            "reason_code": inspection.get("reason_code"),
            "reason": inspection.get("reason"),
            "expected": inspection.get("expected"),
            "actual": inspection.get("actual"),
            "alpha_validation": inspection.get("alpha"),
            "ffprobe": inspection.get("ffprobe"),
        }
        report = destination.with_name(destination.name + ".diagnostic.json")
        report.write_text(json.dumps(details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return destination

    def _inspect_cached_scene(self, path: Path, scene: dict[str, Any],
                              event_times: list[float] | None = None) -> dict[str, Any]:
        expected_duration = scene["duration_frames"] / self.timeline["fps"]
        if not path.is_file():
            return {"valid": False, "reason_code": "decode_error", "reason": f"Файл сцены не создан: {path}"}
        if _is_still(path):
            valid = scene["kind"] == "video"
            return {"valid": valid, "reason_code": None if valid else "no_video",
                    "reason": None if valid else "Для overlay требуется видеодорожка, получено неподвижное изображение."}

        media, probe_details = _probe_details(path)
        if media is None:
            return {"valid": False, "reason_code": "decode_error",
                    "reason": f"Ошибка FFprobe: {probe_details.get('error')}; {str(probe_details.get('stderr', ''))[-1200:]}",
                    "expected": {"duration_seconds": expected_duration}, "ffprobe": probe_details}
        streams = media.get("streams", [])
        stream = next((item for item in streams if item.get("codec_type") == "video"), None)
        if stream is None:
            return {"valid": False, "reason_code": "no_video",
                    "reason": "Видеодорожка отсутствует: FFprobe не обнаружил stream с codec_type=video.",
                    "expected": {"duration_seconds": expected_duration},
                    "actual": {"streams": streams}, "ffprobe": probe_details}
        if path.stat().st_size < 512:
            return {"valid": False, "reason_code": "decode_error",
                    "reason": f"Результат слишком мал для видеосцены: {path.stat().st_size} байт (минимум 512).",
                    "expected": {"minimum_size_bytes": 512}, "actual": {"size_bytes": path.stat().st_size},
                    "ffprobe": probe_details}

        raw_duration = stream.get("duration") or media.get("format", {}).get("duration")
        try:
            actual_duration = float(raw_duration)
        except (TypeError, ValueError):
            actual_duration = math.nan
        frame_tolerance = max(0.5 / self.timeline["fps"], 0.005)
        duration_expected = {"seconds": expected_duration, "frames": scene["duration_frames"],
                             "fps": self.timeline["fps"], "tolerance_seconds": frame_tolerance}
        duration_actual = {"seconds": actual_duration if math.isfinite(actual_duration) else raw_duration}
        if not math.isfinite(actual_duration):
            return {"valid": False, "reason_code": "duration",
                    "reason": f"Некорректная длительность сцены {scene['id']}: ожидалось {expected_duration:.3f} с, "
                              f"FFprobe сообщил {raw_duration!r}.",
                    "expected": duration_expected, "actual": duration_actual, "ffprobe": probe_details}
        delta = actual_duration - expected_duration
        if scene.get("engine") == "source":
            bad_duration = (delta < -frame_tolerance and not scene.get("hold_last_frame", False)) or (
                delta > frame_tolerance and not scene.get("trim_source", False))
        else:
            bad_duration = abs(delta) > frame_tolerance
        if bad_duration:
            return {"valid": False, "reason_code": "duration",
                    "reason": f"Некорректная длительность сцены {scene['id']}: ожидалось {expected_duration:.3f} с "
                              f"({scene['duration_frames']} кадров при {self.timeline['fps']} FPS, допуск "
                              f"±{frame_tolerance:.3f} с), фактически {actual_duration:.6f} с.",
                    "expected": duration_expected, "actual": duration_actual, "ffprobe": probe_details}

        if scene.get("engine") != "source":
            expected_size = {"width": self.timeline["width"], "height": self.timeline["height"]}
            actual_size = {"width": stream.get("width"), "height": stream.get("height")}
            if actual_size != expected_size:
                return {"valid": False, "reason_code": "resolution",
                        "reason": f"Некорректное разрешение сцены {scene['id']}: ожидалось "
                                  f"{expected_size['width']}×{expected_size['height']}, фактически "
                                  f"{actual_size['width']}×{actual_size['height']}.",
                        "expected": expected_size, "actual": actual_size, "ffprobe": probe_details}
            fps_raw = stream.get("avg_frame_rate") or stream.get("r_frame_rate")
            actual_fps = _ratio(fps_raw)
            if not actual_fps or abs(actual_fps - self.timeline["fps"]) > 0.01:
                return {"valid": False, "reason_code": "fps",
                        "reason": f"Некорректный FPS сцены {scene['id']}: ожидалось {self.timeline['fps']} FPS, "
                                  f"фактически {actual_fps:.6f} FPS (avg/r_frame_rate={fps_raw!r}).",
                        "expected": {"fps": self.timeline["fps"]},
                        "actual": {"fps": actual_fps or None, "avg_or_r_frame_rate": fps_raw},
                        "ffprobe": probe_details}

        if scene["kind"] != "overlay":
            return {"valid": True, "ffprobe": probe_details}
        alpha = _inspect_decoded_alpha(path, media, event_times)
        if not alpha.get("valid"):
            detail = str(alpha.get("reason", "прозрачность не подтверждена"))
            reason_code = "decode_error" if detail.startswith("ошибка декодирования") else "transparency"
            return {"valid": False, "reason_code": reason_code,
                    "reason": f"Прозрачность overlay-сцены {scene['id']}: {detail}.",
                    "expected": {"decoded_transparency": True, "visible_pixels_in_some_frames": True},
                    "actual": {"alpha_validation": "failed"}, "alpha": alpha, "ffprobe": probe_details}
        return {"valid": True, "alpha": alpha, "ffprobe": probe_details}

    def _valid_cached_scene(self, path: Path, scene: dict[str, Any],
                            event_times: list[float] | None = None) -> bool:
        return bool(self._inspect_cached_scene(path, scene, event_times).get("valid"))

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
            music_tracks = audio_roles.get("music", [])
            if voices and music_tracks:
                voice_input = voices[0]
                if len(voices) > 1:
                    filters.append(f"{''.join(voices)}amix=inputs={len(voices)}:duration=longest:normalize=0[voicemix]")
                    voice_input = "[voicemix]"
                voice_outputs = ["[voicekeep]", *(f"[voiceside{index}]" for index in range(len(music_tracks)))]
                filters.append(f"{voice_input}asplit={len(voice_outputs)}{''.join(voice_outputs)}")
                audio_labels = [label for label in audio_labels if label not in voices]
                audio_labels.append("[voicekeep]")
                ducked_music: dict[str, str] = {}
                for index, (label, voice_sidechain) in enumerate(zip(music_tracks, voice_outputs[1:])):
                    output_label = f"duckedmusic{index}"
                    filters.append(
                        f"{label}{voice_sidechain}sidechaincompress="
                        f"threshold={float(ducking.get('threshold', 0.04)):.6f}:"
                        f"ratio={float(ducking.get('ratio', 4.0)):.6f}:"
                        f"attack={float(ducking.get('attack_ms', 20)):.3f}:"
                        f"release={float(ducking.get('release_ms', 300)):.3f}[{output_label}]"
                    )
                    ducked_music[label] = f"[{output_label}]"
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
        started_at = float(state.get("process_started_at") or state.get("started_at", 0) or 0)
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

    job_state_path = root / ".fabric" / "job-state.json"
    try:
        job_state = json.loads(job_state_path.read_text(encoding="utf-8"))
        attempt = job_state.get("attempts", [])[-1]
        attempt.update({"status": "cancelled", "phase": "cancelled", "finished_at": time.time(),
                        "completed_scenes": state.get("completed_scenes", []),
                        "error": "Рендер остановлен пользователем.", "updated_at": time.time()})
        job_state["status"] = "cancelled"
        _atomic_json(job_state_path, job_state)
    except (OSError, ValueError, AttributeError, IndexError, TypeError):
        pass
    _cleanup_project_cache_temporaries(root)
    timeline_data = json.loads((root / "fabric.timeline.json").read_text(encoding="utf-8-sig"))
    output_value = state.get("output_override") or str(root / timeline_data.get("output", "output/final.mp4"))
    output = Path(output_value).resolve()
    if output.is_relative_to(root):
        partial_output = output.with_name(f".{output.stem}.rendering{output.suffix}")
        partial_output.unlink(missing_ok=True)
    state_path.unlink(missing_ok=True)
