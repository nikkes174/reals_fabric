from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .base import EngineStatus, EngineUnavailable, emit_output_line


class RemotionEngine:
    """Adapter to the existing local Remotion installation."""

    name = "remotion"

    def __init__(self, config: dict[str, Any]):
        self.root = Path(__file__).resolve().parents[2]
        self.project = Path(config["remotion_project"])
        self.node = shutil.which("node")
        self.cli = self.project / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
        self._active: subprocess.Popen[str] | None = None
        self._last_errors: list[str] = []

    def status(self) -> EngineStatus:
        if not self.node or not self.cli.is_file():
            return EngineStatus(self.name, False, detail="Remotion не установлен; проверьте runtime/remotion")
        try:
            data = json.loads((self.project / "node_modules" / "remotion" / "package.json").read_text(encoding="utf-8"))
            version = data.get("version")
        except (OSError, ValueError):
            version = None
        return EngineStatus(self.name, True, version, str(self.project))

    def check(self, project: Path | None = None) -> None:
        status = self.status()
        if not status.available:
            raise EngineUnavailable(status.detail)
        result = subprocess.run([self.node, str(self.cli), "versions"], cwd=self.project,
                                text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=15)
        if result.returncode:
            raise RuntimeError(result.stderr[-2000:] or result.stdout[-2000:] or "Remotion versions failed")

    def prepare_project(self, project: Path, **options: Any) -> None:
        if not self.status().available:
            raise EngineUnavailable(self.status().detail)
        project.mkdir(parents=True, exist_ok=True)

    def validate(self, project: Path) -> None:
        self.check(project)
        if not (self.project / "src" / "index.ts").is_file():
            raise FileNotFoundError(f"Не найден entry-point Remotion: {self.project / 'src' / 'index.ts'}")

    def preview(self, project: Path, **options: Any) -> None:
        command = shutil.which("npm.cmd") or shutil.which("npm")
        if not command:
            raise EngineUnavailable("Не найден npm для Remotion Studio")
        subprocess.Popen([command, "run", "dev"], cwd=self.project, creationflags=0x00000008 if __import__("os").name == "nt" else 0)

    def render_scene(self, project: Path, scene: dict[str, Any], output: Path, **options: Any) -> None:
        status = self.status()
        if not status.available or not self.node:
            raise EngineUnavailable(status.detail)
        composition = scene.get("composition_id")
        if not composition:
            raise ValueError(f"Remotion-сцена {scene.get('id')} должна задать composition_id")
        props = scene.get("props")
        props_data: dict[str, Any] = {}
        if props:
            props_path = project / props
            props_data = json.loads(props_path.read_text(encoding="utf-8-sig"))
            if not isinstance(props_data, dict):
                raise ValueError(f"Props Remotion-сцены {scene['id']} должны быть JSON-объектом")
        if options.get("creative_preset"):
            props_data["realsFabricCreative"] = {"preset": options["creative_preset"],
                                                   "guardrails": options.get("guardrails") or {}}
        props_file = project / ".fabric" / "work" / f"{scene['id']}.{os.getpid()}.{time.time_ns()}.props.json"
        props_file.parent.mkdir(parents=True, exist_ok=True)
        props_file.write_text(json.dumps(props_data, ensure_ascii=False) + "\n", encoding="utf-8")
        props = props_file
        output.parent.mkdir(parents=True, exist_ok=True)
        performance = options.get("performance", "balanced")
        concurrency = {"low": 1, "balanced": 2, "auto": 2, "high": 4}.get(performance, 2)
        args = [self.node, str(self.cli), "render", "src/index.ts", str(composition), str(output), f"--props={props}",
                f"--concurrency={concurrency}", f"--fps={options['fps']}", f"--width={options['width']}",
                f"--height={options['height']}", f"--duration-in-frames={options['duration_frames']}"]
        process: subprocess.Popen[str] | None = None
        try:
            process = subprocess.Popen(args, cwd=self.project, text=True, encoding="utf-8", errors="replace",
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self._active = process
            output_lines: list[str] = []
            assert process.stdout is not None
            for line in process.stdout:
                output_lines.append(line)
                emit_output_line(line)
            process.wait()
            result = subprocess.CompletedProcess(args, process.returncode, "".join(output_lines), "")
        except KeyboardInterrupt:
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
            raise
        finally:
            self._active = None
            props_file.unlink(missing_ok=True)
        if result.returncode or not output.is_file() or output.stat().st_size < 512:
            details = (result.stderr or result.stdout)[-4000:]
            self._last_errors = [details]
            raise RuntimeError(f"Remotion-сцена {scene['id']} не отрендерилась: {details}")
        self._last_errors = []

    def progress(self, project: Path) -> dict[str, Any]:
        process = self._active
        return {"engine": self.name, "status": "running" if process and process.poll() is None else "idle",
                "pid": process.pid if process and process.poll() is None else None,
                "progress": None}

    def cancel(self, project: Path) -> None:
        process = self._active
        if not process or process.poll() is not None:
            raise RuntimeError("Активный процесс Remotion в текущем сеансе не найден")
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
