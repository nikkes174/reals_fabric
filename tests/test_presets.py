from __future__ import annotations

import unittest

from fabric_core.presets import PRESET_IDS, creative_guardrail_issues, get_preset, load_presets


class CreativePresetTests(unittest.TestCase):
    def test_all_five_profiles_have_reelkit_mapping_and_guardrails(self) -> None:
        presets = load_presets()
        self.assertEqual(tuple(presets), PRESET_IDS)
        for preset in presets.values():
            self.assertTrue(preset["reelkit"]["profile"])
            self.assertGreaterEqual(preset["guardrails"]["max_zoom"], 1.0)
            self.assertLessEqual(preset["guardrails"]["max_zoom"], 1.2)
            self.assertIsInstance(preset["guardrails"]["spring_motion"], bool)
            self.assertTrue(preset["guardrails"]["voice_priority"])

    def test_unknown_profile_fails_instead_of_silently_using_a_default(self) -> None:
        with self.assertRaisesRegex(ValueError, "Неизвестный пресет"):
            get_preset("unreviewed_style")

    def test_genre_guardrails_are_distinct_and_enforce_declared_metrics(self) -> None:
        interior = get_preset("interior_premium")["guardrails"]
        sport = get_preset("sports_dynamic")["guardrails"]
        self.assertLess(interior["max_zoom"], sport["max_zoom"])
        self.assertNotEqual(interior["allowed_transition_categories"], sport["allowed_transition_categories"])
        self.assertFalse(interior["camera_shake_allowed"])
        self.assertTrue(sport["camera_shake_allowed"])
        timeline = {"fps": 30, "scenes": [{"id": "shot", "start_frame": 0, "duration_frames": 90,
                   "creative_metrics": {"camera": {"max_zoom": 1.2, "spring": True, "photo": True,
                       "controllers": 2, "animation_types": ["shake"]},
                       "graphics": {"text": [{"id": "a", "x": .02, "y": .02, "width": .5, "height": .2,
                                                  "font_px": 14},
                                                {"id": "b", "x": .1, "y": .1, "width": .5, "height": .2,
                                                  "font_px": 50}]}}}],
                   "transitions": [], "audio_tracks": [],
                   "sfx_events": [{"scene_id": "shot", "start_frame": 0, "category": "arcade", "peak_dbfs": 0}]}
        issues = creative_guardrail_issues(timeline, "interior_premium")
        self.assertTrue({"camera_max_zoom", "photo_spring_motion", "camera_controller_count", "camera_animation_type",
                         "text_safe_zone", "text_font_size", "text_overlap", "sfx_category", "sfx_peak_dbfs"}
                        .issubset({issue["rule"] for issue in issues}))


if __name__ == "__main__":
    unittest.main()
