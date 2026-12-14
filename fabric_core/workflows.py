from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlparse
from typing import Any

from .config import load_config
from .effects.registry import catalog as official_catalog, remotion_catalog
from .engines import engines
from .engines.hyperframes import HyperFramesEngine
from .engines.hybrid import HybridRenderer
from .references.analyzer import analyze_reference
from .timeline.models import PROJECT_TIMELINE


def engine_report() -> list[dict[str, Any]]:
    return [{"engine": name, "available": (status := adapter.status()).available,
             "version": status.version, "detail": status.detail}
            for name, adapter in engines().items()]


def print_engines(*, diagnostics: bool = False) -> None:
    for item in engine_report():
        version = f" v{item['version']}" if item["version"] else ""
        detail = f" — {item['detail']}" if item["detail"] else ""
        print(f"{'OK' if item['available'] else 'НЕДОСТУПЕН'}: {item['engine']}{version}{detail}")
    if diagnostics:
        root = Path(__file__).resolve().parents[1]
        skill = root / ".agents" / "skills" / "reels-fabric-hyperframes" / "SKILL.md"
        print(f"{'OK' if skill.is_file() else 'НЕТ'}: локальная инструкция HyperFrames ({skill})")
        try:
            components = remotion_catalog(root)
            print(f"OK: компоненты существующего ReelKit: {len(components)}")
        except OSError as exc:
            print(f"НЕТ: каталог ReelKit: {exc}")
        hyperframes = engines()["hyperframes"]
        if hyperframes.status().available:
            try:
                result = hyperframes._run(hyperframes.command("doctor", "--json"), hyperframes.root, allow_failure=True)
                report = json.loads(result.stdout)
                ready = bool(report.get("renderReady"))
                state = "зависимости обнаружены" if ready else "нет готового окружения"
                print(f"HyperFrames: {state} по doctor (сам рендер не запускался)")
                for check in report.get("checks", []):
                    if not check.get("ok") and not check.get("optional"):
                        print(f"  Требуется: {check.get('name')} — {check.get('detail')}")
            except Exception as exc:
                print(f"НЕТ: диагностика локального HyperFrames: {exc}")


def print_effects(engine_name: str = "hyperframes", query: str | None = None, category: str | None = None, item_type: str | None = None,
                  install_id: str | None = None, project: Path | None = None) -> None:
    engine = engines()["hyperframes"]
    if install_id:
        if engine_name != "hyperframes":
            raise ValueError("Добавлять можно только выбранные официальные компоненты HyperFrames")
        if not project:
            raise ValueError("Для установки компонента укажите --project")
        root = project.expanduser().resolve()
        if not root.is_dir() or not (root / "index.html").is_file():
            raise FileNotFoundError(f"Не найден HyperFrames-проект с index.html: {root}")
        result = engine._run(engine.command("add", install_id, "--dir", str(root), "--no-clipboard"), ROOT)
        print(result.stdout)
        return
    payload = official_catalog(engine, engine_name=engine_name, query=query, category=category,
                               item_type=item_type, root=Path(__file__).resolve().parents[1])
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def print_skills(check_upstream: bool = False) -> None:
    root = Path(__file__).resolve().parents[1]
    skill_root = root / ".agents" / "skills"
    local_skill = skill_root / "reels-fabric-hyperframes" / "SKILL.md"
    print(f"Интегрированная инструкция Codex: {local_skill}")
    official_names = (
        "hyperframes", "hyperframes-cli", "hyperframes-registry", "media-use",
        "figma", "slideshow", "remotion-to-hyperframes", "reverse-any-video", "style-sampling",
    )
    installed = [name for name in official_names if (skill_root / name / "SKILL.md").is_file()]
    print(f"Официальные HyperFrames Skills в проекте ({len(installed)}/{len(official_names)}, v0.10.43): "
          f"{', '.join(installed) if installed else 'не установлены'}")
    missing = [name for name in official_names if name not in installed]
    if missing:
        print(f"Отсутствуют: {', '.join(missing)}. См. docs/hyperframes.md для локальной установки.")
    engine = engines()["hyperframes"]
    if not engine.status().available:
        print(f"Проверка обновлений требует HyperFrames CLI {engine.status().version or '0.10.43'}.")
        return
    if not check_upstream:
        print("Проверка новых upstream-версий: python fabric.py skills --check-upstream (нужен сетевой доступ).")
        return
    try:
        print(engine.skills_status())
    except RuntimeError as exc:
        print(f"Не удалось проверить upstream-версии: {exc}")
        print("Локально установленные копии остаются доступны; повторите проверку при наличии сети.")


def create_motion_project(project_id: str, resolution: str = "portrait") -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", project_id) or ".." in project_id:
        raise ValueError("ID проекта содержит только латинские буквы, цифры, точку, дефис и подчёркивание")
    if resolution not in {"portrait", "landscape"}:
        raise ValueError("resolution должен быть portrait или landscape")
    workspace = Path(load_config()["workspace"])
    project = workspace / "projects" / project_id
    engine: HyperFramesEngine = engines()["hyperframes"]  # type: ignore[assignment]
    engine.prepare_project(project, resolution=resolution)
    html = (project / "index.html").read_text(encoding="utf-8")
    width_match = re.search(r'data-width=["\'](\d+)', html)
    height_match = re.search(r'data-height=["\'](\d+)', html)
    duration_match = re.search(r'data-duration=["\']([0-9.]+)', html)
    width = int(width_match.group(1)) if width_match else (1080 if resolution == "portrait" else 1920)
    height = int(height_match.group(1)) if height_match else (1920 if resolution == "portrait" else 1080)
    seconds = float(duration_match.group(1)) if duration_match else 5.0
    fps = 30
    timeline = {"schema_version": 1, "project": project_id, "mode": "motion", "engine": "hyperframes",
                "width": width, "height": height, "fps": fps, "duration_frames": round(seconds * fps),
                "scenes": [{"id": "main", "engine": "hyperframes", "kind": "video",
                            "composition": "index.html", "duration_frames": round(seconds * fps)}],
                "output": "output/final.mp4"}
    (project / PROJECT_TIMELINE).write_text(json.dumps(timeline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return project


def create_website_capture(url: str, project: Path) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("URL сайта должен начинаться с https:// или http://")
    root = project.expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Проект не найден: {root}")
    output = root / "website-capture"
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"Папка захвата уже содержит файлы: {output}")
    result = engines()["hyperframes"].capture_website(url, output)  # type: ignore[attr-defined]
    return result


def run_project(project: Path, engine: str | None = None, selected_scenes: list[str] | None = None,
                *, output_override: Path | None = None, performance: str = "balanced") -> Path:
    return HybridRenderer(project, engine_override=engine).render(selected=selected_scenes,
                                                                  output_override=output_override,
                                                                  performance=performance)


def run_reference(video: Path, *, export: bool = False, include_audio: bool = False) -> Path:
    return analyze_reference(video, export=export, include_audio=include_audio)
