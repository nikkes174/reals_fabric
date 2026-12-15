from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fabric_core import render_runner


class RenderRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "workspace" / "jobs" / "sample"
        self.project.mkdir(parents=True)
        (self.project / "still.png").write_bytes(b"image")
        manifest = {"schema_version": 1, "engine": "auto", "mode": "motion", "width": 64, "height": 64,
                    "fps": 30, "scenes": [{"id": "shot", "engine": "source", "source": "still.png",
                                              "duration_frames": 30}], "output": "output/final.mp4"}
        (self.project / "fabric.timeline.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.runner_root = self.root / "runtime" / "runner"
        self.patch = patch.multiple(render_runner, ROOT=self.root, RUNNER_ROOT=self.runner_root,
                                    QUEUE=self.runner_root / "queue", STATE=self.runner_root / "state",
                                    LOGS=self.runner_root / "logs")
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.temp.cleanup)

    def test_submission_accepts_only_validated_fixed_render_fields(self) -> None:
        with patch.object(render_runner, "_start_installed_task"):
            state = render_runner.submit("workspace/jobs/sample", "low")
        request_path = render_runner.QUEUE / f"{state['id']}.json"
        request = json.loads(request_path.read_text(encoding="utf-8"))
        self.assertEqual(request["project"], "workspace/jobs/sample")
        self.assertEqual(request["performance"], "low")
        self.assertNotIn("command", request)
        self.assertEqual(render_runner._valid_request(request_path)[0]["id"], state["id"])

        request["command"] = "cmd.exe /c arbitrary"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "неподдерживаемые параметры"):
            render_runner._valid_request(request_path)

    def test_runner_rejects_paths_outside_workspace_and_examples(self) -> None:
        outside = self.root / "private" / "project"
        outside.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "workspace/ или examples/"):
            render_runner.submit(str(outside), "balanced")

    def test_submission_removes_queued_state_when_user_runner_cannot_start(self) -> None:
        with patch.object(render_runner, "_start_installed_task", side_effect=RuntimeError("not installed")):
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                render_runner.submit("workspace/jobs/sample")
        self.assertEqual(list(render_runner.QUEUE.glob("*.json")), [])
        self.assertEqual(list(render_runner.STATE.glob("*.json")), [])

    def test_cancel_resume_logs_and_result_statuses(self) -> None:
        with patch.object(render_runner, "_start_installed_task"):
            first = render_runner.submit("workspace/jobs/sample")
        cancelled = render_runner.cancel(first["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with patch.object(render_runner, "_start_installed_task"):
            resumed = render_runner.resume(first["id"])
        self.assertNotEqual(resumed["id"], first["id"])
        self.assertEqual(resumed["resumed_from"], first["id"])
        with self.assertRaisesRegex(RuntimeError, "пока недоступен"):
            render_runner.result_path(resumed["id"])

        log = render_runner.LOGS / f"{resumed['id']}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("one\ntwo\nthree\n", encoding="utf-8")
        self.assertEqual(render_runner.log_text(resumed["id"], 2), "two\nthree\n")


if __name__ == "__main__":
    unittest.main()
