from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import os
from pathlib import Path

from fabric_core import engine
from fabric_core.config import ROOT, load_config
from fabric_core.jobs import job_dir, read_job
from fabric_core.preview.manager import preview_project
from fabric_core.workflows import create_motion_project, create_website_capture, print_effects, print_engines, print_skills, run_project, run_reference


def main() -> int:
    parser = argparse.ArgumentParser(description="Локальная фабрика видео Reels Fabric")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("engines", help="доступность движков рендеринга")
    effects = sub.add_parser("effects", help="официальный каталог эффектов HyperFrames")
    effects.add_argument("--engine", choices=("hyperframes", "remotion", "all"), default="hyperframes")
    effects.add_argument("--category", help="поиск по категории официального каталога")
    effects.add_argument("--query", help="строка поиска в официальном каталоге")
    effects.add_argument("--type", dest="item_type", choices=("block", "component", "example"))
    effects.add_argument("--add", dest="install_id", help="установить выбранный официальный ID в проект")
    effects.add_argument("--project", help="папка целевого HyperFrames-проекта")
    skills = sub.add_parser("skills", help="инструкция и статус HyperFrames Agent Skills")
    skills.add_argument("--check-upstream", action="store_true", help="проверить опубликованные навыки через официальный CLI")
    motion = sub.add_parser("motion", help="создать проект Motion Graphics через официальный HyperFrames CLI")
    motion.add_argument("--id", required=True)
    motion.add_argument("--resolution", choices=("portrait", "landscape"), default="portrait")
    reference = sub.add_parser("reference", help="измерить локальный видео-референс средствами HyperFrames")
    reference.add_argument("--video", required=True)
    website = sub.add_parser("website", help="захватить страницу сайта в проект HyperFrames")
    website.add_argument("--url", required=True)
    website.add_argument("--project", required=True)
    preview = sub.add_parser("preview", help="предпросмотр HyperFrames/Remotion проекта")
    preview.add_argument("--project", required=True)
    preview.add_argument("--engine", choices=("auto", "remotion", "hyperframes", "hybrid"))
    browser = sub.add_parser("browser", help="управление локальным браузером HyperFrames")
    browser_sub = browser.add_subparsers(dest="browser_action", required=True)
    browser_sub.add_parser("ensure", help="установить закреплённый Chromium в runtime cache")
    create = sub.add_parser("create-job"); create.add_argument("--id", required=True)
    for command in ("inspect", "plan", "status", "cancel"):
        p = sub.add_parser(command); p.add_argument("--job", required=True)
    render = sub.add_parser("render", help="рендер существующей voiceover-задачи или frame-based проекта")
    render.add_argument("--job", help="ID существующей voiceover-задачи")
    render.add_argument("--project", help="путь к проекту с fabric.timeline.json")
    render.add_argument("--engine", choices=("auto", "remotion", "hyperframes", "hybrid"))
    render.add_argument("--scene", action="append", help="принудительно перерендерить указанную сцену (можно повторять)")
    args = parser.parse_args()
    try:
        if args.command == "doctor":
            result = engine.doctor()
            print_engines(diagnostics=True)
            return result
        if args.command == "engines": print_engines()
        elif args.command == "effects": print_effects(args.engine, args.query, args.category, args.item_type, args.install_id, Path(args.project) if args.project else None)
        elif args.command == "skills": print_skills(args.check_upstream)
        elif args.command == "motion":
            path = create_motion_project(args.id, args.resolution)
            print(f"Создан проект HyperFrames: {path}\nТаймлайн Reels Fabric: {path / 'fabric.timeline.json'}")
        elif args.command == "reference":
            path = run_reference(Path(args.video))
            print(f"Измерения референса сохранены: {path}")
        elif args.command == "website":
            result = create_website_capture(args.url, Path(args.project))
            print(result)
        elif args.command == "preview":
            path = preview_project(Path(args.project), args.engine)
            if path: print(f"Собранный предпросмотр: {path}")
        elif args.command == "browser":
            from fabric_core.engines import engines
            result = engines()["hyperframes"].ensure_browser()
            if result: print(result)
        if args.command == "create-job":
            path = job_dir(args.id, create=True)
            print(f"Создана задача: {path}\nЗаполните input/ и отредактируйте job.json.")
        elif args.command == "inspect": engine.inspect(args.job)
        elif args.command == "plan": engine.plan(args.job)
        elif args.command == "render":
            if args.project:
                path = run_project(Path(args.project), args.engine, args.scene)
                print(f"Проверенный MP4: {path}")
            elif args.job:
                if args.engine not in (None, "auto", "remotion"):
                    raise ValueError("Существующие voiceover job используют Remotion; для отдельного HyperFrames/hybrid проекта создайте motion project.")
                engine.render(args.job)
            else:
                raise ValueError("Для render укажите --job или --project")
        elif args.command == "status":
            path = job_dir(args.job); print((path / "status.json").read_text(encoding="utf-8"))
        elif args.command == "cancel": engine.cancel(args.job)
        return 0
    except Exception as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
