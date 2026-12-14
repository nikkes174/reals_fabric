from __future__ import annotations

import copy
import json
import subprocess
import sys
import shutil
import tempfile
import unittest
from pathlib import Path

from fabric_core.timeline.models import scene_cache_key
from fabric_core.timeline.validation import validate_timeline
from fabric_core.engines.hybrid import HybridRenderer
from fabric_core.engines.hyperframes import HyperFramesEngine

ROOT = Path(__file__).resolve().parents[1]


class TimelineValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.project = Path(self.temp.name)
        (self.project / "scene.html").write_text("<html>scene</html>", encoding="utf-8")
        (self.project / "other.html").write_text("<html>other</html>", encoding="utf-8")
        (self.project / "audio.wav").write_bytes(b"audio")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def timeline(self) -> dict:
        return {
            "schema_version": 1,
            "engine": "auto",
            "mode": "motion",
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "scenes": [
                {"id": "intro", "composition": "scene.html", "duration_frames": 90},
                {"id": "main", "composition": "other.html", "duration_frames": 210},
            ],
        }

    def test_auto_engine_and_frame_offsets(self) -> None:
        data = validate_timeline(self.project, self.timeline())
        self.assertEqual([scene["engine"] for scene in data["scenes"]], ["hyperframes", "hyperframes"])
        self.assertEqual([scene["start_frame"] for scene in data["scenes"]], [0, 90])
        self.assertEqual(data["duration_frames"], 300)

    def test_overlay_requires_alpha_hyperframes(self) -> None:
        data = self.timeline()
        data["scenes"].append({"id": "tag", "engine": "hyperframes", "kind": "overlay",
                               "composition": "scene.html", "start_frame": 120, "duration_frames": 30})
        validated = validate_timeline(self.project, data)
        self.assertEqual(validated["scenes"][-1]["kind"], "overlay")

    def test_rejects_gaps_and_overlaps_in_full_screen_track(self) -> None:
        data = self.timeline()
        data["scenes"][1]["start_frame"] = 91
        with self.assertRaisesRegex(ValueError, "разрыв или наложение"):
            validate_timeline(self.project, data)

    def test_rejects_unsupported_fps(self) -> None:
        data = self.timeline()
        data["fps"] = 29.97
        with self.assertRaisesRegex(ValueError, "24, 25, 30, 50 или 60"):
            validate_timeline(self.project, data)

    def test_rejects_assets_outside_project(self) -> None:
        data = self.timeline()
        data["scenes"][0]["assets"] = ["../outside.png"]
        with self.assertRaisesRegex(ValueError, "выходит за пределы проекта"):
            validate_timeline(self.project, data)

    def test_rejects_duplicate_scene_ids(self) -> None:
        data = self.timeline()
        data["scenes"][1]["id"] = "intro"
        with self.assertRaisesRegex(ValueError, "повторный id"):
            validate_timeline(self.project, data)

    def test_audio_master_must_be_boolean(self) -> None:
        data = self.timeline()
        data["audio_master"] = "yes"
        with self.assertRaisesRegex(ValueError, "audio_master должен быть логическим"):
            validate_timeline(self.project, data)

    def test_managed_hyperframes_browser_is_detected(self) -> None:
        engine = HyperFramesEngine({})
        engine.install_dir = self.project / "runtime"
        executable = "chrome-headless-shell.exe" if sys.platform == "win32" else "chrome-headless-shell"
        browser = engine.install_dir / "cache" / "chrome" / "chrome-headless-shell" / "test" / executable
        browser.parent.mkdir(parents=True)
        browser.write_bytes(b"test")
        self.assertTrue(engine._managed_browser_installed())

    def test_cache_invalidation_is_per_scene(self) -> None:
        data = validate_timeline(self.project, self.timeline())
        first, second = data["scenes"]
        key_first = scene_cache_key(self.project, data, first, "hyperframes", "0.10.43")
        key_second = scene_cache_key(self.project, data, second, "hyperframes", "0.10.43")
        (self.project / "scene.html").write_text("<html>changed</html>", encoding="utf-8")
        self.assertNotEqual(key_first, scene_cache_key(self.project, data, first, "hyperframes", "0.10.43"))
        self.assertEqual(key_second, scene_cache_key(self.project, data, second, "hyperframes", "0.10.43"))

    def test_repository_motion_and_hybrid_examples_validate(self) -> None:
        for name, expected_frames in (("motion-demo", 300), ("hybrid-demo", 300), ("catalog-demo", 750)):
            path = ROOT / "examples" / "hyperframes" / name
            data = json.loads((path / "fabric.timeline.json").read_text(encoding="utf-8"))
            validated = validate_timeline(path, data)
            self.assertEqual(validated["duration_frames"], expected_frames)

    def test_catalog_demo_uses_official_registry_components(self) -> None:
        project = ROOT / "examples" / "hyperframes" / "catalog-demo"
        for component in ("chromatic-radial-split", "carousel-orbit-1", "data-chart"):
            composition = project / "compositions" / f"{component}.html"
            self.assertIn(f"hyperframes-registry-item: {component}", composition.read_text(encoding="utf-8"))
        self.assertTrue(json.loads((project / "hyperframes.lock.json").read_text(encoding="utf-8")))

    def test_legacy_job_cli_and_new_cli_parse(self) -> None:
        for command in ([sys.executable, str(ROOT / "fabric.py"), "--help"],
                        [sys.executable, str(ROOT / "fabric.py"), "render", "--help"],
                        [sys.executable, str(ROOT / "fabric.py"), "engines"]):
            result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("ffmpeg") or (ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").is_file(),
                         "FFmpeg is not installed")
    def test_local_source_timeline_renders_and_verifies(self) -> None:
        ffmpeg = shutil.which("ffmpeg") or str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe")
        project = self.project / "render-project"
        project.mkdir()
        for name, color in (("intro", "blue"), ("outro", "red")):
            result = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                     f"color=c={color}:s=160x288:r=30:d=0.5", "-an", "-c:v", "libx264", "-pix_fmt",
                                     "yuv420p", str(project / f"{name}.mp4")], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                "sine=frequency=440:duration=1", "-c:a", "pcm_s16le", str(project / "voice.wav")],
                               capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = {
            "schema_version": 1, "engine": "hybrid", "mode": "hybrid", "width": 160, "height": 288, "fps": 30,
            "duration_frames": 30,
            "scenes": [
                {"id": "intro", "engine": "source", "source": "intro.mp4", "duration_frames": 15},
                {"id": "outro", "engine": "source", "source": "outro.mp4", "duration_frames": 15},
            ],
            "audio_tracks": [{"source": "voice.wav", "volume": 0.2}],
            "audio_master": True,
            "output": "output/final.mp4",
        }
        (project / "fabric.timeline.json").write_text(json.dumps(manifest), encoding="utf-8")
        output = HybridRenderer(project).render()
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 1024)


if __name__ == "__main__":
    unittest.main()
