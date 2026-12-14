from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fabric_core.timeline.validation import validate_timeline
from fabric_core.timeline.events import resolve_timeline_events


class TimelineEventTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "scene.html").write_text("<html></html>", encoding="utf-8")
        transcript = {"words": [{"word": "Не", "start": 0.4, "end": 0.55},
                               {"word": "украшай", "start": 0.56, "end": 0.85},
                               {"word": "ёлку", "start": 0.9, "end": 1.1},
                               {"word": "ёлку", "start": 2.0, "end": 2.2}]}
        (self.root / "transcript.json").write_text(json.dumps(transcript), encoding="utf-8")
        (self.root / "music.json").write_text(json.dumps({"accents": [
            {"time": 0.5, "confidence": 0.99, "label": "kick"},
            {"time": 2.2, "confidence": 0.6, "label": "possible hit"}]}), encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def timeline(self, events: list[dict]) -> dict:
        data = {"schema_version": 1, "engine": "hyperframes", "mode": "motion", "width": 1080, "height": 1920,
                "fps": 30, "scenes": [{"id": "scene-1", "composition": "scene.html", "duration_frames": 90}],
                "transcript_file": "transcript.json", "events": events}
        return validate_timeline(self.root, data)

    def test_resolves_exact_phrase_to_frame(self) -> None:
        timeline = self.timeline([{"id": "title", "anchor": {"type": "phrase", "value": "Не украшай ёлку"}}])
        event = resolve_timeline_events(self.root, timeline)[0]
        self.assertEqual(event["frame"], 12)
        self.assertEqual(event["label"], "Не украшай ёлку")

    def test_ambiguous_phrase_requires_occurrence(self) -> None:
        timeline = self.timeline([{"id": "title", "anchor": {"type": "word", "value": "ёлку"}}])
        with self.assertRaisesRegex(ValueError, "неоднозначны"):
            resolve_timeline_events(self.root, timeline)

    def test_missing_phrase_fails(self) -> None:
        timeline = self.timeline([{"id": "title", "anchor": {"type": "phrase", "value": "волшебный дом"}}])
        with self.assertRaisesRegex(ValueError, "не найдены"):
            resolve_timeline_events(self.root, timeline)

    def test_music_accent_requires_confidence(self) -> None:
        timeline = self.timeline([{"id": "impact", "anchor": {"type": "music_accent", "events_file": "music.json",
                                                                      "occurrence": 2, "minimum_confidence": 0.8}}])
        with self.assertRaisesRegex(ValueError, "недостаточную уверенность"):
            resolve_timeline_events(self.root, timeline)

    def test_semantic_scene_anchor_uses_center_frame(self) -> None:
        timeline = self.timeline([{"id": "middle", "anchor": {"type": "semantic_scene", "scene": "scene-1",
                                                                      "position": "middle"}}])
        self.assertEqual(resolve_timeline_events(self.root, timeline)[0]["frame"], 44)


if __name__ == "__main__":
    unittest.main()
