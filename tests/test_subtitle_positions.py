"""SRT positioning overrides belong on the WebVTT timing line (issue #108)."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from latheport import registry
from latheport.converters.subtitles import srt_vtt


class TestSubtitlePositions(TestCase):
    def convert(self, text):
        with TemporaryDirectory() as folder:
            src, dst = Path(folder) / "a.srt", Path(folder) / "a.vtt"
            src.write_text("1\n00:00:01,000 --> 00:00:02,000\n" + text + "\n", encoding="utf-8")
            notes = []
            tokens = registry.running({}, notes)
            try:
                srt_vtt(src, dst, "srt", "vtt")
            finally:
                registry.reset(tokens)
            return dst.read_text(encoding="utf-8"), notes

    def test_nine_positions(self):
        for pos, settings in enumerate((
            "line:-1 align:start", "line:-1", "line:-1 align:end",
            "line:50%,center align:start", "line:50%,center", "line:50%,center align:end",
            "line:0 align:start", "line:0", "line:0 align:end",
        ), 1):
            with self.subTest(position=pos):
                vtt, notes = self.convert(r"{\an" + str(pos) + "}<i>Up & down</i> {hello}")
                self.assertEqual(vtt, f"WEBVTT\n\n00:00:01.000 --> 00:00:02.000 {settings}\n"
                                      "<i>Up &amp; down</i> {hello}\n")
                self.assertEqual(notes, [])

    def test_combined_overrides_do_not_leave_blank_lines_or_leak_to_next_cue(self):
        vtt, notes = self.convert("{\\an8\\b1}\nTop{\\b0}\nNext\n\n2\n00:00:03,000 --> 00:00:04,000\nPlain")
        self.assertEqual(vtt, "WEBVTT\n\n00:00:01.000 --> 00:00:02.000 line:0\nTop\nNext\n\n"
                              "00:00:03.000 --> 00:00:04.000\nPlain\n")
        self.assertEqual(len(notes), 1)
        self.assertIn("WebVTT", notes[0])

    def test_unknown_codes_and_literal_braces(self):
        vtt, notes = self.convert(r"{\an10}{\pos(1,2)}{hello} <b>Hi</b> {\unfinished")
        self.assertEqual(vtt, "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n{hello} <b>Hi</b> {\\unfinished\n")
        self.assertEqual(len(notes), 1)
