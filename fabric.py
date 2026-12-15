from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent
_LOCAL_PYTHON = (_REPO_ROOT / ".venv" / "Scripts" / "python.exe" if os.name == "nt"
                 else _REPO_ROOT / ".venv" / "bin" / "python")
if _LOCAL_PYTHON.is_file():
    local_python_path = os.path.normcase(os.path.abspath(_LOCAL_PYTHON))
    active_python_path = os.path.normcase(os.path.abspath(sys.executable))
    if local_python_path != active_python_path:
        os.execv(str(_LOCAL_PYTHON), [str(_LOCAL_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]])
elif sys.version_info[:2] != (3, 12):
    raise SystemExit("Reels Fabric требует Python 3.12. Запустите setup.ps1, чтобы создать .venv, затем повторите команду.")

from fabric_core import engine
from fabric_core.config import load_config, resolve_repo_path
from fabric_core.engines.hybrid import cancel_project_render
from fabric_core.brands import add_published_topic, build_style_profile, list_published_topics
from fabric_core.jobs import atomic_json, job_dir, read_job, validate_job
from fabric_core.presets import get_preset, load_presets
from fabric_core.preview.manager import preview_project
from fabric_core.workflows import create_motion_project, create_website_capture, print_effects, print_engines, print_skills, run_project, run_reference


