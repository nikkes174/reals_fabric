from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fabric_core.brands import add_published_topic, build_style_profile, list_published_topics


class BrandExtensionTests(unittest.TestCase):
    def test_style_profile_and_topic_registry_extend_existing_brand(self) -> None:
        from PIL import Image
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            brand_dir = root / "brands" / "sample"
            brand_dir.mkdir(parents=True)
            brand = {"schema": 2, "slug": "sample", "name": "Sample", "description": "keep this",
                     "colors": {"primary": "#102030"}, "published_topics": []}
            (brand_dir / "brand.json").write_text(json.dumps(brand), encoding="utf-8")
            reference = root / "references" / "sample-hash"
            (reference / "frames").mkdir(parents=True)
            Image.new("RGB", (32, 32), "#FF0000").save(reference / "frames" / "first.jpg")
            Image.new("RGB", (32, 32), "#0000FF").save(reference / "frames" / "second.jpg")
            analysis = {"reference_id": "sample-hash", "source_sha256": "a" * 64}
            metadata = {"reference_id": "sample-hash", "source_sha256": "a" * 64, "duration_seconds": 8}
            storyboard = {"scenes": [{"duration_seconds": 3, "keyframes": ["frames/first.jpg"]},
                                      {"duration_seconds": 5, "keyframes": ["frames/second.jpg"]}],
                          "transitions": [{"frame": 90}]}
            (reference / "analysis.json").write_text(json.dumps(analysis), encoding="utf-8")
            (reference / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            (reference / "storyboard.json").write_text(json.dumps(storyboard), encoding="utf-8")
            config = {"brands_directory": root / "brands"}
            with patch("fabric_core.brands.load_config", return_value=config):
                profile = build_style_profile("sample", [reference])
                stored = json.loads((brand_dir / "brand.json").read_text(encoding="utf-8"))
                self.assertEqual(stored["description"], "keep this")
                self.assertEqual(profile["measured"]["average_scene_seconds"], 4.0)
                self.assertEqual(profile["measured"]["measured_cut_count"], 1)
                self.assertEqual(profile["review_status"], "pending_agent_review")
                palette = [tuple(int(item["hex"][channel:channel + 2], 16) for channel in (1, 3, 5))
                           for item in profile["measured"]["palette_samples"]]
                self.assertTrue(any(red > 240 and green < 20 and blue < 20 for red, green, blue in palette))
                self.assertTrue(any(blue > 240 and red < 20 and green < 20 for red, green, blue in palette))
                add_published_topic("sample", "A real topic", category="Home", statistics={"views": 1200})
                with self.assertRaisesRegex(ValueError, "уже есть"):
                    add_published_topic("sample", "A real topic")
                self.assertEqual(list_published_topics("sample")[0]["statistics"]["views"], 1200)


if __name__ == "__main__":
    unittest.main()
