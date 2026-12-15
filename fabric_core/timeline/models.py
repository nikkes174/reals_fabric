from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

PROJECT_TIMELINE = "fabric.timeline.json"
PROJECT_ENGINES = {"auto", "remotion", "hyperframes", "hybrid"}
SCENE_ENGINES = {"auto", "remotion", "hyperframes", "source"}
PROJECT_MODES = {"auto", "reels", "podcast", "talking_head", "voiceover", "motion", "promo",
                 "reference", "website", "presentation", "hybrid"}


def timeline_path(project: Path) -> Path:
    return project.expanduser().resolve() / PROJECT_TIMELINE


def load_timeline(project: Path) -> tuple[Path, dict[str, Any]]:
    root = project.expanduser().resolve()
    path = timeline_path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"Каталог проекта не найден: {root}")
    if not path.is_file():
        raise FileNotFoundError(f"Не найден {PROJECT_TIMELINE} в {root}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Не удалось прочитать {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{PROJECT_TIMELINE} должен содержать JSON-объект")
    return root, data


def project_file(root: Path, value: str, *, label: str, must_exist: bool = True) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: путь должен быть непустой строкой")
    candidate = Path(value)
    if candidate.is_absolute():
        raise ValueError(f"{label}: путь должен быть относительным к каталогу проекта")
    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"{label}: путь выходит за пределы проекта: {value}")
    if must_exist and not resolved.is_file():
        raise FileNotFoundError(f"{label}: файл не найден: {resolved}")
    return resolved


def scene_engine(project_engine: str, scene: dict[str, Any]) -> str:
    requested = scene.get("engine", "auto")
    if requested not in SCENE_ENGINES:
        raise ValueError(f"Сцена {scene.get('id', '?')}: неизвестный движок {requested!r}")
    if requested != "auto":
        return requested
    if scene.get("source"):
        return "source"
    composition = str(scene.get("composition", ""))
    if composition.lower().endswith((".html", ".htm")):
        return "hyperframes"
    if scene.get("composition_id"):
        return "remotion"
    if project_engine in {"remotion", "hyperframes"}:
        return project_engine
    raise ValueError(f"Сцена {scene.get('id', '?')}: задайте engine или путь к композиции")


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


