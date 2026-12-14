from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fabric_core.config import ROOT, load_config
from fabric_core.engines.base import EngineStatus
from fabric_core.references.analyzer import analyze_reference


class ReferencePackageTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") or (ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").is_file(),
                         "FFmpeg is not installed")
    def test_reference_package_and_zip_exclude_audio_by_default(self) -> None:
        ffmpeg = shutil.which("ffmpeg") or str(ROOT / "runtime" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe")
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            source = temp / "same-name.mp4"
            command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                       "-f", "lavfi", "-i", "color=c=red:s=160x288:r=30:d=1",
                       "-f", "lavfi", "-i", "color=c=blue:s=160x288:r=30:d=1",
                       "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                       "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-map", "2:a",
                       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)]
            generated = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            config = load_config()
            config["workspace"] = temp / "workspace"
            with patch("fabric_core.references.analyzer.load_config", return_value=config), \
                    patch("fabric_core.references.analyzer.HyperFramesEngine.status",
                          return_value=EngineStatus("hyperframes", False, detail="test disables optional engine")), \
                    patch("fabric_core.references.analyzer._transcribe",
                          return_value={"status": "model_not_found_local", "segments": [], "words": []}):
                report_path = analyze_reference(source, export=True)
                report = json.loads(report_path.read_text(encoding="utf-8"))
                archive = Path(report["export_zip"])
                with zipfile.ZipFile(archive) as package:
                    names = set(package.namelist())
                self.assertIn("metadata.json", names)
                self.assertIn("scenes.json", names)
                self.assertIn("storyboard.json", names)
                self.assertIn("storyboard.md", names)
                self.assertIn("contact_sheet.jpg", names)
                self.assertNotIn("audio.wav", names)
                self.assertTrue((report_path.parent / "transcript.srt").is_file())
                self.assertTrue((report_path.parent / "audio.wav").is_file())
                self.assertTrue((report_path.parent / "transitions").is_dir())
                self.assertTrue((report_path.parent / "frames").is_dir())


if __name__ == "__main__":
    unittest.main()
