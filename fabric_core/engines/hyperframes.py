from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .base import EngineStatus, EngineUnavailable, emit_output_line

HYPERFRAMES_VERSION = "0.10.43"
MIN_NODE = (22, 19, 0)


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

    def probe_browser(self, timeout: int = 20) -> dict[str, Any]:
        """Launch the selected browser once with an isolated profile and report a real DOM response."""
        try:
            browser = self._configured_browser()
        except EngineUnavailable as exc:
            return {"available": False, "error": str(exc)}
        if browser is None:
            return {"available": False, "error": "Не найден системный Chrome/Edge; используйте fabric.py browser ensure"}
        profile = Path(tempfile.mkdtemp(prefix="reals-fabric-browser-probe-"))
        process: subprocess.Popen[str] | None = None
        try:
            command = [str(browser), "--headless=new", "--disable-gpu", "--no-first-run",
                       "--no-default-browser-check", "--disable-extensions", "--disable-background-networking",
                       f"--user-data-dir={profile / 'profile'}", "--dump-dom", "about:blank"]
            process_options: dict[str, Any] = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                                                else {"start_new_session": True})
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       encoding="utf-8", errors="replace", **process_options)
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                self._stop_owned_process_tree(process)
                return {"available": False, "browser": str(browser), "error": f"таймаут запуска браузера ({timeout} с)",
                        "stderr": str(exc.stderr or "")[-2000:]}
            if process.returncode:
                return {"available": False, "browser": str(browser), "returncode": process.returncode,
                        "stderr": stderr[-2000:]}
            if "<html" not in stdout.lower():
                return {"available": False, "browser": str(browser), "error": "браузер не вернул HTML для about:blank",
                        "stdout": stdout[-2000:], "stderr": stderr[-2000:]}
            return {"available": True, "browser": str(browser), "probe": "isolated_headless_about_blank"}
        except OSError as exc:
            return {"available": False, "browser": str(browser), "error": str(exc)}
        finally:
            shutil.rmtree(profile, ignore_errors=True)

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
        private_temp: Path | None = None
        try:
            environment = os.environ.copy()
            environment["HYPERFRAMES_NO_TELEMETRY"] = "1"
            if "--browser-gpu=false" in args or "--no-browser-gpu" in args:
                environment["PRODUCER_BROWSER_GPU_MODE"] = "software"
                environment["PRODUCER_DISABLE_GPU"] = "true"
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
            if stream:
                output_lines: list[str] = []
                assert process.stdout is not None
                for line in process.stdout:
                    output_lines.append(line)
                    emit_output_line(line)
                process.wait(timeout=timeout)
                stdout, stderr = "".join(output_lines), ""
            else:
                stdout, stderr = process.communicate(timeout=timeout)
            result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        except KeyboardInterrupt:
            if process:
                self._stop_owned_process_tree(process)
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            if process:
                self._stop_owned_process_tree(process)
            raise RuntimeError(f"HyperFrames не выполнил команду: {exc}") from exc
        except BaseException:
            if process:
                self._stop_owned_process_tree(process)
            raise
        finally:
            self._active = None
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
        output.parent.mkdir(parents=True, exist_ok=True)
        args = ["render", "-c", str(composition), "--fps", str(options["fps"]), "--output", str(output),
                "--quality", {"low": "draft", "balanced": "looks", "auto": "looks", "high": "delivery"}.get(options.get("performance"), "looks")]
        performance = options.get("performance", "balanced")
        if performance == "low":
            args += ["--no-browser-gpu", "--workers=1", "--low-memory-mode"]
        elif performance == "high":
            args += ["--workers=2"]
        elif os.environ.get("PRODUCER_BROWSER_GPU_MODE", "").strip().lower() == "software":
            # Keep balanced scene quality while avoiding HyperFrames' auto GPU/worker probe on systems
            # where Chrome's GPU process cannot start. This changes capture strategy, not the timeline.
            args += ["--no-browser-gpu", "--workers=1", "--low-memory-mode"]
        else:
            args += ["--workers=auto"]
        if scene.get("kind", "video") == "overlay":
            args += ["--format", "webm"]
        self._run(self.command(*args), project, stream=True)
        if not output.is_file() or output.stat().st_size < 512:
            raise RuntimeError(f"HyperFrames завершил рендер без пригодного файла: {output}")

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

