from __future__ import annotations

import hashlib
import json
import os
import signal
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .base import EngineStatus, EngineUnavailable, emit_output_line

HYPERFRAMES_VERSION = "0.10.43"
MIN_NODE = (22, 19, 0)


class _OwnedChildTracker:
    """Track only descendants of a process launched by this adapter."""

    def __init__(self, owner_pid: int):
        self.owner_pid = owner_pid
        self.stop_event = threading.Event()
        self.children: dict[int, float] = {}
        self.thread = threading.Thread(target=self._watch, name=f"hf-child-watch-{owner_pid}", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _watch(self) -> None:
        try:
            import psutil
        except ImportError:
            return
        try:
            owner = psutil.Process(self.owner_pid)
        except psutil.NoSuchProcess:
            return
        while not self.stop_event.is_set():
            try:
                for child in owner.children(recursive=True):
                    try:
                        self.children[child.pid] = child.create_time()
                    except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied):
                        continue
            except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied):
                break
            self.stop_event.wait(0.05)

    def close(self) -> None:
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
        try:
            import psutil
            owned = []
            for pid, created in self.children.items():
                try:
                    child = psutil.Process(pid)
                    if abs(child.create_time() - created) <= 1.0 and child.is_running():
                        owned.append(child)
                except (psutil.NoSuchProcess, psutil.ZombieProcess):
                    continue
            for child in owned:
                try:
                    child.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            _, alive = psutil.wait_procs(owned, timeout=2)
            for child in alive:
                try:
                    child.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except ImportError:
            return


