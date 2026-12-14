from __future__ import annotations

import webbrowser
from pathlib import Path

from ..engines.hybrid import HybridRenderer


def preview_project(project: Path, engine: str | None = None) -> Path | None:
    root = project.expanduser().resolve()
    renderer = HybridRenderer(root, engine_override=engine)
    chosen = renderer.selected_engine()
    if chosen == "hyperframes":
        renderer._adapters()["hyperframes"].preview(root)
        return None
    if chosen == "remotion":
        renderer._adapters()["remotion"].preview(root)
        return None
    output = renderer.render()
    webbrowser.open(output.as_uri())
    return output