_DEPENDENCY_PATTERNS = (
    re.compile(r"(?:src|href|poster)\s*=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE),
    re.compile(r"url\(\s*['\"]?([^)'\"]+)['\"]?\s*\)", re.IGNORECASE),
    re.compile(r"@import\s+(?:url\()?\s*['\"]([^'\"]+)['\"]", re.IGNORECASE),
    re.compile(r"(?:import|export)\s+(?:[^'\"]*?\s+from\s+)?['\"]([^'\"]+)['\"]"),
    re.compile(r"(?:fetch|new\s+URL)\(\s*['\"]([^'\"]+)['\"]"),
    re.compile(r"staticFile\(\s*['\"]([^'\"]+)['\"]"),
)
_TEXT_DEPENDENCY_SUFFIXES = {".html", ".htm", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".css", ".svg", ".json"}


def recursive_scene_dependencies(root: Path, scene: dict[str, Any], timeline: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Hash direct assets and statically referenced local HTML/CSS/JS dependencies."""
    root = root.resolve()
    pending: list[Path] = []
    for field in ("composition", "props", "source"):
        value = scene.get(field)
        if value:
            pending.append(project_file(root, str(value), label=f"сцена {scene['id']} / {field}"))
    for value in scene.get("assets", []):
        pending.append(project_file(root, str(value), label=f"сцена {scene['id']} / asset"))

    # Shared build locks and authored brand guidance affect all generated scenes.
    if scene.get("engine") in {"hyperframes", "remotion"}:
        for name in ("package.json", "package-lock.json", "npm-shrinkwrap.json", "hyperframes.lock.json", "FRAME.md"):
            candidate = root / name
            if candidate.is_file():
                pending.append(candidate)
    for owner in (scene, timeline or {}):
        for field in ("brand_profile", "style_profile", "brand_file"):
            value = owner.get(field)
            if isinstance(value, str) and value:
                pending.append(project_file(root, value, label=f"сцена {scene['id']} / {field}"))

    discovered: dict[Path, dict[str, str]] = {}
    while pending:
        path = pending.pop().resolve()
        if path in discovered:
            continue
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError as exc:
            raise ValueError(f"Зависимость сцены {scene['id']} выходит за пределы проекта: {path}") from exc
        discovered[path] = {"path": relative, "sha256": file_digest(path)}
        if path.suffix.lower() not in _TEXT_DEPENDENCY_SUFFIXES:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if path.suffix.lower() == ".json":
            try:
                value = json.loads(content)
            except json.JSONDecodeError:
                value = None
            candidates: list[str] = []
            def collect(item: Any) -> None:
                if isinstance(item, dict):
                    for child in item.values(): collect(child)
                elif isinstance(item, list):
                    for child in item: collect(child)
                elif isinstance(item, str) and Path(item).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".png", ".jpg", ".jpeg", ".webp", ".wav", ".mp3", ".aac", ".ttf", ".otf", ".woff", ".woff2", ".json", ".md", ".txt", ".srt"}:
                    candidates.append(item)
            collect(value)
            for item in candidates:
                for dependency in ((path.parent / item).resolve(), (root / item).resolve()):
                    if dependency.is_file() and dependency not in discovered:
                        pending.append(dependency)
        for pattern in _DEPENDENCY_PATTERNS:
            for match in pattern.finditer(content):
                value = match.group(1).strip()
                if value.startswith(("/", "\\")):
                    continue
                dependency = (path.parent / value.split("#", 1)[0].split("?", 1)[0]).resolve()
                if dependency.is_file() and dependency not in discovered:
                    pending.append(dependency)
    return [discovered[path] for path in sorted(discovered, key=lambda item: item.as_posix().lower())]


def recursive_remotion_dependencies(remotion_root: Path, composition_id: str) -> list[dict[str, str]]:
    """Hash the selected Remotion composition's local import graph and its build lock."""
    base = remotion_root.expanduser().resolve()
    source_root = base / "src"
    root_file = next((path for path in (source_root / "Root.tsx", source_root / "Root.ts", source_root / "Root.jsx",
                                         source_root / "Root.js") if path.is_file()), None)
    entry = next((path for path in (source_root / "index.ts", source_root / "index.tsx", source_root / "index.js") if path.is_file()), None)
    roots: list[Path] = [path for path in (base / "package.json", base / "package-lock.json", base / "npm-shrinkwrap.json",
                                           entry, root_file) if path and path.is_file()]
    registration_files = {path.resolve() for path in (entry, root_file) if path and path.is_file()}
    if root_file:
        content = root_file.read_text(encoding="utf-8", errors="ignore")
        tags = re.findall(r"<Composition\b[^>]*>", content, flags=re.IGNORECASE | re.DOTALL)
        target_tag = next((tag for tag in tags if re.search(
            rf"\bid\s*=\s*['\"]{re.escape(composition_id)}['\"]", tag)), None)
        component = None
        if target_tag:
            match = re.search(r"component\s*=\s*\{\s*([A-Za-z_$][\w$.]*)", target_tag)
            component = match.group(1).split(".", 1)[0] if match else None
        if component:
            imports = re.findall(r"import\s+([\s\S]*?)\s+from\s+['\"]([^'\"]+)['\"]", content)
            for bindings, specifier in imports:
                if not specifier.startswith((".", "@/")):
                    continue
                resolved = _resolve_local_import(specifier, root_file.parent, base)
                if re.search(rf"\b{re.escape(component)}\b", bindings) and resolved:
                    roots.append(resolved)
                elif resolved and resolved.suffix.lower() in {".css", ".json"}:
                    roots.append(resolved)
    discovered: dict[Path, dict[str, str]] = {}
    pending = list(roots)
    while pending:
        path = pending.pop().resolve()
        if path in discovered:
            continue
        try:
            relative = path.relative_to(base).as_posix()
        except ValueError as exc:
            raise ValueError(f"Зависимость Remotion выходит за пределы проекта: {path}") from exc
        if not path.is_file():
            continue
        discovered[path] = {"path": f"@remotion/{relative}", "sha256": file_digest(path)}
        if path in registration_files or path.suffix.lower() not in _TEXT_DEPENDENCY_SUFFIXES:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        for match in _DEPENDENCY_PATTERNS:
            for found in match.finditer(content):
                specifier = found.group(1).strip()
                if specifier.startswith((".", "@/")):
                    dependency = _resolve_local_import(specifier, path.parent, base)
                    if dependency and dependency not in discovered:
                        pending.append(dependency)
                elif "fetch" in match.pattern or "staticFile" in match.pattern:
                    dependency = (base / "public" / specifier).resolve()
                    if dependency.is_file() and dependency not in discovered:
                        pending.append(dependency)
    return [discovered[path] for path in sorted(discovered, key=lambda item: item.as_posix().lower())]


def _resolve_local_import(specifier: str, parent: Path, root: Path) -> Path | None:
    candidate = ((root / "src" / specifier[2:]) if specifier.startswith("@/") else parent / specifier).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"Import Remotion выходит за пределы runtime проекта: {specifier}") from exc
    options = [candidate]
    if not candidate.suffix:
        options.extend(candidate.with_suffix(suffix) for suffix in (".tsx", ".ts", ".jsx", ".js", ".mjs", ".css", ".json", ".svg"))
        options.extend(candidate / f"index{suffix}" for suffix in (".tsx", ".ts", ".jsx", ".js", ".mjs"))
    return next((option for option in options if option.is_file()), None)


def scene_cache_key(root: Path, timeline: dict[str, Any], scene: dict[str, Any], engine_name: str,
                    engine_version: str, *, remotion_root: Path | None = None) -> str:
    inputs = recursive_scene_dependencies(root, scene, timeline)
    if engine_name == "remotion" and remotion_root:
        inputs.extend(recursive_remotion_dependencies(remotion_root, str(scene.get("composition_id", ""))))
    payload: dict[str, Any] = {
        "engine": engine_name,
        "engine_version": engine_version,
        "scene": {key: value for key, value in scene.items() if key not in {"start_frame"}},
        "dependencies": inputs,
        "canvas": [timeline["width"], timeline["height"], timeline["fps"]],
    }
    if timeline.get("creative_preset"):
        payload["creative_policy"] = {"preset": timeline["creative_preset"],
                                      "guardrails": timeline.get("creative_guardrails")}
    if scene.get("kind", "video") == "overlay":
        payload["start_frame"] = scene["start_frame"]
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
