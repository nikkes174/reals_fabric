from __future__ import annotations

import copy
import json
import math
import os
import struct
import subprocess
import sys
import shutil
import tempfile
import unittest
import wave
from unittest.mock import Mock, patch
from pathlib import Path

from fabric_core.timeline.models import scene_cache_key
from fabric_core.timeline.validation import validate_timeline
from fabric_core.config import resolve_repo_path
from fabric_core.engines.hybrid import HybridRenderer, _audio_loudness, _decoded_alpha, _probe, _tool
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

    def test_timeline_accepts_declared_creative_preset_and_rejects_unknown(self) -> None:
        data = self.timeline()
        data["creative_preset"] = "interior_premium"
        self.assertEqual(validate_timeline(self.project, data)["creative_preset"], "interior_premium")
        data["creative_preset"] = "unreviewed_style"
        with self.assertRaisesRegex(ValueError, "Неизвестный пресет"):
            validate_timeline(self.project, data)

    def test_preset_enforces_transition_and_voice_priority_guardrails(self) -> None:
        data = self.timeline()
        data["creative_preset"] = "interior_premium"
        data["scenes"][1]["start_frame"] = 80
        data["transitions"] = [{"from_scene": "intro", "to_scene": "main", "type": "fade",
                                "duration_frames": 10}]
        data["duration_frames"] = 290
        self.assertEqual(validate_timeline(self.project, data)["duration_frames"], 290)

        data["scenes"][1]["start_frame"] = 79
        data["transitions"][0]["duration_frames"] = 11
        data["duration_frames"] = 289
        with self.assertRaisesRegex(ValueError, "лимит профиля interior_premium"):
            validate_timeline(self.project, data)

        audio_data = self.timeline()
        audio_data["creative_preset"] = "expert_reels"
        audio_data["audio_tracks"] = [{"source": "audio.wav", "role": "voice"},
                                      {"source": "audio.wav", "role": "music"}]
        audio_data["audio_ducking"] = {"enabled": False}
        with self.assertRaisesRegex(ValueError, "требует audio_ducking"):
            validate_timeline(self.project, audio_data)

    def test_preset_enforces_transition_categories_and_declared_camera_metrics(self) -> None:
        data = self.timeline()
        data["creative_preset"] = "interior_premium"
        data["scenes"][0]["creative_metrics"] = {"camera": {"max_zoom": 1.1, "photo": True, "spring": True}}
        with self.assertRaisesRegex(ValueError, "camera_max_zoom"):
            validate_timeline(self.project, data)

        data = self.timeline()
        data["creative_preset"] = "interior_premium"
        data["scenes"][1]["start_frame"] = 80
        data["transitions"] = [{"from_scene": "intro", "to_scene": "main", "type": "zoomin", "duration_frames": 10}]
        data["duration_frames"] = 290
        with self.assertRaisesRegex(ValueError, "категория 'zoom'"):
            validate_timeline(self.project, data)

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

    def test_stale_render_owner_cleans_only_project_temporaries(self) -> None:
        project = self.project / "stale-render-project"
        project.mkdir()
        (project / "scene.html").write_text("<html></html>", encoding="utf-8")
        manifest = {"schema_version": 1, "engine": "hyperframes", "mode": "motion", "width": 1080,
                    "height": 1920, "fps": 30, "scenes": [{"id": "main", "composition": "scene.html",
                                                                  "duration_frames": 30}]}
        (project / "fabric.timeline.json").write_text(json.dumps(manifest), encoding="utf-8")
        state = project / ".fabric" / "render-state.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"pid": 99999999, "project": str(project.resolve())}), encoding="utf-8")
        temporary = project / ".fabric" / "cache" / "scenes" / ".main.rendering.mp4.hf-transaction-test"
        temporary.mkdir(parents=True)
        (temporary / "partial.bin").write_bytes(b"partial")
        with self.assertRaisesRegex(ValueError, "Не найдены сцены"):
            HybridRenderer(project).render(selected=["missing"])
        self.assertFalse(state.exists())
        self.assertFalse(temporary.exists())

    def test_render_state_records_failure_then_resume_attempt(self) -> None:
        (self.project / "fabric.timeline.json").write_text(json.dumps(self.timeline()), encoding="utf-8")
        renderer = HybridRenderer(self.project)
        output = self.project / "output" / "final.mp4"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"mock render result")
        with patch.object(renderer, "_render_work", side_effect=[RuntimeError("simulated scene failure"), output]):
            with self.assertRaisesRegex(RuntimeError, "simulated scene failure"):
                renderer.render()
            renderer.render()

        state = json.loads((self.project / ".fabric" / "job-state.json").read_text(encoding="utf-8"))
        self.assertEqual([attempt["status"] for attempt in state["attempts"]], ["failed", "completed"])
        self.assertEqual(state["attempts"][0]["error"], "simulated scene failure")
        self.assertFalse((self.project / ".fabric" / "render-state.json").exists())

    def test_live_render_owner_lock_is_not_stolen(self) -> None:
        import psutil

        (self.project / "fabric.timeline.json").write_text(json.dumps(self.timeline()), encoding="utf-8")
        renderer = HybridRenderer(self.project)
        state_path = self.project / ".fabric" / "render-state.json"
        state_path.write_text(json.dumps({"pid": os.getpid(), "process_started_at": psutil.Process().create_time(),
                                          "project": str(self.project.resolve())}), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "уже запущен рендер"):
            renderer.render()
        self.assertTrue(state_path.is_file())

    def test_audio_master_must_be_boolean(self) -> None:
        data = self.timeline()
        data["audio_master"] = "yes"
        with self.assertRaisesRegex(ValueError, "audio_master должен быть логическим"):
            validate_timeline(self.project, data)

    def test_audio_ducking_requires_voice_and_music_roles(self) -> None:
        data = self.timeline()
        data["audio_tracks"] = [{"source": "audio.wav", "role": "music"}]
        data["audio_ducking"] = {"enabled": True}
        with self.assertRaisesRegex(ValueError, "role voice"):
            validate_timeline(self.project, data)

    def test_ffmpeg_ducking_audio_track_matrix(self) -> None:
        try:
            _tool("ffmpeg")
            _tool("ffprobe")
        except RuntimeError as exc:
            self.skipTest(str(exc))

        from PIL import Image

        Image.new("RGB", (64, 64), (48, 58, 68)).save(self.project / "base.png")
        sample_rate = 48_000
        samples = sample_rate
        for name, frequency in (("voice-a.wav", 220), ("voice-b.wav", 330),
                                ("music-a.wav", 110), ("music-b.wav", 165)):
            with wave.open(str(self.project / name), "wb") as audio_file:
                audio_file.setnchannels(1)
                audio_file.setsampwidth(2)
                audio_file.setframerate(sample_rate)
                payload = bytearray()
                for index in range(samples):
                    sample = int(5000 * math.sin(2 * math.pi * frequency * index / sample_rate))
                    payload.extend(struct.pack("<h", sample))
                audio_file.writeframes(payload)

        matrix = ((["voice-a.wav"], []), (["voice-a.wav"], ["music-a.wav"]),
                  (["voice-a.wav"], ["music-a.wav", "music-b.wav"]),
                  (["voice-a.wav", "voice-b.wav"], ["music-a.wav"]),
                  (["voice-a.wav", "voice-b.wav"], ["music-a.wav", "music-b.wav"]))
        for case, (voices, music) in enumerate(matrix, start=1):
            with self.subTest(voices=len(voices), music=len(music)):
                manifest = {
                    "schema_version": 1, "engine": "auto", "width": 64, "height": 64, "fps": 30,
                    "scenes": [{"id": "base", "engine": "source", "source": "base.png", "duration_frames": 30}],
                    "audio_tracks": ([{"source": name, "role": "voice"} for name in voices] +
                                     [{"source": name, "role": "music"} for name in music]),
                    "audio_ducking": {"enabled": True},
                }
                (self.project / "fabric.timeline.json").write_text(json.dumps(manifest), encoding="utf-8")
                renderer = HybridRenderer(self.project)
                output = self.project / "output" / f"mix-{case}.mp4"
                output.parent.mkdir(parents=True, exist_ok=True)
                renderer._assemble({"base": self.project / "base.png"}, output)
                streams = _probe(output)["streams"]
                self.assertTrue(any(stream.get("codec_type") == "audio" for stream in streams))
                self.assertIsInstance(output.stat().st_size, int)
                quality = _audio_loudness(output)
                self.assertIn(quality["status"], {"passed", "review"})
                self.assertIsInstance(quality["integrated_lufs"], float)
                self.assertIsInstance(quality["true_peak_dbfs"], float)

    def test_managed_hyperframes_browser_is_detected(self) -> None:
        engine = HyperFramesEngine({})
        engine.install_dir = self.project / "runtime"
        executable = "chrome-headless-shell.exe" if sys.platform == "win32" else "chrome-headless-shell"
        browser = engine.install_dir / "cache" / "chrome" / "chrome-headless-shell" / "test" / executable
        browser.parent.mkdir(parents=True)
        browser.write_bytes(b"test")
        self.assertTrue(engine._managed_browser_installed())

    def test_relative_cli_paths_resolve_from_repository_root(self) -> None:
        expected = (ROOT / "workspace" / "jobs" / "sample").resolve()
        self.assertEqual(resolve_repo_path("workspace/jobs/sample"), expected)
        self.assertEqual(resolve_repo_path(str(expected)), expected)

    def test_staged_browser_probe_is_cached_by_fingerprint(self) -> None:
        browser = self.project / ("chrome.exe" if sys.platform == "win32" else "chrome")
        browser.write_bytes(b"test")
        engine = HyperFramesEngine({})
        health: dict = {}
        webgl = {"available": True, "webgl_available": True, "hardware_acceleration": True,
                 "renderer": "ANGLE hardware"}
        capture = {"success": True, "gpu_mode": "hardware", "alpha": True, "animated": True}
        with patch.object(engine, "_configured_browser", return_value=browser), \
                patch.object(engine, "_browser_fingerprint", return_value="test-fingerprint"), \
                patch.object(engine, "_load_health", side_effect=lambda: health.copy()), \
                patch.object(engine, "_save_health", side_effect=lambda value: health.update(value)), \
                patch.object(engine, "_diagnostic_webgl", return_value=webgl) as webgl_probe, \
                patch.object(engine, "_diagnostic_capture", return_value=capture) as capture_probe:
            result = engine.probe_browser(force=True)
            cached = engine.probe_browser(force=False)
        self.assertTrue(result["available"])
        self.assertTrue(result["launch"]["success"])
        self.assertTrue(result["hardware_acceleration"])
        self.assertTrue(result["alpha"])
        self.assertTrue(cached["cached"])
        webgl_probe.assert_called_once()
        capture_probe.assert_called_once()

    def test_webgl_probe_uses_an_isolated_user_data_dir(self) -> None:
        browser = self.project / ("chrome.exe" if sys.platform == "win32" else "chrome")
        browser.write_bytes(b"test")
        profile_root = self.project / "private-profile-root"
        profile_root.mkdir()
        engine = HyperFramesEngine({})
        fake = {"returncode": 0, "stdout": '<html data-webgl="true" data-renderer="ANGLE D3D11"></html>'}
        with patch.object(engine, "_run_browser_probe", return_value=fake) as launch:
            result = engine._diagnostic_webgl(browser, profile_root, 5)
        command = launch.call_args.args[0]
        profile = next(value for value in command if value.startswith("--user-data-dir="))
        self.assertTrue(profile.split("=", 1)[1].startswith(str(profile_root)))
        self.assertTrue(result["webgl_available"])

    def test_browser_fingerprint_changes_when_hyperframes_dependencies_change(self) -> None:
        runtime = self.project / "runtime"
        browser = self.project / ("chrome.exe" if sys.platform == "win32" else "chrome")
        browser.write_bytes(b"browser")
        entry = runtime / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs"
        entry.parent.mkdir(parents=True)
        entry.write_text("entry", encoding="utf-8")
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "package.json").write_text('{"dependencies":{"hyperframes":"0.10.43"}}', encoding="utf-8")
        lock = runtime / "package-lock.json"
        lock.write_text('{"lockfileVersion":3,"dependencies":{"puppeteer-core":"1"}}', encoding="utf-8")
        engine = HyperFramesEngine({})
        engine.install_dir = runtime
        with patch("fabric_core.engines.hyperframes.subprocess.run", return_value=subprocess.CompletedProcess(
                ["chrome", "--version"], 0, "Google Chrome 130.0", "")):
            first = engine._browser_fingerprint(browser)
            lock.write_text('{"lockfileVersion":3,"dependencies":{"puppeteer-core":"2"}}', encoding="utf-8")
            second = engine._browser_fingerprint(browser)
        self.assertNotEqual(first, second)

    def test_cache_invalidation_is_per_scene(self) -> None:
        data = validate_timeline(self.project, self.timeline())
        first, second = data["scenes"]
        key_first = scene_cache_key(self.project, data, first, "hyperframes", "0.10.43")
        key_second = scene_cache_key(self.project, data, second, "hyperframes", "0.10.43")
        (self.project / "scene.html").write_text("<html>changed</html>", encoding="utf-8")
        self.assertNotEqual(key_first, scene_cache_key(self.project, data, first, "hyperframes", "0.10.43"))
        self.assertEqual(key_second, scene_cache_key(self.project, data, second, "hyperframes", "0.10.43"))

    def test_cache_hashes_recursive_html_css_and_js_dependencies(self) -> None:
        (self.project / "scripts").mkdir()
        (self.project / "styles").mkdir()
        (self.project / "scripts" / "motion.js").write_text("import '../styles/scene.css';", encoding="utf-8")
        (self.project / "styles" / "scene.css").write_text(".x { color: red; }", encoding="utf-8")
        (self.project / "scene.html").write_text('<script src="scripts/motion.js"></script>', encoding="utf-8")
        data = validate_timeline(self.project, self.timeline())
        first, second = data["scenes"]
        key = scene_cache_key(self.project, data, first, "hyperframes", "0.10.43")
        (self.project / "styles" / "scene.css").write_text(".x { color: blue; }", encoding="utf-8")
        self.assertNotEqual(key, scene_cache_key(self.project, data, first, "hyperframes", "0.10.43"))
        other_key = scene_cache_key(self.project, data, second, "hyperframes", "0.10.43")
        self.assertEqual(other_key, scene_cache_key(self.project, data, second, "hyperframes", "0.10.43"))

    def test_remotion_cache_hashes_selected_import_graph_without_sibling_scenes(self) -> None:
        remotion = self.project / "remotion"
        source = remotion / "src"
        (source / "styles").mkdir(parents=True)
        (source / "index.ts").write_text('import { registerRoot } from "remotion"; import { Root } from "./Root";', encoding="utf-8")
        (source / "Root.tsx").write_text('import First from "./First"; import Second from "./Second";\n'
            '<Composition id="FirstScene" component={First} /><Composition id="SecondScene" component={Second} />', encoding="utf-8")
        (source / "First.tsx").write_text('import "./styles/common.css"; import {staticFile} from "remotion"; const img=staticFile("still.png");', encoding="utf-8")
        (source / "Second.tsx").write_text("export const other = 1;", encoding="utf-8")
        (source / "styles" / "common.css").write_text(".title { color: red; }", encoding="utf-8")
        (remotion / "public").mkdir()
        (remotion / "public" / "still.png").write_bytes(b"still")
        (remotion / "package.json").write_text('{"dependencies":{"remotion":"4.0.0"}}', encoding="utf-8")
        (remotion / "package-lock.json").write_text('{"lockfileVersion":3}', encoding="utf-8")
        data = validate_timeline(self.project, self.timeline())
        scene = {"id": "remotion", "kind": "video", "engine": "remotion", "composition_id": "FirstScene",
                 "duration_frames": 90}
        key = scene_cache_key(self.project, data, scene, "remotion", "4.0.0", remotion_root=remotion)
        (source / "Second.tsx").write_text("export const other = 2;", encoding="utf-8")
        self.assertEqual(key, scene_cache_key(self.project, data, scene, "remotion", "4.0.0", remotion_root=remotion))
        (source / "styles" / "common.css").write_text(".title { color: blue; }", encoding="utf-8")
        self.assertNotEqual(key, scene_cache_key(self.project, data, scene, "remotion", "4.0.0", remotion_root=remotion))

    def test_transition_overlap_is_explicit_and_keeps_declared_frame_duration(self) -> None:
        data = self.timeline()
        data["scenes"] = [
            {"id": "intro", "engine": "source", "source": "intro.mp4", "duration_frames": 90},
            {"id": "main", "engine": "source", "source": "other.mp4", "start_frame": 75, "duration_frames": 210},
        ]
        data["transitions"] = [{"from_scene": "intro", "to_scene": "main", "type": "fade", "duration_frames": 15}]
        # The media paths are validated only for real source scenes; use HTML scenes in this schema unit test.
        data["scenes"][0] = {"id": "intro", "composition": "scene.html", "duration_frames": 90}
        data["scenes"][1] = {"id": "main", "composition": "other.html", "start_frame": 75, "duration_frames": 210}
        data["duration_frames"] = 285
        validated = validate_timeline(self.project, data)
        self.assertEqual(validated["duration_frames"], 285)
        invalid = copy.deepcopy(data)
        invalid["scenes"][1]["start_frame"] = 76
        with self.assertRaisesRegex(ValueError, "стыку/переходу"):
            validate_timeline(self.project, invalid)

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
                        [sys.executable, str(ROOT / "fabric.py"), "engines"],
                        [sys.executable, str(ROOT / "fabric.py"), "presets", "list"]):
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
        quality_path = project / ".fabric" / "quality-report.json"
        self.assertTrue(quality_path.is_file())
        quality = json.loads(quality_path.read_text(encoding="utf-8"))
        self.assertEqual(quality["technical_status"], "passed")
        self.assertEqual(quality["visual_review_status"], "pending_visual_inspection")
        self.assertTrue(Path(quality["contact_sheet"]).is_file())

    @unittest.skipUnless(shutil.which("ffmpeg") or (ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").is_file(),
                         "FFmpeg is not installed")
    def test_explicit_xfade_preserves_the_declared_project_duration(self) -> None:
        ffmpeg = shutil.which("ffmpeg") or str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe")
        project = self.project / "transition-project"
        project.mkdir()
        for name, color in (("first", "blue"), ("second", "red")):
            result = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                     f"color=c={color}:s=160x288:r=30:d=1", "-an", "-c:v", "libx264", "-pix_fmt",
                                     "yuv420p", str(project / f"{name}.mp4")], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        manifest = {"schema_version": 1, "engine": "hybrid", "mode": "hybrid", "width": 160, "height": 288,
                    "fps": 30, "duration_frames": 54,
                    "scenes": [{"id": "first", "engine": "source", "source": "first.mp4", "duration_frames": 30},
                               {"id": "second", "engine": "source", "source": "second.mp4", "start_frame": 24,
                                "duration_frames": 30}],
                    "transitions": [{"from_scene": "first", "to_scene": "second", "type": "fade", "duration_frames": 6}],
                    "output": "output/final.mp4"}
        (project / "fabric.timeline.json").write_text(json.dumps(manifest), encoding="utf-8")
        output = HybridRenderer(project).render()
        probe = subprocess.run([str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffprobe.exe") if sys.platform == "win32" else "ffprobe",
                               "-v", "error", "-show_entries", "format=duration", "-of", "json", str(output)],
                              capture_output=True, text=True)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertAlmostEqual(float(json.loads(probe.stdout)["format"]["duration"]), 1.8, delta=0.04)

    @unittest.skipUnless(shutil.which("ffmpeg") or (ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").is_file(),
                         "FFmpeg is not installed")
    def test_decoded_alpha_and_overlay_composite_pixels(self) -> None:
        ffmpeg = shutil.which("ffmpeg") or str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe")
        project = self.project / "alpha-project"
        project.mkdir()
        background = project / "background.mp4"
        result = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                 "color=c=red:s=160x288:r=30:d=2", "-an", "-c:v", "libx264", "-pix_fmt",
                                 "yuv420p", str(background)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        overlay = project / "overlay.webm"
        alpha_graph = "color=c=black:s=160x288:r=30:d=1,format=rgba,geq=r='0':g='0':b='255':a='if(lte(X,79),128,0)',format=yuva420p"
        result = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", alpha_graph,
                                 "-an", "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-auto-alt-ref", "0",
                                 "-lossless", "1", str(overlay)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(_decoded_alpha(overlay), "decoded overlay must contain both transparent and visible pixels")

        (project / "overlay.html").write_text("<html></html>", encoding="utf-8")
        manifest = {"schema_version": 1, "engine": "hybrid", "mode": "hybrid", "width": 160, "height": 288,
                    "fps": 30, "duration_frames": 60,
                    "scenes": [{"id": "base", "engine": "source", "source": "background.mp4", "duration_frames": 60},
                               {"id": "logo", "engine": "hyperframes", "kind": "overlay", "composition": "overlay.html",
                                "start_frame": 15, "duration_frames": 30}], "output": "output/final.mp4"}
        (project / "fabric.timeline.json").write_text(json.dumps(manifest), encoding="utf-8")
        renderer = HybridRenderer(project)
        self.assertTrue(renderer._valid_cached_scene(overlay, renderer.timeline["scenes"][1]))
        output = project / "composited.mp4"
        renderer._assemble({"base": background, "logo": overlay}, output)
        renderer._verify_output(output)

        def pixel(path: Path, x: int, y: int) -> tuple[int, int, int]:
            decoded = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", "1.0", "-i", str(path),
                                      "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                                     capture_output=True)
            self.assertEqual(decoded.returncode, 0, decoded.stderr.decode("utf-8", "replace"))
            offset = (y * 160 + x) * 3
            return tuple(decoded.stdout[offset:offset + 3])

        before = pixel(background, 16, 80)
        blended = pixel(output, 16, 80)
        transparent = pixel(output, 120, 80)
        self.assertGreater(sum(abs(a - b) for a, b in zip(before, blended)), 80)
        self.assertLess(sum(abs(a - b) for a, b in zip(before, transparent)), 45)

    @unittest.skipUnless(shutil.which("ffmpeg") or (ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").is_file(),
                         "FFmpeg is not installed")
    def test_sparse_45_second_alpha_overlay_passes_validation(self) -> None:
        ffmpeg = shutil.which("ffmpeg") or str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe")
        project = self.project / "sparse-alpha-project"
        project.mkdir()
        (project / "base.mp4").write_bytes(b"placeholder; source duration is not probed during validation")
        (project / "overlay.html").write_text(
            '<div class="clip" id="first" data-start="5.000" data-duration="0.200" data-track-index="0"></div>'
            '<div class="clip" id="second" data-start="30.000" data-duration="0.200" data-track-index="0"></div>',
            encoding="utf-8")
        timeline = {"schema_version": 1, "engine": "hybrid", "mode": "hybrid", "width": 160, "height": 288,
                    "fps": 30, "duration_frames": 1350,
                    "scenes": [{"id": "base", "engine": "source", "source": "base.mp4", "duration_frames": 1350},
                               {"id": "sparse-icons", "engine": "hyperframes", "kind": "overlay",
                                "composition": "overlay.html", "start_frame": 0, "duration_frames": 1350}],
                    "output": "output/final.mp4"}
        (project / "fabric.timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        overlay = project / "sparse.webm"
        encoded = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        for color, duration, rgba in (("black", "5", "r=0:g=0:b=0:a=0"),
                                      ("red", "0.2", "r=255:g=0:b=0:a=255"),
                                      ("black", "24.8", "r=0:g=0:b=0:a=0"),
                                      ("green", "0.2", "r=0:g=255:b=0:a=255"),
                                      ("black", "14.8", "r=0:g=0:b=0:a=0")):
            source = f"color=c={color}:s=160x288:r=30:d={duration},format=rgba,geq={rgba}"
            encoded += ["-f", "lavfi", "-i", source]
        graph = ("[0:v]format=rgba[a];[1:v]format=rgba[b];[2:v]format=rgba[c];"
                 "[3:v]format=rgba[d];[4:v]format=rgba[e];"
                 "[a][b][c][d][e]concat=n=5:v=1:a=0,format=yuva420p")
        encoded += ["-filter_complex", graph, "-an", "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
                    "-auto-alt-ref", "0", "-lossless", "1", str(overlay)]
        encoded = subprocess.run(encoded, capture_output=True, text=True)
        self.assertEqual(encoded.returncode, 0, encoded.stderr)

        renderer = HybridRenderer(project)
        overlay_scene = renderer.timeline["scenes"][1]
        event_times = renderer._scene_event_times(overlay_scene, [])
        self.assertEqual(event_times, [5.0, 30.0])
        self.assertTrue(_decoded_alpha(overlay), "full-track alpha scan must find brief events between transparent frames")
        self.assertTrue(renderer._valid_cached_scene(overlay, overlay_scene, event_times),
                        "visible events in a 45-second transparent track must not be missed by endpoint sampling")

    @unittest.skipUnless(shutil.which("ffmpeg") or (ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").is_file(),
                         "FFmpeg is not installed")
    def test_fully_opaque_webm_is_rejected_as_missing_transparency(self) -> None:
        ffmpeg = shutil.which("ffmpeg") or str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe")
        project = self.project / "opaque-overlay-project"
        project.mkdir()
        (project / "base.mp4").write_bytes(b"placeholder; source duration is not probed during validation")
        (project / "overlay.html").write_text("<html></html>", encoding="utf-8")
        timeline = {"schema_version": 1, "engine": "hybrid", "mode": "hybrid", "width": 160, "height": 288,
                    "fps": 30, "duration_frames": 1350,
                    "scenes": [{"id": "base", "engine": "source", "source": "base.mp4", "duration_frames": 1350},
                               {"id": "opaque-icons", "engine": "hyperframes", "kind": "overlay",
                                "composition": "overlay.html", "start_frame": 0, "duration_frames": 1350}],
                    "output": "output/final.mp4"}
        (project / "fabric.timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        opaque = project / "opaque.webm"
        encoded = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                  "color=c=red:s=160x288:r=30:d=45", "-an", "-c:v", "libvpx-vp9", "-pix_fmt",
                                  "yuv420p", str(opaque)], capture_output=True, text=True)
        self.assertEqual(encoded.returncode, 0, encoded.stderr)

        renderer = HybridRenderer(project)
        validation = renderer._inspect_cached_scene(opaque, renderer.timeline["scenes"][1])
        self.assertFalse(validation["valid"])
        self.assertEqual(validation["reason_code"], "transparency")
        self.assertIn("прозрачность отсутствует", validation["reason"])
        self.assertIn("stdout", validation["ffprobe"], "the FFprobe output must be retained in diagnostics")
        failed = renderer._preserve_failed_scene(opaque, renderer.timeline["scenes"][1], validation)
        self.assertIsNotNone(failed)
        self.assertFalse(opaque.exists(), "rejected artifacts must be moved out of the render cache")
        self.assertTrue(failed.is_file())
        report = json.loads(failed.with_name(failed.name + ".diagnostic.json").read_text(encoding="utf-8"))
        self.assertEqual(report["reason_code"], "transparency")
        self.assertIn("streams", report["ffprobe"]["stdout"])

    def test_cached_scene_diagnostics_separate_duration_resolution_fps_and_video_track(self) -> None:
        project = self.project / "diagnostic-project"
        project.mkdir()
        (project / "base.mp4").write_bytes(b"placeholder")
        (project / "overlay.html").write_text("<html></html>", encoding="utf-8")
        timeline = {"schema_version": 1, "engine": "hybrid", "mode": "hybrid", "width": 160, "height": 288,
                    "fps": 30, "duration_frames": 30,
                    "scenes": [{"id": "base", "engine": "source", "source": "base.mp4", "duration_frames": 30},
                               {"id": "icons", "engine": "hyperframes", "kind": "overlay",
                                "composition": "overlay.html", "start_frame": 0, "duration_frames": 30}],
                    "output": "output/final.mp4"}
        (project / "fabric.timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        artifact = project / "candidate.webm"
        artifact.write_bytes(b"x" * 1024)
        renderer = HybridRenderer(project)
        scene = renderer.timeline["scenes"][1]
        stream = {"codec_type": "video", "width": 160, "height": 288, "avg_frame_rate": "30/1",
                  "duration": "1.000000"}

        cases = (
            ({"streams": [{**stream, "duration": "0.500000"}], "format": {"duration": "0.500000"}},
             "duration", "0.500000"),
            ({"streams": [{**stream, "width": 320}], "format": {"duration": "1.000000"}},
             "resolution", "320"),
            ({"streams": [{**stream, "avg_frame_rate": "25/1"}], "format": {"duration": "1.000000"}},
             "fps", "25.000000"),
            ({"streams": [{"codec_type": "audio"}], "format": {"duration": "1.000000"}},
             "no_video", "Видеодорожка отсутствует"),
        )
        for media, reason_code, actual_value in cases:
            with self.subTest(reason_code=reason_code):
                probe = {"returncode": 0, "stdout": json.dumps(media), "stderr": ""}
                with patch("fabric_core.engines.hybrid._probe_details", return_value=(media, probe)):
                    validation = renderer._inspect_cached_scene(artifact, scene)
                self.assertFalse(validation["valid"])
                self.assertEqual(validation["reason_code"], reason_code)
                self.assertIn(actual_value, validation["reason"])

    @unittest.skipUnless(shutil.which("ffmpeg") or (ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").is_file(),
                         "FFmpeg is not installed")
    def test_audio_track_offsets_are_sample_delays_in_final_pcm(self) -> None:
        ffmpeg = shutil.which("ffmpeg") or str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe")
        project = self.project / "audio-sync-project"
        project.mkdir()
        base = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                               "color=c=blue:s=160x288:r=30:d=5", "-an", "-c:v", "libx264", "-pix_fmt",
                               "yuv420p", str(project / "base.mp4")], capture_output=True, text=True)
        self.assertEqual(base.returncode, 0, base.stderr)

        tracks = []
        tones = ((440, 32_000, 0), (880, 44_100, 60), (1320, 48_000, 90))
        for index, (frequency, sample_rate, start_frame) in enumerate(tones):
            name = f"tone-{index}.wav"
            result = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                     f"sine=frequency={frequency}:sample_rate={sample_rate}:duration=5",
                                     "-c:a", "pcm_s16le", str(project / name)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            track = {"source": name, "volume": 1.0, "role": "other"}
            if index == 2:
                track["start_event"] = "third-tone-start"
            else:
                track["start_frame"] = start_frame
            tracks.append(track)

        manifest = {
            "schema_version": 1, "engine": "hybrid", "mode": "hybrid", "width": 160, "height": 288, "fps": 30,
            "duration_frames": 150,
            "scenes": [{"id": "base", "engine": "source", "source": "base.mp4", "duration_frames": 150}],
            "events": [{"id": "third-tone-start", "anchor": {"type": "frame", "frame": 90}}],
            "audio_tracks": tracks,
            "output": "output/final.mp4",
        }
        (project / "fabric.timeline.json").write_text(json.dumps(manifest), encoding="utf-8")
        output = HybridRenderer(project).render()
        decoded = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(output), "-map", "0:a:0",
                                  "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"],
                                 capture_output=True)
        self.assertEqual(decoded.returncode, 0, decoded.stderr.decode("utf-8", "replace"))
        sample_count = len(decoded.stdout) // 2
        samples = struct.unpack("<" + "h" * sample_count, decoded.stdout[:sample_count * 2])

        def amplitude(frequency: int, start: float, duration: float = 0.08) -> float:
            begin = round(start * 48_000)
            count = round(duration * 48_000)
            chunk = samples[begin:begin + count]
            omega = 2.0 * math.pi * frequency / 48_000
            coefficient = 2.0 * math.cos(omega)
            previous = previous2 = 0.0
            for sample in chunk:
                current = sample + coefficient * previous - previous2
                previous2, previous = previous, current
            power = previous * previous + previous2 * previous2 - coefficient * previous * previous2
            return 2.0 * math.sqrt(max(0.0, power)) / max(1, len(chunk)) / 32768.0

        self.assertGreater(amplitude(440, 0.2), 0.04)
        self.assertLess(amplitude(880, 1.70), 0.02)
        self.assertGreater(amplitude(880, 2.10), 0.04)
        self.assertLess(amplitude(1320, 2.70), 0.02)
        self.assertGreater(amplitude(1320, 3.10), 0.04)


if __name__ == "__main__":
    unittest.main()
