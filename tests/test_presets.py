from __future__ import annotations

import unittest

from fabric_core.presets import PRESET_IDS, get_preset, load_presets


class CreativePresetTests(unittest.TestCase):
    def test_all_five_profiles_have_reelkit_mapping_and_guardrails(self) -> None:
        presets = load_presets()
        self.assertEqual(tuple(presets), PRESET_IDS)
        for preset in presets.values():
            self.assertTrue(preset["reelkit"]["profile"])
            self.assertGreaterEqual(preset["guardrails"]["max_zoom"], 1.0)
            self.assertLessEqual(preset["guardrails"]["max_zoom"], 1.1)
            self.assertFalse(preset["guardrails"]["spring_motion"])
            self.assertTrue(preset["guardrails"]["voice_priority"])

    def test_unknown_profile_fails_instead_of_silently_using_a_default(self) -> None:
        with self.assertRaisesRegex(ValueError, "Неизвестный пресет"):
            get_preset("unreviewed_style")


if __name__ == "__main__":
    unittest.main()
