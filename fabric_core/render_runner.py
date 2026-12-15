from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .config import ROOT
from .timeline.models import load_timeline
from .timeline.validation import validate_timeline

RUNNER_ROOT = ROOT / "runtime" / "render-runner"
QUEUE = RUNNER_ROOT / "queue"
STATE = RUNNER_ROOT / "state"
LOGS = RUNNER_ROOT / "logs"
TASK_NAME = "RealsFabricLocalRenderRunner"
PERFORMANCE = {"low", "balanced", "high", "auto"}


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("Некорректный runner job ID") from exc


def _project_path(value: str) -> tuple[Path, str, dict[str, Any]]:
    candidate = Path(value).expanduser()
    path = (candidate if candidate.is_absolute() else ROOT / candidate).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError("Runner принимает проекты только внутри репозитория Reals Fabric")
    if not any(path.is_relative_to((ROOT / directory).resolve()) for directory in ("workspace", "examples")):
        raise ValueError("Проект runner должен находиться в workspace/ или examples/")
    root, raw = load_timeline(path)
    timeline = validate_timeline(root, raw)
    return root, root.relative_to(ROOT).as_posix(), timeline


def _state_path(job_id: str) -> Path:
    return STATE / f"{_id(job_id)}.json"


def submit(project: str, performance: str = "balanced", quick_preview: bool = False,
           *, resumed_from: str | None = None) -> dict[str, Any]:
    if performance not in PERFORMANCE:
        raise ValueError("performance должен быть low, balanced, high или auto")
    if not isinstance(quick_preview, bool):
        raise ValueError("quick_preview должен быть логическим")
    root, relative, timeline = _project_path(project)
    job_id = str(uuid.uuid4())
    request = {"schema_version": 1, "id": job_id, "project": relative, "performance": performance,
               "quick_preview": quick_preview, "created_at": time.time(), "resumed_from": resumed_from}
    QUEUE.mkdir(parents=True, exist_ok=True)
    state = {**request, "status": "queued", "phase": "queued", "updated_at": time.time(),
             "output": None, "log": str(LOGS / f"{job_id}.log")}
    _atomic_json(_state_path(job_id), state)
    _atomic_json(QUEUE / f"{job_id}.json", request)
    try:
        _start_installed_task()
    except Exception:
        raise
    return state


def _start_installed_task() -> None:
    try:
        owner = json.loads((RUNNER_ROOT / "daemon.json").read_text(encoding="utf-8"))
        if _owner_alive(owner):
            return
    except (OSError, ValueError):
        pass
    if os.name != "nt":
        raise RuntimeError("Локальный render runner поддерживает Windows Task Scheduler")
    try:
        result = subprocess.run(["schtasks.exe", "/Run", "/TN", TASK_NAME], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Не удалось запустить пользовательский render runner: {exc}") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or "Task Scheduler отклонил запуск").strip()[-2000:]
        raise RuntimeError(f"Render runner не установлен или не запускается ({TASK_NAME}): {detail}")


def get_status(job_id: str) -> dict[str, Any]:
    path = _state_path(job_id)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FileNotFoundError(f"Runner job {_id(job_id)} не найден") from exc
    if state.get("status") == "running" and state.get("worker_pid") and not _worker_alive(state):
        try:
            project, _, timeline = _project_path(state["project"])
            state = _recover_completed_state(state, project, timeline)
        except (OSError, ValueError, RuntimeError):
            pass
    if state.get("status") == "running":
        try:
            project, _, _ = _project_path(state["project"])
            render_state = json.loads((project / ".fabric" / "render-state.json").read_text(encoding="utf-8"))
            state["progress"] = {key: render_state.get(key) for key in ("phase", "current_scene", "completed_scenes", "updated_at")}
        except (OSError, ValueError, KeyError):
            state["progress"] = {"phase": state.get("phase"), "current_scene": None, "completed_scenes": []}
    return state


def cancel(job_id: str) -> dict[str, Any]:
    state = get_status(job_id)
    if state["status"] == "queued":
        request = QUEUE / f"{_id(job_id)}.json"
        if request.is_file():
            request.unlink(missing_ok=True)
            state.update({"status": "cancelled", "phase": "cancelled", "updated_at": time.time()})
            _atomic_json(_state_path(job_id), state)
            return state
        if not (RUNNER_ROOT / "active" / f"{_id(job_id)}.json").is_file():
            raise RuntimeError("Задание передаётся runner; повторите cancel через мгновение")
    if state["status"] != "running":
        raise ValueError(f"Задание со статусом {state['status']} отменить нельзя")
    marker = RUNNER_ROOT / "cancel" / f"{_id(job_id)}.requested"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(time.time()), encoding="ascii")
    state["cancel_requested"] = True
    _atomic_json(_state_path(job_id), state)
    _start_installed_task()
    return state