def main() -> int:
    parser = argparse.ArgumentParser(description="Локальная фабрика видео Reels Fabric")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor_parser = sub.add_parser("doctor")
    doctor_parser.add_argument("--deep", action="store_true", help="один раз запустить локальный браузер в изолированном профиле")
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
    reference.add_argument("--export", action="store_true", help="собрать ZIP-пакет для просмотра и анализа")
    reference.add_argument("--include-audio", action="store_true", help="добавить аудио в экспортируемый ZIP")
    style_profile = sub.add_parser("style-profile", help="добавить измерения референсов в профиль существующего бренда")
    style_profile.add_argument("--brand", required=True)
    style_profile.add_argument("--reference", action="append", required=True, help="каталог reference или analysis.json; можно повторять")
    topic = sub.add_parser("topic", help="реестр опубликованных тем профиля бренда")
    topic_sub = topic.add_subparsers(dest="topic_action", required=True)
    topic_add = topic_sub.add_parser("add")
    topic_add.add_argument("--brand", required=True)
    topic_add.add_argument("--title", required=True)
    topic_add.add_argument("--category")
    topic_add.add_argument("--date")
    topic_add.add_argument("--reference")
    topic_add.add_argument("--hook")
    topic_add.add_argument("--summary")
    topic_add.add_argument("--statistics", help="JSON с фактически предоставленной статистикой")
    topic_list = topic_sub.add_parser("list")
    topic_list.add_argument("--brand", required=True)
    website = sub.add_parser("website", help="захватить страницу сайта в проект HyperFrames")
    website.add_argument("--url", required=True)
    website.add_argument("--project", required=True)
    preview = sub.add_parser("preview", help="предпросмотр HyperFrames/Remotion проекта")
    preview.add_argument("--project", required=True)
    preview.add_argument("--engine", choices=("auto", "remotion", "hyperframes", "hybrid"))
    preview.add_argument("--performance", choices=("low", "balanced", "high", "auto"), default="low")
    browser = sub.add_parser("browser", help="управление локальным браузером HyperFrames")
    browser_sub = browser.add_subparsers(dest="browser_action", required=True)
    browser_sub.add_parser("ensure", help="установить закреплённый Chromium в runtime cache")
    browser_sub.add_parser("check", help="проверить фактический запуск системного Chrome с отдельным профилем")
    presets = sub.add_parser("presets", help="профессиональные профили монтажа")
    preset_sub = presets.add_subparsers(dest="preset_action", required=True)
    preset_sub.add_parser("list", help="показать доступные профили")
    preset_show = preset_sub.add_parser("show", help="показать правила профиля")
    preset_show.add_argument("preset_id", choices=tuple(load_presets()))
    preset_apply = preset_sub.add_parser("apply", help="назначить профиль существующей задаче")
    preset_apply.add_argument("preset_id", choices=tuple(load_presets()))
    preset_apply.add_argument("--job", required=True)
    create = sub.add_parser("create-job"); create.add_argument("--id", required=True)
    for command in ("inspect", "plan", "status"):
        p = sub.add_parser(command); p.add_argument("--job", required=True)
    cancel = sub.add_parser("cancel", help="отменить legacy job или рендер указанного timeline-проекта")
    cancel_target = cancel.add_mutually_exclusive_group(required=True)
    cancel_target.add_argument("--job")
    cancel_target.add_argument("--project")
    render = sub.add_parser("render", help="рендер существующей voiceover-задачи или frame-based проекта")
    render.add_argument("--job", help="ID существующей voiceover-задачи")
    render.add_argument("--project", help="путь к проекту с fabric.timeline.json")
    render.add_argument("--engine", choices=("auto", "remotion", "hyperframes", "hybrid"))
    render.add_argument("--scene", action="append", help="принудительно перерендерить указанную сцену (можно повторять)")
    render.add_argument("--performance", choices=("low", "balanced", "high", "auto"), default="balanced")
    render.add_argument("--quick-preview", action="store_true", help="рендерить в .fabric/preview, не заменяя финальный мастер")
    runner = sub.add_parser("runner", help="локальная очередь безопасных заданий рендеринга Windows")
    runner_sub = runner.add_subparsers(dest="runner_action", required=True)
    runner_submit = runner_sub.add_parser("submit", help="поставить проверенный проект в очередь")
    runner_submit.add_argument("--project", required=True)
    runner_submit.add_argument("--performance", choices=("low", "balanced", "high", "auto"), default="balanced")
    runner_submit.add_argument("--quick-preview", action="store_true")
    for action in ("status", "cancel", "resume", "logs", "result"):
        command = runner_sub.add_parser(action)
        command.add_argument("--id", required=True)
        if action == "logs": command.add_argument("--tail", type=int, default=100)
    runner_serve = runner_sub.add_parser("serve", help=argparse.SUPPRESS)
    runner_serve.add_argument("--poll-seconds", type=float, default=0.5)
    args = parser.parse_args()
    try:
        if args.command == "doctor":
            result = engine.doctor()
            print_engines(diagnostics=True)
            if args.deep:
                from fabric_core.engines import engines
                browser = engines()["hyperframes"].probe_browser()
                print(json.dumps({"system_browser": browser}, ensure_ascii=False, indent=2))
                if not browser.get("available"):
                    result = max(result, 1)
            return result
        if args.command == "engines": print_engines()
        elif args.command == "effects": print_effects(args.engine, args.query, args.category, args.item_type, args.install_id, resolve_repo_path(args.project) if args.project else None)
        elif args.command == "skills": print_skills(args.check_upstream)
        elif args.command == "motion":
            path = create_motion_project(args.id, args.resolution)
            print(f"Создан проект HyperFrames: {path}\nТаймлайн Reels Fabric: {path / 'fabric.timeline.json'}")
        elif args.command == "reference":
            if args.include_audio and not args.export:
                raise ValueError("--include-audio допустим только вместе с --export")
            path = run_reference(resolve_repo_path(args.video), export=args.export, include_audio=args.include_audio)
            print(f"Измерения референса сохранены: {path}")
            if args.export:
                report = json.loads(path.read_text(encoding="utf-8"))
                print(f"ZIP-пакет: {report.get('export_zip')}")
        elif args.command == "style-profile":
            profile = build_style_profile(args.brand, [resolve_repo_path(item) for item in args.reference])
            print(json.dumps(profile, ensure_ascii=False, indent=2))
        elif args.command == "topic":
            if args.topic_action == "add":
                statistics = json.loads(args.statistics) if args.statistics else None
                item = add_published_topic(args.brand, args.title, category=args.category, date=args.date,
                                           reference=args.reference, hook=args.hook, summary=args.summary,
                                           statistics=statistics)
                print(json.dumps(item, ensure_ascii=False, indent=2))
            else:
                print(json.dumps(list_published_topics(args.brand), ensure_ascii=False, indent=2))
        elif args.command == "website":
            result = create_website_capture(args.url, resolve_repo_path(args.project))
            print(result)
        elif args.command == "preview":
            path = preview_project(resolve_repo_path(args.project), args.engine, performance=args.performance)
            if path: print(f"Собранный предпросмотр: {path}")
        elif args.command == "browser":
            from fabric_core.engines import engines
            if args.browser_action == "check":
                result = engines()["hyperframes"].probe_browser()
                print(json.dumps(result, ensure_ascii=False, indent=2))
                if not result.get("available"):
                    return 1
            else:
                result = engines()["hyperframes"].ensure_browser()
                if result: print(result)
        elif args.command == "presets":
            catalog = load_presets()
            if args.preset_action == "list":
                print(json.dumps({key: {"label": item["label"], "description": item["description"]}
                                  for key, item in catalog.items()}, ensure_ascii=False, indent=2))
            elif args.preset_action == "show":
                print(json.dumps(get_preset(args.preset_id), ensure_ascii=False, indent=2))
            else:
                path = job_dir(args.job)
                job = read_job(path)
                preset = get_preset(args.preset_id)
                job["creative_preset"] = args.preset_id
                job["style"] = preset["legacy_style"]
                validate_job(job, path)
                atomic_json(path / "job.json", job)
                print(f"Пресет {args.preset_id} назначен задаче {args.job}; монтажный план создаётся командой fabric.py plan --job {args.job}.")
        if args.command == "create-job":
            path = job_dir(args.id, create=True)
            print(f"Создана задача: {path}\nЗаполните input/ и отредактируйте job.json.")
        elif args.command == "inspect": engine.inspect(args.job)
        elif args.command == "plan": engine.plan(args.job)
        elif args.command == "render":
            if args.project:
                project = resolve_repo_path(args.project)
                preview_output = project / ".fabric" / "preview" / "quick-preview.mp4" if args.quick_preview else None
                profile = "low" if args.quick_preview else args.performance
                path = run_project(project, args.engine, args.scene, output_override=preview_output, performance=profile)
                print(f"{'Предпросмотр' if args.quick_preview else 'Проверенный MP4'}: {path}")
            elif args.job:
                if args.engine in ("hyperframes", "hybrid"):
                    job_project = job_dir(args.job)
                    if not (job_project / "fabric.timeline.json").is_file():
                        raise ValueError(f"Для voiceover job {args.job} нет frame-based fabric.timeline.json. Старый job workflow не изменён; создайте таймлайн рядом с job.json и используйте относительные input/ assets.")
                    preview_output = job_project / ".fabric" / "preview" / "quick-preview.mp4" if args.quick_preview else None
                    profile = "low" if args.quick_preview else args.performance
                    path = run_project(job_project, args.engine, args.scene, output_override=preview_output, performance=profile)
                    print(f"{'Предпросмотр' if args.quick_preview else 'Проверенный MP4'}: {path}")
                else:
                    if args.quick_preview:
                        raise ValueError("--quick-preview для voiceover job пока работает только с job-проектом, содержащим fabric.timeline.json")
                    engine.render(args.job)
            else:
                raise ValueError("Для render укажите --job или --project")
        elif args.command == "status":
            path = job_dir(args.job); print((path / "status.json").read_text(encoding="utf-8"))
        elif args.command == "cancel":
            if args.project:
                project = resolve_repo_path(args.project)
                cancel_project_render(project)
                print(f"Рендер проекта остановлен: {project}")
            else:
                engine.cancel(args.job)
        elif args.command == "runner":
            from fabric_core import render_runner
            if args.runner_action == "submit":
                request = render_runner.submit(args.project, args.performance, args.quick_preview)
                print(json.dumps(request, ensure_ascii=False, indent=2))
            elif args.runner_action == "serve":
                render_runner.serve(poll_seconds=args.poll_seconds)
            elif args.runner_action == "status":
                print(json.dumps(render_runner.get_status(args.id), ensure_ascii=False, indent=2))
            elif args.runner_action == "cancel":
                print(json.dumps(render_runner.cancel(args.id), ensure_ascii=False, indent=2))
            elif args.runner_action == "resume":
                print(json.dumps(render_runner.resume(args.id), ensure_ascii=False, indent=2))
            elif args.runner_action == "logs":
                print(render_runner.log_text(args.id, args.tail), end="")
            elif args.runner_action == "result":
                print(render_runner.result_path(args.id))
        return 0
    except Exception as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