class HyperFramesEngine:
    """Adapter for HeyGen's official, local HyperFrames CLI."""

    name = "hyperframes"

    def __init__(self, config: dict[str, Any]):
        self.root = Path(__file__).resolve().parents[2]
        self.config = config
        self.install_dir = self.root / "runtime" / "hyperframes"
        self.node = shutil.which("node")
        self._active: subprocess.Popen[str] | None = None
        self._last_errors: list[str] = []

    def cli_entry(self) -> Path | None:
        candidates = (
            self.install_dir / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs",
            self.install_dir / "node_modules" / "@hyperframes" / "cli" / "bin" / "hyperframes.mjs",
        )
        return next((path for path in candidates if path.is_file()), None)

    def _node_version(self) -> tuple[int, int, int] | None:
        if not self.node:
            return None
        try:
            result = subprocess.run([self.node, "--version"], check=True, capture_output=True, text=True, timeout=5)
            digits = result.stdout.strip().removeprefix("v").split(".")[:3]
            return tuple(int(part.split("-")[0]) for part in digits)  # type: ignore[return-value]
        except (OSError, subprocess.SubprocessError, ValueError):
            return None

    @staticmethod
    def _system_browser() -> Path | None:
        """Find an already installed browser for HyperFrames' screenshot capture fallback."""
        names = (("chrome.exe", "msedge.exe", "chrome", "msedge") if os.name == "nt" else
                 ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"))
        for name in names:
            found = shutil.which(name)
            if found:
                return Path(found).resolve()
        candidates: list[Path] = []
        if os.name == "nt":
            bases: list[str] = []
            for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
                base = os.environ.get(variable)
                if base:
                    bases.append(base)
            candidates.extend(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe" for base in bases)
            candidates.extend(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe" for base in bases)
        elif __import__("sys").platform == "darwin":
            candidates.extend((Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                               Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        return None

    def _managed_browser_installed(self) -> bool:
        executable = "chrome-headless-shell.exe" if os.name == "nt" else "chrome-headless-shell"
        roots = (
            self.install_dir / "cache" / "chrome" / "chrome-headless-shell",
            self.install_dir / "cache" / "puppeteer" / "chrome-headless-shell",
            Path.home() / ".cache" / "puppeteer" / "chrome-headless-shell",
        )
        return any(base.is_dir() and any(path.is_file() for path in base.rglob(executable)) for base in roots)

    def _configured_browser(self) -> Path | None:
        runtime = self.config.get("runtime", {})
        configured = runtime.get("chrome_path") if isinstance(runtime, dict) else None
        configured = configured or os.environ.get("HYPERFRAMES_BROWSER_PATH")
        if configured:
            browser = Path(configured).expanduser()
            if not browser.is_file():
                raise EngineUnavailable(f"HYPERFRAMES_BROWSER_PATH указывает на отсутствующий файл: {browser}")
            return browser.resolve()
        return self._system_browser()

    def _browser_fingerprint(self, browser: Path) -> str:
        try:
            if os.name == "nt":
                raise OSError("Windows browser identity uses executable metadata")
            version = subprocess.run([str(browser), "--version"], capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            version = "unavailable"
        inputs: dict[str, Any] = {
            "browser": str(browser), "browser_size": browser.stat().st_size,
            "browser_mtime_ns": browser.stat().st_mtime_ns, "browser_version": version,
            "hyperframes_entry": (str(self.cli_entry()), self.cli_entry().stat().st_size,
                                  self.cli_entry().stat().st_mtime_ns) if self.cli_entry() else None,
            "node": self._node_version(), "hyperframes": HYPERFRAMES_VERSION,
            "gpu_environment": {name: os.environ.get(name) for name in (
                "PRODUCER_BROWSER_GPU_MODE", "PRODUCER_DISABLE_GPU", "PRODUCER_FORCE_SCREENSHOT",
                "GPU_DEVICE_ORDINAL", "CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES")},
        }
        for name in ("package.json", "package-lock.json"):
            manifest = self.install_dir / name
            if manifest.is_file():
                inputs[name] = hashlib.sha256(manifest.read_bytes()).hexdigest()
        for name in ("gpu-choice.json",):
            path = self.install_dir / "config" / name
            if path.is_file():
                inputs[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        serialized = json.dumps(inputs, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(serialized).hexdigest()

    def _health_path(self) -> Path:
        return self.install_dir / "config" / "browser-health.json"

    def _load_health(self) -> dict[str, Any]:
        try:
            value = json.loads(self._health_path().read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_health(self, value: dict[str, Any]) -> None:
        path = self._health_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _run_browser_probe(command: list[str], timeout: int) -> dict[str, Any]:
        process: subprocess.Popen[str] | None = None
        tracker: _OwnedChildTracker | None = None
        profile_option = next((arg for arg in command if arg.startswith("--user-data-dir=")), None)
        process_options: dict[str, Any] = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                                           else {"start_new_session": True})
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       encoding="utf-8", errors="replace", **process_options)
            tracker = _OwnedChildTracker(process.pid)
            tracker.start()
            stdout, stderr = process.communicate(timeout=timeout)
            return {"returncode": process.returncode, "stdout": stdout[-4000:], "stderr": stderr[-4000:],
                    "user_data_dir_argument": bool(profile_option)}
        except subprocess.TimeoutExpired as exc:
            if process:
                HyperFramesEngine._stop_owned_process_tree(process)
            if tracker:
                tracker.close()
            return {"returncode": None, "error": f"таймаут браузера ({timeout} с)",
                    "stderr": str(exc.stderr or "")[-4000:], "user_data_dir_argument": bool(profile_option)}
        except OSError as exc:
            return {"returncode": None, "error": str(exc), "user_data_dir_argument": bool(profile_option)}
        finally:
            if tracker:
                tracker.close()

    @staticmethod
    def _diagnostic_html() -> str:
        return """<!doctype html><html><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><style>
html,body,#root{margin:0;width:320px;height:320px;overflow:hidden;background:transparent}#root{position:relative}
canvas{position:absolute;left:8px;top:8px;width:48px;height:48px}.motion-bar{position:absolute;left:2px;top:27px;width:10px;height:10px;background:#fff}
</style><script src=\"assets/vendor/gsap.min.js\"></script></head><body><div id=\"root\" data-composition-id=\"rf-diagnostic\" data-width=\"320\" data-height=\"320\" data-duration=\"1\" data-fps=\"24\">
<canvas id=\"gpu-probe\" width=\"320\" height=\"320\"></canvas><div class=\"motion-bar clip\" data-start=\"0\" data-duration=\"1\" data-track-index=\"0\"></div></div>
<script>window.__timelines=window.__timelines||{};const c=document.getElementById('gpu-probe');let gl=null,renderer='unavailable';try{gl=c.getContext('webgl2',{alpha:true,preserveDrawingBuffer:true})||c.getContext('webgl',{alpha:true,preserveDrawingBuffer:true});if(gl){gl.viewport(0,0,c.width,c.height);gl.clearColor(1,.08,.02,.5);gl.clear(gl.COLOR_BUFFER_BIT);const x=gl.getExtension('WEBGL_debug_renderer_info');renderer=x?gl.getParameter(x.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.RENDERER)}}catch(e){renderer=String(e)}document.documentElement.dataset.webgl=String(!!gl);document.documentElement.dataset.gpuRenderer=renderer;const t=gsap.timeline({paused:true});t.fromTo('.motion-bar',{x:0},{x:44,duration:.8,ease:'none'},0);window.__timelines['rf-diagnostic']=t;</script>
</body></html>"""

    def _diagnostic_webgl(self, browser: Path, profile_root: Path, timeout: int) -> dict[str, Any]:
        page = profile_root / "webgl-probe.html"
        page.write_text("""<!doctype html><html><body><canvas id=c width=16 height=16></canvas><script>
let g=null,r='unavailable';try{let c=document.getElementById('c');g=c.getContext('webgl2',{alpha:true})||c.getContext('webgl',{alpha:true});if(g){g.clearColor(1,0,0,1);g.clear(g.COLOR_BUFFER_BIT);let e=g.getExtension('WEBGL_debug_renderer_info');r=e?g.getParameter(e.UNMASKED_RENDERER_WEBGL):g.getParameter(g.RENDERER)}}catch(e){r=String(e)}document.documentElement.dataset.webgl=String(!!g);document.documentElement.dataset.renderer=r;
</script></body></html>""", encoding="utf-8")
        command = [str(browser), "--headless=new", "--no-first-run", "--no-default-browser-check",
                   "--disable-extensions", "--disable-background-networking", "--enable-webgl",
                   "--enable-gpu", "--ignore-gpu-blocklist", f"--user-data-dir={profile_root / 'webgl-profile'}",
                   "--virtual-time-budget=500", "--dump-dom", page.resolve().as_uri()]
        result = self._run_browser_probe(command, timeout)
        stdout = str(result.get("stdout", ""))
        webgl = 'data-webgl="true"' in stdout.lower()
        renderer_match = __import__("re").search(r'data-renderer="([^"]+)"', stdout, __import__("re").IGNORECASE)
        renderer = renderer_match.group(1) if renderer_match else "unavailable"
        software = any(token in renderer.lower() for token in ("swiftshader", "llvmpipe", "software rasterizer", "software adapter"))
        success = result.get("returncode") == 0 and "<html" in stdout.lower()
        return {"available": success, "webgl_available": webgl, "renderer": renderer,
                "hardware_acceleration": bool(webgl and not software),
                "error": result.get("error") or result.get("stderr") if not success or not webgl else None,
                "returncode": result.get("returncode")}

    def _diagnostic_capture(self, project: Path, *, gpu_mode: str, timeout: int) -> dict[str, Any]:
        project.mkdir(parents=True, exist_ok=True)
        (project / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
        gsap = self.install_dir / "node_modules" / "gsap" / "dist" / "gsap.min.js"
        if not gsap.is_file():
            return {"success": False, "error": "Не найден локальный GSAP для технической композиции"}
        shutil.copy2(gsap, project / "assets" / "vendor" / "gsap.min.js")
        (project / "index.html").write_text(self._diagnostic_html(), encoding="utf-8")
        output = project / "diagnostic.webm"
        args = ["render", "-c", "index.html", "--fps", "24", "--output", str(output),
                "--quality", "draft", "--workers=1", "--format", "webm"]
        args.append("--browser-gpu" if gpu_mode == "hardware" else "--no-browser-gpu")
        try:
            output.unlink(missing_ok=True)
            self._run(self.command(*args), project, timeout=timeout, stream=True)
            if not output.is_file() or output.stat().st_size < 512:
                return {"success": False, "error": "HyperFrames не создал диагностический WebM"}
            from .hybrid import _decoded_alpha, _probe, _ratio, _tool
            media = _probe(output)
            video = next((stream for stream in media.get("streams", []) if stream.get("codec_type") == "video"), None)
            transparent = _decoded_alpha(output)
            if not video:
                return {"success": False, "error": "В диагностическом WebM отсутствует видеодорожка", "alpha": transparent}
            digests: list[str] = []
            for position in (0.1, 0.8):
                frame = subprocess.run([_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", str(position),
                                        "-i", str(output), "-frames:v", "1", "-vf", "scale=32:32:flags=area,format=rgb24",
                                        "-f", "rawvideo", "pipe:1"], capture_output=True, timeout=20)
                digests.append(hashlib.sha256(frame.stdout).hexdigest() if frame.returncode == 0 else "")
            animated = bool(digests[0] and digests[1] and digests[0] != digests[1])
            result = {"success": transparent and animated and video.get("width") == 320 and video.get("height") == 320
                      and abs(_ratio(video.get("avg_frame_rate")) - 24) < .1,
                      "alpha": transparent, "animated": animated,
                      "width": video.get("width"), "height": video.get("height"),
                      "fps": _ratio(video.get("avg_frame_rate")), "gpu_mode": gpu_mode}
            if not result["success"]:
                result["error"] = "Технический capture не подтвердил одновременно движение, 320x320@24 и alpha"
            return result
        except Exception as exc:
            return {"success": False, "error": str(exc)[-4000:], "gpu_mode": gpu_mode}

    def probe_browser(self, timeout: int = 20, *, force: bool = True) -> dict[str, Any]:
        """Run cached, staged browser checks and a real HyperFrames WebM capture."""
        try:
            browser = self._configured_browser()
        except EngineUnavailable as exc:
            return {"available": False, "error": str(exc)}
        if browser is None:
            return {"available": False, "error": "Не найден системный Chrome/Edge; используйте fabric.py browser ensure"}
        fingerprint = self._browser_fingerprint(browser)
        prior = self._load_health()
        if not force and prior.get("fingerprint") == fingerprint and prior.get("passed"):
            return {**prior, "cached": True}
        profile = Path(tempfile.mkdtemp(prefix="reals-fabric-browser-probe-"))
        render_project = profile / "hf-diagnostic"
        try:
            webgl = self._diagnostic_webgl(browser, profile, timeout)
            if not webgl["available"]:
                capture = {"success": False, "error": "Chrome не открыл локальную WebGL-страницу"}
                launch = {"success": False, "error": webgl.get("error"), "returncode": webgl.get("returncode")}
            else:
                launch = {"success": True, "browser": str(browser)}
                capture = self._diagnostic_capture(render_project, gpu_mode="hardware", timeout=90)
                if not capture.get("success"):
                    capture = {"hardware_attempt": capture,
                               "software_attempt": self._diagnostic_capture(render_project, gpu_mode="software", timeout=90)}
                    capture["success"] = bool(capture["software_attempt"].get("success"))
                    capture["gpu_mode"] = "software" if capture["success"] else None
            mode = capture.get("gpu_mode") or capture.get("software_attempt", {}).get("gpu_mode") or "hardware"
            passed = bool(launch.get("success") and webgl.get("webgl_available") and capture.get("success"))
            result = {"browser": str(browser), "fingerprint": fingerprint, "checked_at": time.time(),
                      "launch": launch, "webgl": webgl,
                      "hardware_acceleration": webgl.get("hardware_acceleration", False),
                      "capture": capture, "alpha": bool(capture.get("alpha") or capture.get("software_attempt", {}).get("alpha")),
                      "passed": passed, "available": passed, "last_good":
                      {"browser": str(browser), "gpu_mode": mode, "workers": 1} if passed else prior.get("last_good"),
                      "failure": None if passed else (capture.get("error") or webgl.get("error") or "WebGL или HyperFrames capture не прошёл")}
            self._save_health(result)
            return result
        except Exception as exc:
            result = {"browser": str(browser), "fingerprint": fingerprint, "checked_at": time.time(),
                      "launch": {"success": False}, "webgl": {"available": False},
                      "hardware_acceleration": False, "capture": {"success": False, "error": str(exc)[-4000:]},
                      "alpha": False, "passed": False, "available": False,
                      "last_good": prior.get("last_good"), "failure": str(exc)[-4000:]}
            self._save_health(result)
            return result
        finally:
            shutil.rmtree(profile, ignore_errors=True)

    def ensure_browser_ready(self) -> dict[str, Any]:
        return self.probe_browser(force=False)

    @staticmethod
    def _stop_owned_process_tree(process: subprocess.Popen[str]) -> None:
        """Stop only this HyperFrames child and the descendants it started."""
        if process.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, text=True, timeout=15)
            else:
                os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def status(self) -> EngineStatus:
        entry = self.cli_entry()
        version = self._node_version()
        if not entry:
            return EngineStatus(self.name, False, detail="CLI не установлен; запустите setup.ps1")
        try:
            package_version = json.loads((entry.parents[1] / "package.json").read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError):
            package_version = None
        if package_version != HYPERFRAMES_VERSION:
            found = str(package_version) if package_version else "неизвестна"
            return EngineStatus(self.name, False, found, f"ожидалась закреплённая версия {HYPERFRAMES_VERSION}")
        if not version or version < MIN_NODE:
            found = ".".join(map(str, version)) if version else "не найден"
            return EngineStatus(self.name, False, detail=f"для HyperFrames нужен Node.js 22.19+ (сейчас {found})")
        try:
            browser = self._configured_browser()
        except EngineUnavailable as exc:
            return EngineStatus(self.name, False, HYPERFRAMES_VERSION, str(exc))
        if browser:
            browser_detail = f"Chrome/Edge {browser}"
        elif self._managed_browser_installed():
            browser_detail = "управляемый Chromium установлен"
        else:
            return EngineStatus(self.name, False, HYPERFRAMES_VERSION,
                                "не найден Chrome/Edge и управляемый Chromium; запустите fabric.py browser ensure")
        return EngineStatus(self.name, True, HYPERFRAMES_VERSION,
                            f"Node.js {'.'.join(map(str, version))}; {browser_detail}")

    def command(self, *args: str) -> list[str]:
        entry = self.cli_entry()
        status = self.status()
        if not status.available or not self.node or not entry:
            raise EngineUnavailable(status.detail or "HyperFrames недоступен")
        return [self.node, str(entry), *map(str, args)]

    def _run(self, args: list[str], cwd: Path, *, timeout: int | None = None,
             allow_failure: bool = False, stream: bool = False) -> subprocess.CompletedProcess[str]:
        process: subprocess.Popen[str] | None = None
        child_tracker: _OwnedChildTracker | None = None
        reader: threading.Thread | None = None
        private_temp: Path | None = None
        output_lines: list[str] = []
        try:
            environment = os.environ.copy()
            environment["HYPERFRAMES_NO_TELEMETRY"] = "1"
            if os.name == "nt":
                environment.setdefault("PRODUCER_EXPERIMENTAL_FAST_CAPTURE", "false")
                environment.setdefault("PRODUCER_ENABLE_STREAMING_ENCODE", "false")
            if "--no-browser-gpu" in args:
                environment["PRODUCER_BROWSER_GPU_MODE"] = "software"
                environment["PRODUCER_DISABLE_GPU"] = "true"
            else:
                environment["PRODUCER_BROWSER_GPU_MODE"] = "hardware"
                environment.pop("PRODUCER_DISABLE_GPU", None)
            cache_dir = self.install_dir / "cache"
            config_dir = self.install_dir / "config"
            cache_dir.mkdir(parents=True, exist_ok=True)
            config_dir.mkdir(parents=True, exist_ok=True)
            environment["HYPERFRAMES_CACHE_DIR"] = str(cache_dir)
            environment["HYPERFRAMES_CONFIG_DIR"] = str(config_dir)
            environment["PUPPETEER_CACHE_DIR"] = str(cache_dir / "puppeteer")
            # Give this render a private Chromium profile/temp root. HyperFrames creates
            # worker profiles below TMP; keeping that root unique prevents collisions.
            private_temp = Path(tempfile.mkdtemp(prefix="reals-fabric-hyperframes-"))
            environment["TEMP"] = str(private_temp)
            environment["TMP"] = str(private_temp)
            environment["TMPDIR"] = str(private_temp)
            if args[2:4] != ["browser", "ensure"]:
                browser = self._configured_browser()
                if browser:
                    environment["HYPERFRAMES_BROWSER_PATH"] = str(browser)
            ffmpeg_bin = self.root / "runtime" / "tools" / "ffmpeg" / "bin"
            ffmpeg = ffmpeg_bin / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            ffprobe = ffmpeg_bin / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
            if ffmpeg.is_file() and ffprobe.is_file():
                environment["PATH"] = str(ffmpeg_bin) + os.pathsep + environment.get("PATH", "")
                environment["HYPERFRAMES_FFMPEG_PATH"] = str(ffmpeg)
                environment["HYPERFRAMES_FFPROBE_PATH"] = str(ffprobe)
                environment["FFMPEG_BINARY"] = str(ffmpeg)
                environment["FFPROBE_BINARY"] = str(ffprobe)
            process_options: dict[str, Any] = {}
            if os.name == "nt":
                process_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                process_options["start_new_session"] = True
            process = subprocess.Popen(args, cwd=cwd, env=environment, text=True, encoding="utf-8", errors="replace",
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT if stream else subprocess.PIPE,
                                       **process_options)
            self._active = process
            child_tracker = _OwnedChildTracker(process.pid)
            child_tracker.start()
            if stream:
                assert process.stdout is not None
                def drain_stdout() -> None:
                    for line in process.stdout:
                        output_lines.append(line)
                        emit_output_line(line)
                reader = threading.Thread(target=drain_stdout, name=f"hf-stdout-{process.pid}", daemon=True)
                reader.start()
                # wait(timeout) runs independently from the pipe reader, so a quiet
                # or still-open stdout cannot suppress the render watchdog.
                process.wait(timeout=timeout)
                child_tracker.close()
                reader.join(timeout=5)
                stdout, stderr = "".join(output_lines), ""
            else:
                stdout, stderr = process.communicate(timeout=timeout)
                child_tracker.close()
            result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        except KeyboardInterrupt:
            if process:
                self._stop_owned_process_tree(process)
            raise
        except subprocess.TimeoutExpired as exc:
            if process:
                self._stop_owned_process_tree(process)
            if child_tracker:
                child_tracker.close()
            if reader:
                reader.join(timeout=3)
            tail = "".join(output_lines)[-4000:]
            self._last_errors = [tail or str(exc)]
            raise RuntimeError(f"HyperFrames превысил таймаут {timeout} с; принадлежащее процессное дерево остановлено.\n{tail}") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            if process:
                self._stop_owned_process_tree(process)
            if child_tracker:
                child_tracker.close()
            raise RuntimeError(f"HyperFrames не выполнил команду: {exc}") from exc
        except BaseException:
            if process:
                self._stop_owned_process_tree(process)
            if child_tracker:
                child_tracker.close()
            raise
        finally:
            self._active = None
            if child_tracker:
                child_tracker.close()
            if private_temp:
                shutil.rmtree(private_temp, ignore_errors=True)
        if result.returncode:
            details = (result.stderr or result.stdout)[-4000:]
            self._last_errors = [details]
            if not allow_failure:
                raise RuntimeError(f"HyperFrames завершился с кодом {result.returncode}:\n{details}")
            return result
        self._last_errors = []
        return result

    def check(self, project: Path | None = None) -> None:
        status = self.status()
        if not status.available:
            raise EngineUnavailable(status.detail)
        if project:
            self._run(self.command("check", "--json"), project)
        else:
            self._run(self.command("doctor", "--json"), self.root)

    def prepare_project(self, project: Path, **options: Any) -> None:
        if project.exists() and any(project.iterdir()):
            raise FileExistsError(f"Каталог проекта уже существует и не пуст: {project}")
        project.parent.mkdir(parents=True, exist_ok=True)
        args = ["init", str(project), "--non-interactive", "--skip-skills"]
        resolution = options.get("resolution")
        if resolution:
            args += ["--resolution", str(resolution)]
        self._run(self.command(*args), self.root, stream=True)

    def validate(self, project: Path) -> None:
        # Keep the required preflight static and deterministic. `check` performs
        # additional browser/GPU probes and remains available through check().
        self._run(self.command("lint", "--json", "--include-unmounted"), project)

    def preview(self, project: Path, **options: Any) -> None:
        args = ["preview", str(project), "--background"]
        if options.get("port"):
            args += ["--port", str(options["port"])]
        self._run(self.command(*args), self.root, stream=True)

    @staticmethod
    def is_transient_browser_error(message: str) -> bool:
        lowered = message.lower()
        deterministic = ("syntaxerror", "referenceerror", "typeerror", "composition not found",
                         "module not found", "asset not found", "file not found", "invalid timeline",
                         "invalid composition", "ffprobe", "ffmpeg", "alpha validation")
        if any(term in lowered for term in deterministic):
            return False
        transient = ("gpu process isn't usable", "gpu process is not usable", "target closed",
                     "browser disconnected", "protocol error", "beginframe", "swiftshaderassertionerror",
                     "chrome crashed", "chrome-headless-shell crashed", "renderer process", "timed out",
                     "timeout", "bad message", "process exited unexpectedly", "exit code 2147483651",
                     "failed to launch browser", "browser launch failed", "transport is closing")
        return any(term in lowered for term in transient)

    @staticmethod
    def _attempt_log(project: Path, entry: dict[str, Any]) -> None:
        log = project / ".fabric" / "hyperframes-attempts.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")

    def _preserve_attempt_output(self, project: Path, scene_id: str, output: Path, attempt: int,
                                 error: str) -> Path | None:
        if not output.is_file() or output.stat().st_size == 0:
            return None
        destination_dir = project / ".fabric" / "failed-scenes"
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / f"{scene_id}-attempt-{attempt}-{time.time_ns()}{output.suffix or '.bin'}"
        output.replace(destination)
        details = {"scene_id": scene_id, "attempt": attempt, "artifact": destination.name,
                   "reason": error, "ffprobe": None}
        try:
            from .hybrid import _probe_details
            _, details["ffprobe"] = _probe_details(destination)
        except Exception as exc:
            details["ffprobe_error"] = str(exc)
        destination.with_name(destination.name + ".diagnostic.json").write_text(
            json.dumps(details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return destination

    def record_render_success(self, scene: dict[str, Any]) -> None:
        attempt = getattr(self, "_last_render_configuration", None)
        if not attempt:
            return
        health = self._load_health()
        health.update({"passed": True, "available": True, "failure": None,
                       "last_good": {"browser": str(self._configured_browser() or "managed"),
                                     "gpu_mode": attempt["gpu_mode"], "workers": attempt["workers"],
                                     "scene_id": scene.get("id"), "validated_at": time.time()}})
        self._save_health(health)

    def record_render_failure(self, scene_id: str, message: str) -> None:
        self._mark_render_failure(scene_id, message)

    def _mark_render_failure(self, scene_id: str, message: str) -> None:
        health = self._load_health()
        health.update({"passed": False, "available": False, "failure": message[-4000:],
                       "failed_scene": scene_id, "failed_at": time.time()})
        self._save_health(health)

    def render_scene(self, project: Path, scene: dict[str, Any], output: Path, **options: Any) -> None:
        composition = scene.get("composition")
        if not composition:
            raise ValueError(f"Сцена {scene.get('id')} не содержит composition")
        source_html = (project / composition).resolve()
        if not source_html.is_relative_to(project.resolve()) or not source_html.is_file():
            raise FileNotFoundError(f"Не найден локальный HyperFrames HTML проекта: {composition}")
        import re
        html = source_html.read_text(encoding="utf-8", errors="replace")
        root = re.search(r"<[^>]+\bid=['\"]root['\"][^>]*>", html, re.IGNORECASE)
        if root is None:
            root = re.search(r"<[^>]+data-composition-id=['\"][^'\"]+['\"][^>]*>", html, re.IGNORECASE)
        if root is None:
            raise ValueError(f"Не удалось определить корневые параметры композиции {composition}; задайте id=root или data-composition-id")
        attributes = dict(re.findall(r"([\w-]+)=['\"]([^'\"]+)['\"]", root.group(0)))
        for field in ("data-width", "data-height"):
            if field not in attributes:
                raise ValueError(f"Композиция {composition} не задаёт {field}; canvas нельзя сверить с таймлайном")
        if (int(attributes["data-width"]) != int(options["width"])
                or int(attributes["data-height"]) != int(options["height"])):
            raise ValueError(f"Canvas HyperFrames {attributes['data-width']}x{attributes['data-height']} не совпадает с таймлайном {options['width']}x{options['height']}")
        if "data-duration" in attributes:
            duration = float(attributes["data-duration"])
            expected_duration = int(options["duration_frames"]) / float(options["fps"])
            if abs(duration - expected_duration) > 0.5 / float(options["fps"]):
                raise ValueError(f"Длительность HyperFrames {duration:.3f} с не совпадает со сценой {expected_duration:.3f} с")
        health = self.ensure_browser_ready()
        if not health.get("passed"):
            raise EngineUnavailable(f"Диагностика HyperFrames не прошла; см. {self._health_path()}: {health.get('failure')}")
        output.parent.mkdir(parents=True, exist_ok=True)
        quality = {"low": "draft", "balanced": "looks", "auto": "looks", "high": "delivery"}.get(options.get("performance"), "looks")
        last_good = health.get("last_good", {}) if isinstance(health.get("last_good"), dict) else {}
        first_workers = max(1, int(last_good.get("workers", 2)))
        mode = last_good.get("gpu_mode", "hardware")
        if mode == "software" and scene.get("software_gpu_compatible") is not True:
            raise EngineUnavailable("Композиция не подтвердила совместимость с рабочим software GPU")
        strategies = [
            {"name": "last_good_hardware", "gpu_mode": mode, "workers": first_workers},
            {"name": "fresh_profile_reduced_workers", "gpu_mode": mode, "workers": max(1, first_workers // 2)},
        ]
        if scene.get("software_gpu_compatible") is True:
            strategies.append({"name": "declared_software_compatible", "gpu_mode": "software", "workers": 1})
        errors: list[str] = []
        self._last_render_configuration = None
        for index, strategy in enumerate(strategies, start=1):
            started_at = time.time()
            temporary_html: Path | None = None
            try:
                render_composition = composition
                if options.get("creative_preset"):
                    policy = {"preset": options["creative_preset"], "guardrails": options.get("guardrails", {}),
                              "scene_id": scene.get("id"), "declared_metrics": scene.get("creative_metrics")}
                    payload = json.dumps(policy, ensure_ascii=False).replace("<", "\\u003c")
                    temporary_html = source_html.with_name(f"fabric-{source_html.stem}-{os.getpid()}-{time.time_ns()}.html")
                    injected = f"<script>window.__REALS_FABRIC_CREATIVE__={payload};</script>"
                    if re.search(r"<head[^>]*>", html, re.IGNORECASE):
                        adapted = re.sub(r"(<head[^>]*>)", lambda match: match.group(1) + injected,
                                         html, count=1, flags=re.IGNORECASE)
                    else:
                        adapted = injected + html
                    temporary_html.write_text(adapted, encoding="utf-8")
                    render_composition = temporary_html.relative_to(project.resolve()).as_posix()
                args = ["render", "-c", str(render_composition), "--fps", str(options["fps"]), "--output", str(output),
                        "--quality", quality, f"--workers={strategy['workers']}"]
                args.append("--browser-gpu" if strategy["gpu_mode"] == "hardware" else "--no-browser-gpu")
                if strategy["name"] != "last_good_hardware":
                    args.append("--low-memory-mode")
                if scene.get("kind", "video") == "overlay":
                    args += ["--format", "webm"]
                output.unlink(missing_ok=True)
                self._run(self.command(*args), project, timeout=int(options.get("timeout", 900)), stream=True)
                if not output.is_file() or output.stat().st_size < 512:
                    raise RuntimeError(f"HyperFrames завершил рендер без пригодного файла: {output}")
                self._last_render_configuration = {"gpu_mode": strategy["gpu_mode"], "workers": strategy["workers"]}
                self._attempt_log(project, {"scene_id": scene["id"], "attempt": index, **strategy,
                                           "started_at": started_at, "finished_at": time.time(), "status": "succeeded"})
                return
            except Exception as exc:
                message = str(exc)[-4000:]
                errors.append(message)
                artifact = self._preserve_attempt_output(project, scene["id"], output, index, message)
                self._attempt_log(project, {"scene_id": scene["id"], "attempt": index, **strategy,
                                           "started_at": started_at, "finished_at": time.time(), "status": "failed",
                                           "retryable": self.is_transient_browser_error(message), "error": message,
                                           "artifact": str(artifact) if artifact else None})
                if not self.is_transient_browser_error(message):
                    raise
            finally:
                if temporary_html:
                    temporary_html.unlink(missing_ok=True)
        combined = "\n--- retry ---\n".join(errors)
        self._mark_render_failure(scene["id"], combined)
        raise RuntimeError(f"HyperFrames не восстановил transient ошибку после {len(errors)} попыток. "
                           f"Журнал: {project / '.fabric' / 'hyperframes-attempts.jsonl'}\n{combined}")

    def progress(self, project: Path) -> dict[str, Any]:
        process = self._active
        return {"engine": self.name, "status": "running" if process and process.poll() is None else "idle",
                "pid": process.pid if process and process.poll() is None else None,
                "progress": None}

    def cancel(self, project: Path) -> None:
        process = self._active
        if not process or process.poll() is not None:
            raise RuntimeError("Активный процесс HyperFrames в текущем сеансе не найден")
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    def errors(self, project: Path) -> list[str]:
        return list(self._last_errors)

    @staticmethod
    def save_result(source: Path, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        return destination

    def catalog(self, *, query: str | None = None, item_type: str | None = None, tag: str | None = None) -> str:
        args = ["catalog", "--json"]
        if query:
            args.append(query)
        if item_type:
            args += ["--type", item_type]
        if tag:
            args += ["--tag", tag]
        return self._run(self.command(*args), self.root).stdout

    def skills_status(self) -> str:
        return self._run(self.command("skills", "check", "--json"), self.root).stdout

    def capture_website(self, url: str, output: Path) -> str:
        return self._run(self.command("capture", url, "--output", str(output), "--skip-vision", "--json"), self.root).stdout

    def ensure_browser(self) -> str:
        return self._run(self.command("browser", "ensure"), self.root, stream=True).stdout

    def measure(self, operation: str, source: Path) -> str:
        if operation not in {"probe", "cuts", "events", "frames"}:
            raise ValueError(f"Неизвестный тип анализа HyperFrames: {operation}")
        return self._run(self.command("measure", operation, str(source), "--json"), source.parent).stdout