def resume(job_id: str) -> dict[str, Any]:
    prior = get_status(job_id)
    if prior["status"] not in {"failed", "interrupted", "cancelled"}:
        raise ValueError(f"Resume доступен для failed/interrupted/cancelled, сейчас {prior['status']}")
    return submit(prior["project"], prior["performance"], bool(prior.get("quick_preview")), resumed_from=_id(job_id))


def result_path(job_id: str) -> Path:
    state = get_status(job_id)
    if state["status"] != "completed" or not state.get("output"):
        raise RuntimeError(f"Итоговый MP4 пока недоступен (статус {state['status']})")
    path = Path(state["output"]).resolve()
    if not path.is_file() or path.suffix.lower() != ".mp4":
        raise FileNotFoundError("В состоянии runner указан недоступный MP4")
    return path


def log_text(job_id: str, tail: int = 100) -> str:
    if not isinstance(tail, int) or tail < 1 or tail > 10000:
        raise ValueError("tail должен быть целым числом от 1 до 10000")
    state = get_status(job_id)
    path = Path(state.get("log", LOGS / f"{_id(job_id)}.log"))
    try:
        return "".join(path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-tail:])
    except OSError as exc:
        raise FileNotFoundError(f"Лог пока не создан: {path}") from exc


def _owner_alive(record: dict[str, Any]) -> bool:
    try:
        import psutil
        process = psutil.Process(int(record["pid"]))
        return abs(process.create_time() - float(record["created_at"])) < 1.0 and process.is_running()
    except (ImportError, KeyError, TypeError, ValueError, OSError):
        return False


def _worker_alive(state: dict[str, Any]) -> bool:
    pid, created_at = state.get("worker_pid"), state.get("worker_started_at")
    if not isinstance(pid, int) or pid <= 0 or created_at is None:
        return False
    try:
        import psutil
    except ImportError:
        return False
    try:
        process = psutil.Process(pid)
        return abs(process.create_time() - float(created_at)) <= 1.0 and process.is_running()
    except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied, ValueError, TypeError):
        return False


def _recover_completed_state(state: dict[str, Any], project: Path, timeline: dict[str, Any]) -> dict[str, Any]:
    job_state_path = project / ".fabric" / "job-state.json"
    try:
        attempts = json.loads(job_state_path.read_text(encoding="utf-8")).get("attempts", [])
        digest = hashlib.sha256((project / "fabric.timeline.json").read_bytes()).hexdigest()
        last = next((a for a in reversed(attempts) if a.get("runner_job_id") == state["id"]
                     and a.get("id") == state.get("render_attempt_id")
                     and a.get("started_at", 0) >= state.get("started_at", float("inf"))
                     and a.get("timeline_sha256") == digest == state.get("timeline_sha256")), {})
    except (OSError, ValueError, AttributeError, TypeError):
        last = {}
    if state.get("cancel_requested") or (RUNNER_ROOT / "cancel" / f"{state['id']}.requested").exists():
        state.update({"status": "cancelled", "phase": "cancelled"})
    elif last.get("status") == "completed":
        output = Path(last.get("output", "")).resolve() if last.get("output") else (
            project / (".fabric/preview/quick-preview.mp4" if state.get("quick_preview") else
                       timeline.get("output", "output/final.mp4"))).resolve()
        expected = (project / (".fabric/preview/quick-preview.mp4" if state.get("quick_preview") else timeline.get("output", "output/final.mp4"))).resolve()
        if (output != expected or not output.is_file() or output.stat().st_mtime < last["started_at"]
                or last.get("output_sha256") != hashlib.sha256(output.read_bytes()).hexdigest()):
            raise RuntimeError("MP4 не принадлежит текущей попытке runner")
        _verify_output(output)
        state.update({"status": "completed", "phase": "completed", "output": str(output)})
    elif last.get("status") == "failed":
        state.update({"status": "failed", "phase": "failed", "error": last.get("error", "Render завершился ошибкой")})
    else:
        state.update({"status": "interrupted", "phase": "interrupted"})
    state.update({"finished_at": time.time(), "updated_at": time.time(), "worker_pid": None})
    (RUNNER_ROOT / "active" / f"{state['id']}.json").unlink(missing_ok=True)
    (RUNNER_ROOT / "cancel" / f"{state['id']}.requested").unlink(missing_ok=True)
    _atomic_json(_state_path(state["id"]), state)
    return state


