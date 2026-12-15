from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from .config import ROOT, engine_settings, load_config
from .jobs import engine_edit, job_dir, read_job, set_status, stage_inputs
from .presets import get_preset

SCRIPTS = ROOT / "plugins" / "it-reelsmaker" / "skills" / "it-reelsmaker" / "scripts"
LOCAL_FFMPEG_BIN = ROOT / "runtime" / "tools" / "ffmpeg" / "bin"
if LOCAL_FFMPEG_BIN.is_dir():
    # Child processes (including legacy scripts, ffprobe calls, and npm-launched
    # render helpers) inherit this process-local PATH without changing Windows PATH.
    os.environ["PATH"] = str(LOCAL_FFMPEG_BIN) + os.pathsep + os.environ.get("PATH", "")
    os.environ.setdefault("FFMPEG_BINARY", str(LOCAL_FFMPEG_BIN / "ffmpeg.exe"))
    os.environ.setdefault("FFPROBE_BINARY", str(LOCAL_FFMPEG_BIN / "ffprobe.exe"))
_ACTIVE: dict[str, subprocess.Popen] = {}
_ACTIVE_LOCK = threading.Lock()


def run(args: list[str], cwd: Path = ROOT, log: Path | None = None, job_path: Path | None = None) -> None:
    key = str(job_path.resolve()) if job_path else None
    process_file = job_path / "work" / "process.json" if job_path else None
    process_identity = None
    try:
        proc = subprocess.Popen(args, cwd=cwd, text=True, encoding="utf-8", errors="replace", stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        if key:
            with _ACTIVE_LOCK: _ACTIVE[key] = proc
            (job_path / "work").mkdir(parents=True, exist_ok=True)
            try:
                import psutil
            except ImportError as exc:
                proc.kill()
                proc.wait()
                raise RuntimeError("Для безопасной отмены задач установите psutil в локальную .venv") from exc
            try:
                created = psutil.Process(proc.pid).create_time()
            except psutil.Error as exc:
                proc.kill()
                proc.wait()
                raise RuntimeError(f"Не удалось получить время создания процесса: {exc}") from exc
            process_identity = {"pid": proc.pid, "create_time": created}
            temp_marker = process_file.with_name(f".{process_file.name}.{proc.pid}.tmp")
            temp_marker.write_text(json.dumps(process_identity), encoding="utf-8")
            os.replace(temp_marker, process_file)
        stdout, stderr = proc.communicate()
        result = subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
    except OSError as exc:
        raise RuntimeError(f"Не удалось запустить {args[0]}: {exc}") from exc
    finally:
        if 'key' in locals() and key:
            with _ACTIVE_LOCK: _ACTIVE.pop(key, None)
            try:
                if process_identity and json.loads(process_file.read_text(encoding="utf-8")) == process_identity:
                    process_file.unlink()
            except (OSError, ValueError): pass
    if log:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            stream.write("$ " + subprocess.list2cmdline(args) + "\n" + result.stdout + result.stderr + "\n")
    if result.stdout:
        print(result.stdout.rstrip())
    if result.returncode:
        raise RuntimeError(f"Команда завершилась с кодом {result.returncode}: {subprocess.list2cmdline(args)}\n{result.stderr[-2500:]}")


def setup_project_config() -> tuple[dict, Path]:
    config = load_config()
    project = config["workspace"]
    project.mkdir(parents=True, exist_ok=True)
    for name in ("edit", "brands", "memes", "refs"):
        (project / name).mkdir(parents=True, exist_ok=True)
    settings = engine_settings(config)
    # The existing kit already fixes the ReelKit canvas to 1080x1920 at 30 fps.
    settings_file = project / "it-reelsmaker.json"
    old = json.loads(settings_file.read_text(encoding="utf-8-sig")) if settings_file.is_file() else {}
    for key, value in settings.items():
        if key not in old or key in ("project_root", "remotion_dir", "assets_dir"):
            old[key] = value
    tmp = settings_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(old, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, settings_file)
    return config, project


def doctor() -> int:
    config, project = setup_project_config()
    result = subprocess.run([sys.executable, str(SCRIPTS / "doctor.py"), "--remotion", str(config["remotion_project"])],
                            cwd=project, text=True, encoding="utf-8", errors="replace")
    checks = {
        "Python 3.12": sys.version_info[:2] == (3, 12),
        "faster-whisper": __import__("importlib.util", fromlist=["find_spec"]).find_spec("faster_whisper") is not None,
        "Remotion project": (config["remotion_project"] / "package.json").is_file(),
    }
    for label, ok in checks.items(): print(f"{'OK' if ok else 'НЕТ'}: {label}")
    return max(result.returncode, 0 if all(checks.values()) else 1)


def inspect(job_id: str) -> None:
    path = job_dir(job_id)
    (path / "work" / "cancel.requested").unlink(missing_ok=True)
    job = read_job(path)
    cfg, project = setup_project_config()
    sources = stage_inputs(path, job)
    edit = engine_edit(path)
    core_edit = edit
    set_status(path, "analyzing")
    engine_voice = edit / "sources" / sources["voice"].name
    # transcribe.py treats bare edit/source arguments as its full mode; passing
    # an explicit "full" is parsed as another positional "edit" argument.
    script(SCRIPTS / "transcribe.py", [str(edit), str(engine_voice), "--model",
            cfg["transcription"]["model"], "--compute", cfg["transcription"]["compute_type"]] +
           ([] if cfg["transcription"]["language"] == "auto" else ["--language", cfg["transcription"]["language"]]),
           project, path / "work" / "render.log", path)
    edit = core_edit
    transcript = edit / "transcripts" / f"{sources['voice'].stem}.json"
    if transcript.is_file():
        shutil.copy2(transcript, path / "work" / "transcript.json")
    # Probe every asset with ffprobe and preserve the output as useful Codex context.
    facts = {}
    for name, media in sources.items():
        if media.suffix.lower() in {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".mp3", ".wav", ".m4a", ".ogg", ".opus"}:
            proc = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(media)],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode == 0: facts[name] = json.loads(proc.stdout)
    (path / "work" / "media-probe.json").write_text(json.dumps(facts, indent=2), encoding="utf-8")
    for video in (p for p in sources.values() if p.name.startswith("video_")):
        frames = edit / "frames" / video.stem
        frames.mkdir(parents=True, exist_ok=True)
        media_probe = facts.get(next((name for name, media in sources.items() if media == video), ""), {})
        duration = float(media_probe.get("format", {}).get("duration", 0) or 0)
        if duration <= 0:
            print(f"Предупреждение: не определена длительность {video.name}; кадры не извлечены.")
            continue
        interval = max(1.0, duration / 24)
        ff = subprocess.run(["ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(video),
                            "-vf", f"fps=1/{interval},scale=320:-1", "-frames:v", "24", str(frames / "%03d.jpg")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if ff.returncode: print(f"Предупреждение: кадры для {video.name} не извлечены: {ff.stderr[-500:]}")
        elif frames.exists():
            try:
                from PIL import Image, ImageDraw
                pics = sorted(frames.glob("*.jpg"))
                if pics:
                    tiles = []
                    for n, image_path in enumerate(pics):
                        with Image.open(image_path) as im:
                            im = im.convert("RGB"); im.thumbnail((320, 180))
                            tile = Image.new("RGB", (320, 208), "#111111")
                            tile.paste(im, ((320-im.width)//2, 0))
                            ImageDraw.Draw(tile).text((8, 184), f"{min(n * interval, duration):.1f}s  {image_path.name}", fill="white")
                            tiles.append(tile)
                    cols = 4; rows = (len(tiles) + cols - 1) // cols
                    sheet = Image.new("RGB", (cols * 320, rows * 208), "#222222")
                    for n, tile in enumerate(tiles): sheet.paste(tile, ((n % cols) * 320, (n // cols) * 208))
                    sheet.save(edit / "frames" / f"{video.stem}-contact.jpg", quality=88)
            except ImportError:
                print("Pillow не установлен: контактный лист не собран; доступна папка отдельных кадров.")
    if facts:
        duration_report = {name: float(item.get("format", {}).get("duration", 0) or 0) for name, item in facts.items()}
        (path / "work" / "media-durations.json").write_text(json.dumps(duration_report, indent=2), encoding="utf-8")
    print(f"Материалы скопированы в {edit / 'sources'}; оригиналы не изменялись.")


def script(file: Path, args: list[str], cwd: Path, log: Path | None = None, job_path: Path | None = None) -> None:
    run([sys.executable, str(file), *args], cwd, log, job_path)


def plan(job_id: str) -> None:
    path = job_dir(job_id)
    job = read_job(path)
    _, project = setup_project_config()
    edit = project / "edit" / path.name
    if not edit.exists(): raise RuntimeError("Сначала выполните inspect для транскрибации и анализа")
    set_status(path, "planning")
    voice = next((p for p in (edit / "sources").iterdir() if p.name.startswith("voice.")), None)
    if not voice: raise RuntimeError("Не найдена копия дикторского файла в edit/<id>/sources")
    original_videos = [p for p in (edit / "sources").glob("video_*.*")]
    cut = {"fps": job["output"]["fps"], "level": False, "scale": "auto", "sources": {"voice": {
        "file": voice.relative_to(project).as_posix(),
        "transcript": (edit / "transcripts" / f"{voice.stem}.json").relative_to(project).as_posix()}},
        "ranges": [], "picture": []}
    # Codex supplies the semantic shot/range plan after inspecting transcript and contact sheets.
    for i, media in enumerate(original_videos, 1): cut["sources"][f"video_{i}"] = {"file": media.relative_to(project).as_posix(), "strangers": []}
    try:
        voice_info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_format", "-of", "json", str(voice)],
            capture_output=True, text=True, encoding="utf-8").stdout)
        duration = float(voice_info["format"]["duration"])
    except Exception:
        duration = 0.0
    if duration >= 1:
        cut["ranges"] = [{"source": "voice", "start": 0.0, "end": duration}]
    if original_videos and duration:
        cut["picture"] = [{"from": "start", "to": "end", "shots": [{"source": f"video_{i}", "start": 0.0,
                           "move": "still", "what": "TODO semantic shot", "why": "TODO: replace with a reviewed source excerpt matched to the narration"}
                           for i in range(1, len(original_videos) + 1)]}]
    (edit / "cut.json").write_text(json.dumps(cut, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    style_map = {"premium": ("marker", "minimal", "calm", "expert-clip"),
                 "dynamic": ("marker", "active", "punchy", "entertaining"),
                 "advertising": ("Brand", "moderate", "feature", "ad")}
    if job.get("creative_preset"):
        selected_preset = get_preset(job["creative_preset"])
        reelkit = selected_preset["reelkit"]
        engine_style, intensity, tone, profile = (reelkit[key] for key in ("style", "intensity", "scene_tone", "profile"))
        subtitle_style = reelkit["subtitles"]
    else:
        engine_style, intensity, tone, profile = style_map[job["style"]]
        subtitle_style = "typewriter" if job["style"] == "premium" else "accent"
    script(SCRIPTS / "reelcfg.py", ["save", str(edit), "--set", f"style={engine_style}", f"intensity={intensity}",
           f"scene_tone={tone}", f"profile={profile}", f"subtitles={subtitle_style}",
           "workflow=standard"], project, path / "work" / "render.log", path)
    if job.get("brand"):
        script(SCRIPTS / "brand.py", ["use", job["brand"], "--edit", str(edit)], project, path / "work" / "render.log", path)
    script(SCRIPTS / "visual_plan.py", ["init", str(edit)], project, path / "work" / "render.log", path)
    with (edit / "reel.json").open("r+", encoding="utf-8") as stream:
        settings = json.load(stream); settings["voice"] = "off_camera"; settings["subtitles_lang"] = job["language"]
        stream.seek(0); json.dump(settings, stream, ensure_ascii=False, indent=2); stream.write("\n"); stream.truncate()
    staged = edit / "visual_plan.json"
    if staged.is_file(): shutil.copy2(staged, path / "work" / "visual-plan.json")
    planfile = path / "work" / "montage-plan.json"
    planfile.write_text(json.dumps({"status": "draft", "requires_codex_semantic_review": True,
                                    "engine_cut_file": str((edit / "cut.json").relative_to(project)),
                                    "transcript": str((edit / "transcripts" / f"{voice.stem}.json").relative_to(project)),
                                    "contact_frames": [str(p.relative_to(project)) for video in original_videos
                                                       for p in sorted((edit / "frames" / video.stem).glob("*.jpg"))],
                                    "style": job["style"], "creative_preset": job.get("creative_preset"),
                                    "approval_mode": job["approval_mode"]},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
    set_status(path, "awaiting_approval" if job["approval_mode"] == "manual" else "planning")
    print(f"Черновик структуры движка: {edit / 'cut.json'}. Замените временные picture shots смысловыми фрагментами по транскрипту и контактным листам.")


def render(job_id: str) -> None:
    path = job_dir(job_id)
    job = read_job(path)
    cfg, project = setup_project_config()
    edit = project / "edit" / path.name
    cutfile = edit / "cut.json"
    if not cutfile.is_file(): raise RuntimeError("Нет монтажного плана cut.json; выполните plan и сформируйте план на основе транскрипта")
    cut = json.loads(cutfile.read_text(encoding="utf-8-sig"))
    if not cut.get("ranges") or any(r.get("end", 0) <= r.get("start", 0) for r in cut["ranges"]):
        raise RuntimeError("cut.json не содержит корректных временных диапазонов речи")
    if any("TODO" in str(sh) for block in cut.get("picture", []) for sh in block.get("shots", [])):
        raise RuntimeError("В cut.json остались временные TODO кадры. Сначала Codex должен сопоставить изображения с озвучкой.")
    if not cut.get("picture"):
        raise RuntimeError("Для режима voiceover в cut.json нужны picture-блоки, покрывающие всю озвучку.")
    script(SCRIPTS / "cut.py", [str(edit), "--dry-run"], project, path / "work" / "render.log", path)
    if job["approval_mode"] == "manual":
        approval = path / "work" / "approved.json"
        if not approval.is_file() or json.loads(approval.read_text(encoding="utf-8-sig")).get("approved") is not True:
            set_status(path, "awaiting_approval")
            raise RuntimeError('Ручной режим: после подтверждения создайте work/approved.json с содержимым {"approved": true}')
    set_status(path, "rendering")
    log = path / "work" / "render.log"
    try:
        script(SCRIPTS / "cut.py", [str(edit)], project, log, path)
        script(SCRIPTS / "visual_plan.py", ["validate", str(edit)], project, log, path)
        brand_cfg = json.loads((edit / "reel.json").read_text(encoding="utf-8-sig"))
        brand_name = brand_cfg.get("brand")
        if not brand_name:
            raise RuntimeError("ReelKit требует настроенный brand. Создайте бренд через brand.py или укажите brand в job.json.")
        script(SCRIPTS / "brand.py", ["stage", brand_name, "--remotion", str(cfg["remotion_project"])], project, log, path)
        stage_args = ["stage", str(edit), "--remotion", str(cfg["remotion_project"]),
                      "--props", str(edit / "reelkit-props.json")]
        script(SCRIPTS / "visual_plan.py", stage_args, project, log, path)
        props = edit / "reelkit-props.json"
        if not props.is_file(): raise RuntimeError("visual_plan stage не создал reelkit-props.json")
        output = path / "output" / job["output"]["filename"]
        if output.exists(): output.unlink()
        script(SCRIPTS / "kit.py", ["render", str(edit), "--remotion", str(cfg["remotion_project"]),
               "--out", str(output), "--concurrency", str(min(2, int(cfg["render"]["concurrency"])))], project, log, path)
        if not output.is_file() and (edit / "final.mp4").is_file():
            shutil.copy2(edit / "final.mp4", output)
        if not output.is_file(): raise RuntimeError("Ни Remotion, ни cut.py не создали итоговый MP4")
        srt = path / "output" / "subtitles.srt"
        script(SCRIPTS / "subs.py", ["srt", str(edit), "--lang", job["language"], "--output", str(srt)], project, log)
        set_status(path, "quality_check")
        if not output.is_file() and (edit / "final.mp4").is_file():
            shutil.copy2(edit / "final.mp4", output)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if probe.returncode or not output.is_file() or output.stat().st_size < 1024:
            raise RuntimeError("MP4 не прошёл итоговую проверку ffprobe")
        media = json.loads(probe.stdout)
        video = next((s for s in media.get("streams", []) if s.get("codec_type") == "video"), None)
        audio = next((s for s in media.get("streams", []) if s.get("codec_type") == "audio"), None)
        if not video or not audio or int(video.get("width", 0)) != job["output"]["width"] or int(video.get("height", 0)) != job["output"]["height"]:
            raise RuntimeError("MP4 не прошёл проверку видео/аудио потоков или разрешения")
        thumb = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", "1", "-i", str(output),
                                "-frames:v", "1", "-q:v", "2", str(path / "output" / "cover.jpg")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        if thumb.returncode: raise RuntimeError(f"Не удалось извлечь обложку: {thumb.stderr[-1000:]}")
        report = {"output": str(output), "duration_seconds": float(media.get("format", {}).get("duration", 0)),
                  "width": video["width"], "height": video["height"], "video_codec": video.get("codec_name"),
                  "audio_codec": audio.get("codec_name"), "size_bytes": output.stat().st_size,
                  "checks": {"ffprobe": True, "video": True, "audio": True}}
        (path / "output" / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        for name in ("cut.json", "captions.json", "edl.json", "reel.json", "visual_plan.json", "reelkit-props.json", "transcripts"):
            source = edit / name
            if source.is_dir(): shutil.copytree(source, path / "work" / name, dirs_exist_ok=True)
            elif source.is_file(): shutil.copy2(source, path / "work" / name)
        set_status(path, "completed", output=str(output), duration=media.get("format", {}).get("duration"))
    except Exception as exc:
        status_file = path / "status.json"
        current = json.loads(status_file.read_text(encoding="utf-8-sig")) if status_file.is_file() else {}
        if current.get("status") != "cancelled":
            set_status(path, "failed", error=str(exc))
        raise


def cancel(job_id: str) -> None:
    path = job_dir(job_id)
    key = str(path.resolve())
    with _ACTIVE_LOCK:
        proc = _ACTIVE.get(key)
    process_file = path / "work" / "process.json"
    if not process_file.is_file():
        raise RuntimeError("Активный процесс этой задачи не найден")
    try:
        import psutil
        marker = json.loads(process_file.read_text(encoding="utf-8"))
        pid, expected_create_time = int(marker["pid"]), float(marker["create_time"])
        root = psutil.Process(pid)
        if abs(root.create_time() - expected_create_time) > 0.01:
            raise RuntimeError("PID процесса изменился после записи маркера; отмена остановлена для защиты от постороннего процесса")
        descendants = root.children(recursive=True)
        # Terminate descendants and root only after matching the recorded process identity.
        for child in reversed(descendants):
            try: child.terminate()
            except psutil.NoSuchProcess: pass
        try: root.terminate()
        except psutil.NoSuchProcess: pass
        _, alive = psutil.wait_procs([*descendants, root], timeout=10)
        for item in alive:
            try: item.kill()
            except psutil.NoSuchProcess: pass
        psutil.wait_procs(alive, timeout=5)
        if proc and proc.pid == pid:
            try: proc.wait(timeout=1)
            except subprocess.TimeoutExpired: pass
        set_status(path, "cancelled", pid=pid)
        print(f"Остановлено дерево процессов задачи PID {pid}")
    except ImportError as exc:
        raise RuntimeError("Для безопасной отмены задач установите psutil в локальную .venv") from exc
    except psutil.NoSuchProcess as exc:
        try: process_file.unlink()
        except OSError: pass
        raise RuntimeError("Процесс задачи уже завершился") from exc

