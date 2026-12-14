from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Any, Protocol


@dataclass(frozen=True)
class EngineStatus:
    name: str
    available: bool
    version: str | None = None
    detail: str = ""


class RenderEngine(Protocol):
    name: str

    def status(self) -> EngineStatus: ...
    def check(self, project: Path | None = None) -> None: ...
    def prepare_project(self, project: Path, **options: Any) -> None: ...
    def validate(self, project: Path) -> None: ...
    def preview(self, project: Path, **options: Any) -> None: ...
    def render_scene(self, project: Path, scene: dict[str, Any], output: Path, **options: Any) -> None: ...
    def progress(self, project: Path) -> dict[str, Any]: ...
    def cancel(self, project: Path) -> None: ...
    def errors(self, project: Path) -> list[str]: ...
    def save_result(self, source: Path, destination: Path) -> Path: ...


class EngineUnavailable(RuntimeError):
    """Raised when an optional renderer is not installed or cannot run."""


def emit_output_line(line: str) -> None:
    """Write subprocess output safely even when the Windows console uses cp1251."""
    stream = sys.stdout
    encoding = stream.encoding or "utf-8"
    stream.write(line.encode(encoding, errors="replace").decode(encoding, errors="replace"))
    stream.flush()
