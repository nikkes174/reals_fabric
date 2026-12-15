from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fabric_core.engines.hyperframes import HyperFramesEngine, _OwnedChildTracker

ROOT = Path(__file__).resolve().parents[1]


class HyperFramesStabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.project = Path(self.temp.name)
        self.runtime = self.project / "runtime"
        self.engine = HyperFramesEngine({})
        self.engine.install_dir = self.runtime

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _scene(self, compatible: bool = False) -> dict:
        (self.project / "scene.html").write_text(
            '<html><head></head><body><div id="root" data-width="64" data-height="64" '
            'data-duration="1" data-fps="24"></div></body></html>', encoding="utf-8")
        return {"id": "scene", "kind": "overlay", "composition": "scene.html",
                "software_gpu_compatible": compatible}

    def _options(self) -> dict:
        return {"fps": 24, "width": 64, "height": 64, "duration_frames": 24,
                "performance": "balanced", "timeout": 1}

    def test_transient_classifier_retries_browser_crash_but_not_bad_javascript(self) -> None:
        self.assertTrue(self.engine.is_transient_browser_error("Target closed while capturing frame"))
        self.assertTrue(self.engine.is_transient_browser_error("HyperFrames timeout after 20 seconds"))
        self.assertFalse(self.engine.is_transient_browser_error("SyntaxError: Unexpected token"))
        self.assertFalse(self.engine.is_transient_browser_error("FFmpeg alpha validation failed"))

    def test_retry_logs_attempts_and_does_not_retry_deterministic_errors(self) -> None:
        scene = self._scene()
        output = self.project / "scene.webm"
        self.engine.ensure_browser_ready = Mock(return_value={"passed": True, "last_good": {"workers": 2}})
        self.engine.command = lambda *args: list(args)
        calls = 0

        def render(args, cwd, **kwargs):
            nonlocal calls
            calls += 1
            target = Path(args[args.index("--output") + 1])
            target.write_bytes(b"v" * 600)
            if calls == 1:
                raise RuntimeError("Target closed during GPU capture")
            return subprocess.CompletedProcess(args, 0, "", "")

        self.engine._run = render
        self.engine.render_scene(self.project, scene, output, **self._options())
        self.assertEqual(calls, 2)
        self.assertTrue(output.is_file())
        entries = [json.loads(line) for line in (self.project / ".fabric" / "hyperframes-attempts.jsonl").read_text().splitlines()]
        self.assertEqual([item["status"] for item in entries], ["failed", "succeeded"])
        self.assertTrue((self.project / ".fabric" / "failed-scenes").is_dir())

        calls = 0
        output.unlink()

        def deterministic(args, cwd, **kwargs):
            nonlocal calls
            calls += 1
            raise RuntimeError("SyntaxError: invalid user composition")

        self.engine._run = deterministic
        with self.assertRaisesRegex(RuntimeError, "SyntaxError"):
            self.engine.render_scene(self.project, scene, output, **self._options())
        self.assertEqual(calls, 1)

    def test_software_gpu_fallback_requires_explicit_scene_compatibility(self) -> None:
        scene = self._scene(compatible=True)
        output = self.project / "scene.webm"
        self.engine.ensure_browser_ready = Mock(return_value={"passed": True, "last_good": {"workers": 2}})
        self.engine.command = lambda *args: list(args)
        calls: list[list[str]] = []

        def render(args, cwd, **kwargs):
            calls.append(args)
            if len(calls) < 3:
                raise RuntimeError("Browser disconnected during capture")
            Path(args[args.index("--output") + 1]).write_bytes(b"v" * 600)
            return subprocess.CompletedProcess(args, 0, "", "")

        self.engine._run = render
        self.engine.render_scene(self.project, scene, output, **self._options())
        self.assertEqual(len(calls), 3)
        self.assertIn("--no-browser-gpu", calls[2])
        self.assertIn("--workers=1", calls[2])

    def test_streaming_watchdog_does_not_wait_for_stdout(self) -> None:
        released = threading.Event()

        class BlockingPipe:
            def __iter__(self):
                released.wait(5)
                return iter(())

        class FakeProcess:
            pid = 123456
            returncode = None
            stdout = BlockingPipe()

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired(["node", "hyperframes"], timeout)

            def poll(self):
                return None

        fake = FakeProcess()
        tracker = Mock()
        tracker.start = Mock()
        tracker.close = Mock()
        self.engine._configured_browser = Mock(return_value=None)
        with patch("fabric_core.engines.hyperframes.subprocess.Popen", return_value=fake), \
             patch("fabric_core.engines.hyperframes._OwnedChildTracker", return_value=tracker), \
             patch.object(self.engine, "_stop_owned_process_tree", side_effect=lambda proc: released.set()):
            start = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "таймаут"):
                self.engine._run(["node", "cli.mjs", "render"], ROOT, timeout=0.01, stream=True)
            self.assertLess(time.monotonic() - start, 2.0)
        released.set()

    def test_owned_child_tracker_terminates_only_hyperframes_descendants(self) -> None:
        try:
            import psutil
        except ImportError:
            self.skipTest("psutil is required by the process manager")
        parent_code = ("import subprocess,sys,time; child=subprocess.Popen([sys.executable,'-c',"
                       "'import time; time.sleep(60)']); print(child.pid, flush=True); time.sleep(.4)")
        parent = subprocess.Popen([sys.executable, "-c", parent_code], stdout=subprocess.PIPE, text=True)
        tracker = _OwnedChildTracker(parent.pid)
        tracker.start()
        child_pid = int(parent.stdout.readline().strip())
        parent.wait(timeout=5)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not tracker.children:
            time.sleep(.02)
        self.assertIn(child_pid, tracker.children)
        tracker.close()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and psutil.pid_exists(child_pid):
            time.sleep(.05)
        self.assertFalse(psutil.pid_exists(child_pid))


if __name__ == "__main__":
    unittest.main()