def _acquire_singleton() -> tuple[Path, dict[str, Any]]:
    path = RUNNER_ROOT / "daemon.json"
    owner = {"pid": os.getpid(), "created_at": time.time()}
    try:
        import psutil
        owner["created_at"] = psutil.Process().create_time()
    except (ImportError, OSError):
        pass
    for _ in range(2):
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise RuntimeError(f"Повреждён runner daemon lock: {path}")
            if _owner_alive(previous):
                raise RuntimeError("Render runner уже запущен")
            path.unlink(missing_ok=True)
        else:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(owner, stream)
                stream.flush()
                os.fsync(stream.fileno())
            return path, owner
    raise RuntimeError("Не удалось захватить runner lock")


def _stop_owned_worker(process: subprocess.Popen[Any]) -> None:
    try:
        import psutil
        owner = psutil.Process(process.pid)
        children = owner.children(recursive=True)
        for child in [*children, owner]:
            try:
                child.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        _, alive = psutil.wait_procs([*children, owner], timeout=4)
        for child in alive:
            try:
                child.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    except ImportError:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _valid_request(path: Path) -> tuple[dict[str, Any], Path, dict[str, Any]]:
    request = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(request, dict) or request.get("schema_version") != 1:
        raise ValueError("Неподдерживаемая схема runner job")
    if set(request) - {"schema_version", "id", "project", "performance", "quick_preview", "created_at", "resumed_from"}:
        raise ValueError("В runner job присутствуют неподдерживаемые параметры")
    if _id(request.get("id")) != path.stem or request.get("performance") not in PERFORMANCE:
        raise ValueError("Runner job ID или performance некорректен")
    project, relative, timeline = _project_path(str(request.get("project", "")))
    if relative != request["project"] or not isinstance(request.get("quick_preview"), bool):
        raise ValueError("Runner project или quick_preview некорректен")
    return request, project, timeline


def _verify_output(path: Path) -> None:
    if not path.is_file() or path.suffix.lower() != ".mp4" or path.stat().st_size < 1024:
        raise RuntimeError("Render завершился без пригодного итогового MP4")
    from .engines.hybrid import _probe
    media = _probe(path)
    if not any(stream.get("codec_type") == "video" for stream in media.get("streams", [])):
        raise RuntimeError("FFprobe не подтвердил видеодорожку итогового MP4")


def _run_job(request_path: Path) -> None:
    request, project, timeline = _valid_request(request_path)
    job_id = request["id"]
    state_path = _state_path(job_id)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    log_path = LOGS / f"{job_id}.log"
    LOGS.mkdir(parents=True, exist_ok=True)
    preview = bool(request["quick_preview"])
    output = (project / ".fabric" / "preview" / "quick-preview.mp4" if preview else
              (project / timeline.get("output", "output/final.mp4")).resolve())
    args = [sys.executable, str(ROOT / "fabric.py"), "render", "--project", request["project"],
            "--performance", request["performance"]]
    if preview:
        args.append("--quick-preview")
    state.update({"status": "running", "phase": "starting", "started_at": time.time(), "worker_pid": None,
                  "output": None, "log": str(log_path), "render_attempt_id": uuid.uuid4().hex,
                  "timeline_sha256": hashlib.sha256((project / "fabric.timeline.json").read_bytes()).hexdigest()})
    _atomic_json(state_path, state)
    cancelled = False
    try:
        with log_path.open("a", encoding="utf-8", buffering=1) as log:
            log.write("$ " + subprocess.list2cmdline(args) + "\n")
            environment = {**os.environ, "REALS_FABRIC_RUNNER_JOB_ID": job_id, "REALS_FABRIC_ATTEMPT_ID": state["render_attempt_id"]}
            options = {"env": environment, "cwd": ROOT, "stdout": log, "stderr": subprocess.STDOUT}
            if os.name == "nt":
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                options["start_new_session"] = True
            process = subprocess.Popen(args, **options)
            try:
                import psutil
                state["worker_started_at"] = psutil.Process(process.pid).create_time()
            except (ImportError, OSError):
                state["worker_started_at"] = None
            state["worker_pid"] = process.pid
            _atomic_json(state_path, state)
            cancel_file = RUNNER_ROOT / "cancel" / f"{job_id}.requested"
            while process.poll() is None:
                if cancel_file.is_file():
                    cancelled = True
                    _stop_owned_worker(process)
                    break
                try:
                    render_state = json.loads((project / ".fabric" / "render-state.json").read_text(encoding="utf-8"))
                    state["phase"] = render_state.get("phase", state["phase"])
                    state["progress"] = {key: render_state.get(key) for key in
                                          ("current_scene", "completed_scenes", "updated_at")}
                except (OSError, ValueError):
                    pass
                state["updated_at"] = time.time()
                _atomic_json(state_path, state)
                time.sleep(.5)
            return_code = process.wait()
        state["finished_at"] = time.time()
        state["returncode"] = return_code
        if cancelled:
            state.update({"status": "cancelled", "phase": "cancelled"})
        elif return_code:
            state.update({"status": "failed", "phase": "failed", "error": f"fabric render завершился с кодом {return_code}"})
        else:
            state = _recover_completed_state(state, project, timeline)
            if state["status"] != "completed":
                raise RuntimeError("Нет подтверждения результата текущего runner job")
    except Exception as exc:
        state.update({"status": "failed", "phase": "failed", "error": str(exc)[-4000:], "finished_at": time.time()})
    finally:
        (RUNNER_ROOT / "cancel" / f"{job_id}.requested").unlink(missing_ok=True)
        request_path.unlink(missing_ok=True)
        state["updated_at"] = time.time()
        _atomic_json(state_path, state)


