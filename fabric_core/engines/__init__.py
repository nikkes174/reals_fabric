"""Rendering engine adapters used by Reels Fabric."""

from __future__ import annotations

from ..config import load_config
from .hyperframes import HyperFramesEngine
from .remotion import RemotionEngine


def engines() -> dict[str, object]:
    config = load_config()
    return {
        "remotion": RemotionEngine(config),
        "hyperframes": HyperFramesEngine(config),
    }


__all__ = ["HyperFramesEngine", "RemotionEngine", "engines"]
