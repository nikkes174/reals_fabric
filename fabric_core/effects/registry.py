from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..engines.hyperframes import HyperFramesEngine


def remotion_catalog(root: Path, query: str | None = None, category: str | None = None) -> list[dict[str, str]]:
    kit = root / "plugins" / "it-reelsmaker" / "skills" / "it-reelsmaker" / "assets" / "remotion-kit" / "kit"
    items: list[dict[str, str]] = []
    for path in sorted(kit.rglob("*.tsx")):
        name = path.stem
        if name in {"types", "parts", "tones", "index"}:
            continue
        relative = path.relative_to(kit).as_posix()
        category_name = "scenes" if relative.startswith("scenes/") else "remotion-kit"
        if any(token in name.casefold() for token in ("transition", "flash", "whip")):
            category_name = "transitions"
        item = {"id": f"remotion:{relative.removesuffix('.tsx')}", "name": name,
                "category": category_name, "engine": "remotion", "source": relative,
                "version": "current ReelKit"}
        if category and category.casefold() not in category_name.casefold():
            continue
        haystack = " ".join(item.values()).casefold()
        if query and query.casefold() not in haystack:
            continue
        items.append(item)
    return items


def catalog(engine: HyperFramesEngine, *, engine_name: str = "hyperframes", query: str | None = None,
            category: str | None = None, item_type: str | None = None, root: Path | None = None) -> Any:
    """Return the official HyperFrames registry payload; never invent local substitutes."""
    if engine_name == "remotion":
        return remotion_catalog(root or Path(__file__).resolve().parents[2], query, category)
    if engine_name == "all":
        local = remotion_catalog(root or Path(__file__).resolve().parents[2], query, category)
        official = catalog(engine, query=query, category=category, item_type=item_type)
        return {"remotion": local, "hyperframes_official": official}
    output = engine.catalog(query=query or category, item_type=item_type)
    try:
        payload = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Официальный каталог HyperFrames не вернул JSON") from exc
    if not category:
        return payload
    needle = category.casefold()

    def matches(value: Any) -> bool:
        if isinstance(value, dict):
            if any(needle in str(value.get(key, "")).casefold() for key in ("category", "tags", "name", "title", "description")):
                return True
            return any(matches(item) for item in value.values())
        if isinstance(value, list):
            return any(matches(item) for item in value)
        return False

    if isinstance(payload, list):
        return [item for item in payload if matches(item)]
    if isinstance(payload, dict):
        result = dict(payload)
        for key, value in payload.items():
            if isinstance(value, list):
                result[key] = [item for item in value if matches(item)]
        return result
    return payload