def _stop_verified_worker(state: dict[str, Any]) -> None:
    import psutil
    pid = int(state["worker_pid"])
    worker = psutil.Process(pid)
    if abs(worker.create_time() - float(state["worker_started_at"])) > 1.0:
        raise RuntimeError("Worker PID был переиспользован; процессы не остановлены")
    command = [part.lower().replace("/", "\\") for part in worker.cmdline()]
    if not any(Path(part).name.lower() == "fabric.py" for part in command) or "render" not in command:
        raise RuntimeError("Worker не подтверждён как fabric.py render")
    children = worker.children(recursive=True)
    for process in [*children, worker]:
        try:
            process.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    _, alive = psutil.wait_procs([*children, worker], timeout=4)
    for process in alive:
        try:
            process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


def _recover_active_jobs() -> None:
    active_dir = RUNNER_ROOT / "active"
    for request_path in sorted(active_dir.glob("*.json")):
        try:
            request, project, timeline = _valid_request(request_path)
            state = json.loads(_state_path(request["id"]).read_text(encoding="utf-8"))
            if _worker_alive(state):
                while _worker_alive(state):
                    cancel_file = RUNNER_ROOT / "cancel" / f"{request['id']}.requested"
                    if cancel_file.is_file():
                        try:
                            from .engines.hybrid import cancel_project_render
                            cancel_project_render(project)
                        except Exception:
                            try:
                                _stop_verified_worker(state)
                            except Exception:
                                pass
                    try:
                        progress = json.loads((project / ".fabric" / "render-state.json").read_text(encoding="utf-8"))
                        state["phase"] = progress.get("phase", state.get("phase"))
                        state["progress"] = {key: progress.get(key) for key in
                                              ("current_scene", "completed_scenes", "updated_at")}
                    except (OSError, ValueError):
                        pass
                    state["updated_at"] = time.time()
                    _atomic_json(_state_path(request["id"]), state)
                    time.sleep(0.5)
            _recover_completed_state(state, project, timeline)
        except Exception as exc:
            try:
                state = json.loads(_state_path(request_path.stem).read_text(encoding="utf-8"))
                state.update({"status": "interrupted", "phase": "interrupted", "error": str(exc)[-4000:],
                              "finished_at": time.time(), "updated_at": time.time()})
                _atomic_json(_state_path(request_path.stem), state)
            except (OSError, ValueError):
                pass
            request_path.unlink(missing_ok=True)


def serve(*, poll_seconds: float = 0.5, once: bool = False) -> None:
    if not 0.1 <= poll_seconds <= 10:
        raise ValueError("poll_seconds должен быть от 0.1 до 10")
    RUNNER_ROOT.mkdir(parents=True, exist_ok=True)
    QUEUE.mkdir(parents=True, exist_ok=True)
    lock, owner = _acquire_singleton()
    try:
        while True:
            _recover_active_jobs()
            pending = sorted(QUEUE.glob("*.json"), key=lambda item: (item.stat().st_mtime, item.name))
            if pending:
                request_path = pending[0]
                claimed: Path | None = None
                try:
                    request, _, _ = _valid_request(request_path)
                    claimed = RUNNER_ROOT / "active" / f"{request['id']}.json"
                    claimed.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(request_path, claimed)
                    _run_job(claimed)
                except Exception as exc:
                    state_path = _state_path(request_path.stem)
                    if state_path.is_file():
                        try:
                            state = json.loads(state_path.read_text(encoding="utf-8"))
                            state.update({"status": "failed", "phase": "failed", "error": str(exc)[-4000:],
                                          "updated_at": time.time(), "finished_at": time.time()})
                            _atomic_json(state_path, state)
                        except (OSError, ValueError):
                            pass
                    request_path.unlink(missing_ok=True)
                    if claimed:
                        claimed.unlink(missing_ok=True)
            elif once:
                return
            if once:
                return
            time.sleep(poll_seconds)
    finally:
        try:
            current = json.loads(lock.read_text(encoding="utf-8"))
            if current == owner:
                lock.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
