"""Unit tests for ReelForge.

These cover the pure logic only — script parsing, SRT timing, duration
estimation, config loading and engine-selection fallback. No media is
rendered and no network or TTS engine is touched.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import reelforge
from reelforge import Scene


class TestParseScript(unittest.TestCase):
    def test_blank_line_separation(self):
        script = "First scene talks here.\n\nSecond scene follows now.\n"
        scenes = reelforge.parse_script(script)
        self.assertEqual(len(scenes), 2)
        self.assertEqual(scenes[0].text, "First scene talks here.")
        self.assertEqual(scenes[1].text, "Second scene follows now.")
        self.assertEqual([s.index for s in scenes], [0, 1])

    def test_scene_markers(self):
        script = (
            "## Scene 1\n"
            "Opening line.\n"
            "## Scene 2\n"
            "Closing line.\n"
        )
        scenes = reelforge.parse_script(script)
        self.assertEqual(len(scenes), 2)
        self.assertEqual(scenes[0].text, "Opening line.")
        self.assertEqual(scenes[1].text, "Closing line.")

    def test_directives(self):
        script = (
            "@title: The Big Reveal\n"
            "@image: assets/reveal.png\n"
            "Narration for the reveal scene.\n"
        )
        scenes = reelforge.parse_script(script)
        self.assertEqual(len(scenes), 1)
        self.assertEqual(scenes[0].title, "The Big Reveal")
        self.assertEqual(scenes[0].image, "assets/reveal.png")
        self.assertEqual(scenes[0].text, "Narration for the reveal scene.")

    def test_image_prompt_is_kept_as_text(self):
        scenes = reelforge.parse_script("@image: a lighthouse at dawn\nSome text.\n")
        self.assertEqual(scenes[0].image, "a lighthouse at dawn")

    def test_multiline_scene_joined(self):
        scenes = reelforge.parse_script("Line one\nline two\nline three.\n")
        self.assertEqual(len(scenes), 1)
        self.assertEqual(scenes[0].text, "Line one line two line three.")

    def test_title_derived_when_missing(self):
        scenes = reelforge.parse_script("One two three four five six seven eight.\n")
        self.assertTrue(scenes[0].title.startswith("One two three"))

    def test_empty_script(self):
        self.assertEqual(reelforge.parse_script("\n\n  \n"), [])


class TestDurations(unittest.TestCase):
    def test_estimate_duration(self):
        # 150 words at 150 wpm = 60 seconds.
        text = " ".join(["word"] * 150)
        self.assertAlmostEqual(reelforge.estimate_duration(text, 150), 60.0)
        # 75 words at 150 wpm = 30 seconds.
        text = " ".join(["word"] * 75)
        self.assertAlmostEqual(reelforge.estimate_duration(text, 150), 30.0)

    def test_estimate_empty(self):
        self.assertEqual(reelforge.estimate_duration("", 150), 0.0)
        self.assertEqual(reelforge.estimate_duration("   ", 150), 0.0)


class TestSrt(unittest.TestCase):
    def test_timestamp_format(self):
        self.assertEqual(reelforge.srt_timestamp(0), "00:00:00,000")
        self.assertEqual(reelforge.srt_timestamp(1.5), "00:00:01,500")
        self.assertEqual(reelforge.srt_timestamp(61.25), "00:01:01,250")
        self.assertEqual(reelforge.srt_timestamp(3661.0), "01:01:01,000")

    def test_split_cues_short_sentences(self):
        cues = reelforge.split_cues("Short one. Another short one!")
        self.assertEqual(cues, ["Short one.", "Another short one!"])

    def test_split_cues_long_sentence_chunked(self):
        text = " ".join(["w"] * 25) + "."
        cues = reelforge.split_cues(text, max_words=9)
        self.assertEqual(len(cues), 3)  # 9 + 9 + 7

    def test_build_srt_timing_within_scenes(self):
        s1 = Scene(text="Alpha beta gamma.", duration=4.0, index=0)
        s2 = Scene(text="Delta epsilon zeta.", duration=6.0, index=1)
        srt = reelforge.build_srt([s1, s2])
        # Scene 2's cue must start at 4.000 (after scene 1) and end at 10.000.
        self.assertIn("00:00:04,000 --> 00:00:10,000", srt)
        self.assertIn("Alpha beta gamma.", srt)
        self.assertIn("Delta epsilon zeta.", srt)

    def test_build_srt_proportional_split(self):
        scene = Scene(text="Short. A much longer sentence follows here now.", duration=10.0)
        srt = reelforge.build_srt([scene])
        lines = [ln for ln in srt.splitlines() if "-->" in ln]
        self.assertEqual(len(lines), 2)
        # First cue ("Short.") is much shorter than the second, so its end
        # timestamp must be well before the halfway mark of 5s.
        end1 = lines[0].split("-->")[1].strip()
        self.assertTrue(end1 < "00:00:05,000", end1)


class TestConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = reelforge.load_config(None)
        self.assertEqual(cfg["width"], 1080)
        self.assertEqual(cfg["height"], 1920)
        self.assertEqual(cfg["engine"], "auto")

    def test_overrides(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as fh:
            json.dump({"width": 1920, "height": 1080, "engine": "none"}, fh)
            path = fh.name
        try:
            cfg = reelforge.load_config(path)
        finally:
            os.unlink(path)
        self.assertEqual((cfg["width"], cfg["height"]), (1920, 1080))
        self.assertEqual(cfg["engine"], "none")
        self.assertEqual(cfg["fps"], reelforge.DEFAULT_CONFIG["fps"])


class TestEngineSelection(unittest.TestCase):
    def _cfg(self, **over):
        cfg = dict(reelforge.DEFAULT_CONFIG)
        cfg.update(over)
        return cfg

    def test_candidates_auto(self):
        self.assertEqual(
            reelforge.engine_candidates(self._cfg(engine="auto")),
            ["f5tts", "edge-tts", "none"],
        )

    def test_candidates_from_edge(self):
        self.assertEqual(
            reelforge.engine_candidates(self._cfg(engine="edge-tts")),
            ["edge-tts", "none"],
        )

    def test_candidates_none_only(self):
        self.assertEqual(
            reelforge.engine_candidates(self._cfg(engine="none")), ["none"]
        )

    def test_candidates_unknown_falls_back_to_auto(self):
        self.assertEqual(
            reelforge.engine_candidates(self._cfg(engine="bogus")),
            ["f5tts", "edge-tts", "none"],
        )

    def test_none_engine_always_available(self):
        ok, _ = reelforge.engine_status("none", self._cfg())
        self.assertTrue(ok)

    def test_f5tts_needs_sample(self):
        ok, reason = reelforge.engine_status("f5tts", self._cfg())
        self.assertFalse(ok)
        self.assertIn("voice_sample", reason)

    def test_synthesize_all_skips_unavailable(self):
        """With f5tts and edge-tts both unavailable, 'none' must run."""
        cfg = self._cfg(engine="auto")
        real_status = reelforge.engine_status
        real_synth = reelforge.synthesize_scene
        calls = []

        def fake_status(name, c):
            if name in ("f5tts", "edge-tts"):
                return False, "not installed (test)"
            return real_status(name, c)

        def fake_synth(engine, scene, c, workdir):
            calls.append(engine)
            scene.duration = 3.0
            return 3.0

        reelforge.engine_status = fake_status
        reelforge.synthesize_scene = fake_synth
        try:
            scenes = [Scene(text="Hello world.", index=0)]
            used = reelforge.synthesize_all(scenes, cfg, tempfile.gettempdir())
        finally:
            reelforge.engine_status = real_status
            reelforge.synthesize_scene = real_synth
        self.assertEqual(used, "none")
        self.assertEqual(calls, ["none"])

    def test_synthesize_all_falls_back_on_failure(self):
        """A failing first engine must fall back to the next candidate."""
        cfg = self._cfg(engine="auto")
        real_status = reelforge.engine_status
        real_synth = reelforge.synthesize_scene
        calls = []

        def fake_status(name, c):
            return True, "present (test)"

        def fake_synth(engine, scene, c, workdir):
            calls.append(engine)
            if engine == "f5tts":
                raise reelforge.EngineError("boom (test)")
            scene.duration = 2.0
            return 2.0

        reelforge.engine_status = fake_status
        reelforge.synthesize_scene = fake_synth
        try:
            scenes = [Scene(text="Hello world.", index=0)]
            used = reelforge.synthesize_all(scenes, cfg, tempfile.gettempdir())
        finally:
            reelforge.engine_status = real_status
            reelforge.synthesize_scene = real_synth
        self.assertEqual(used, "edge-tts")
        self.assertEqual(calls, ["f5tts", "edge-tts"])


if __name__ == "__main__":
    unittest.main()
