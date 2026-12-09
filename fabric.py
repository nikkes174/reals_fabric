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


def main() -> int:
    parser = argparse.ArgumentParser(description="Локальная фабрика вертикальных видео на движке IT Reelsmaker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    create = sub.add_parser("create-job"); create.add_argument("--id", required=True)
    for command in ("inspect", "plan", "render", "status", "cancel"):
        p = sub.add_parser(command); p.add_argument("--job", required=True)
    args = parser.parse_args()
    try:
        if args.command == "doctor": return engine.doctor()
        if args.command == "create-job":
            path = job_dir(args.id, create=True)
            print(f"Создана задача: {path}\nЗаполните input/ и отредактируйте job.json.")
        elif args.command == "inspect": engine.inspect(args.job)
        elif args.command == "plan": engine.plan(args.job)
        elif args.command == "render": engine.render(args.job)
        elif args.command == "status":
            path = job_dir(args.job); print((path / "status.json").read_text(encoding="utf-8"))
        elif args.command == "cancel": engine.cancel(args.job)
        return 0
    except Exception as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
