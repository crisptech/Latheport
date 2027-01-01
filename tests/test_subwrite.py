"""Subtitle writers (latheport.subwrite): what each format holds, read back with reelport."""

import pytest
import reelport

from latheport import subwrite
from latheport.converters import subtitles
from latheport.errors import ConversionError

SRT = """1
00:00:01,005 --> 00:00:02,500
<i>Italic</i> and <b>bold</b>
second <u>line</u>

2
00:01:02,250 --> 00:01:04,000
Plain & simple, 1 < 2

3
01:00:00,000 --> 01:00:01,000
<b><i>both</i></b> then plain
"""


def doc_of(text: str, name: str = "a.srt", tmp=None):
    return subwrite.from_reelport(reelport.read_subtitles(text.encode("utf-8")))


def merged(runs):
    out = []
    for text, flags in runs:
        if out and out[-1][1] == flags:
            out[-1] = (out[-1][0] + text, flags)
        else:
            out.append((text, flags))
    return out


def read_back(doc, fmt):
    return subwrite.from_reelport(reelport.read_subtitles(subwrite.write(doc, fmt).encode("utf-8")))


def test_markup_survives_a_trip_through_every_format_that_has_it():
    doc = doc_of(SRT)
    assert doc.lines[0].runs == [("Italic", 1), (" and ", 0), ("bold", 2), ("\nsecond ", 0), ("line", 4)]
    for fmt in ("srt", "vtt", "ass", "ssa", "ttml", "smi"):
        back = read_back(doc, fmt)
        assert [merged(ln.runs) for ln in back] == [merged(ln.runs) for ln in doc], fmt
    assert len(read_back(doc, "sub")) == 3  # MicroDVD styles whole lines only


def test_microdvd_marks_a_line_italic_only_when_all_of_it_is():
    doc = subwrite.Doc([subwrite.Line(1000, 2000, [("all italic", 1), ("\n", 0), ("half ", 0), ("italic", 1)])])
    text = subwrite.write(doc, "sub")
    assert text == "{1}{1}23.976\n{24}{48}{y:i}all italic|half italic\n"
    back = read_back(doc, "sub")
    assert back.lines[0].runs == [("all italic", 1), ("\n", 0), ("half italic", 0)]


def test_times_in_each_formats_own_form():
    doc = subwrite.from_cues([(1.005, 62.25, "x"), (3600.0, 3601.0, "y")])
    assert subwrite.write(doc, "srt").splitlines()[1] == "00:00:01,005 --> 00:01:02,250"
    assert subwrite.write(doc, "vtt").splitlines()[2] == "00:00:01.005 --> 00:01:02.250"
    assert "Dialogue: 0,0:00:01.01,0:01:02.25,Default" in subwrite.write(doc, "ass")  # a centisecond, half up
    assert "Dialogue: Marked=0,0:00:01.01,0:01:02.25,Default" in subwrite.write(doc, "ssa")
    assert subwrite.write(doc, "sbv").startswith("0:00:01.005,0:01:02.250\nx\n\n1:00:00.000,1:00:01.000\ny\n")
    assert '<p begin="00:00:01.005" end="00:01:02.250">x</p>' in subwrite.write(doc, "ttml")
    assert "<SYNC Start=1005><P Class=ENCC>x\n<SYNC Start=62250><P Class=ENCC>&nbsp;" in subwrite.write(doc, "smi")
    assert subwrite.write(doc, "sub").splitlines()[:2] == ["{1}{1}23.976", "{24}{1493}x"]


def test_sbv_and_sami_keep_their_old_output():
    doc = subwrite.from_cues([(0.5, 2.0, "Hello <you> & me"), (2.2, 4.0, "two\nlines")])
    assert subwrite.write(doc, "sbv") == "0:00:00.500,0:00:02.000\nHello <you> & me\n\n0:00:02.200,0:00:04.000\ntwo\nlines\n"
    assert subwrite.write(doc, "smi") == (
        '<SAMI>\n<HEAD>\n<TITLE></TITLE>\n<STYLE TYPE="text/css"><!--\n'
        "P { margin-left: 8pt; margin-right: 8pt; text-align: center; font-family: sans-serif; }\n"
        ".ENCC { Name: English; lang: en-US; }\n--></STYLE>\n</HEAD>\n<BODY>\n"
        "<SYNC Start=500><P Class=ENCC>Hello &lt;you&gt; &amp; me\n<SYNC Start=2000><P Class=ENCC>&nbsp;\n"
        "<SYNC Start=2200><P Class=ENCC>two<br>lines\n<SYNC Start=4000><P Class=ENCC>&nbsp;\n</BODY>\n</SAMI>\n")


def test_text_that_looks_like_markup_is_read_back_as_text():
    doc = subwrite.from_cues([(0, 1, "1 < 2 & <not a tag> &amp; {x}")])
    for fmt in ("srt", "vtt", "ttml", "smi"):  # (SBV and MicroDVD have no markup to protect: written as they are)
        assert read_back(doc, fmt).lines[0].text == "1 < 2 & <not a tag> &amp; {x}", fmt
    # ASS has no way to write a brace (it would start a tag block): the full-width ones stand in
    assert read_back(doc, "ass").lines[0].text == "1 < 2 & <not a tag> &amp; \uff5bx\uff5d"


ASS = """[Script Info]
Title: T
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,40,40,40,1
Style: Big,Arial Black,72,&H0000FFFF,&H000000FF,&H00FF0000,&H00000000,-1,-1,0,0,150,80,4,0,3,2,0,8,20,30,50,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an8\\pos(100,50)}Top{\\i1} italic{\\i0}\\Nline two
Dialogue: 3,0:00:03.00,0:00:04.00,Big,Bob,5,6,7,Scroll up;1;2,Big one
"""


def test_ass_to_ass_and_ssa_keeps_styles_and_event_fields():
    doc = doc_of(ASS)
    out = subwrite.write(doc, "ass")
    assert "Style: Big,Arial Black,72,&H0000FFFF,&H000000FF,&H00FF0000,&H00000000,-1,-1,0,0,150,80,4,0,3,2,0,8,20,30,50,1" in out
    assert "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an8\\pos(100,50)}Top{\\i1} italic{\\i0}\\Nline two" in out
    assert "Dialogue: 3,0:00:03.00,0:00:04.00,Big,Bob,5,6,7,Scroll up;1;2,Big one" in out
    assert "Title: T" in out and "PlayResX: 1280" in out
    ssa = reelport.read_subtitles(subwrite.write(doc, "ssa").encode("utf-8"))
    assert ssa.format == "Ssa"
    big = next(s for s in ssa.script["styles"] if s["name"] == "Big")
    assert (big["alignment"], big["font"], big["size"], big["primary"], bool(big["bold"]), big["italic"]) == (
        8, "Arial Black", 72, 0xFFFF, True, True)
    assert ssa.script["events"][1] == [0, "Big", "Bob", 5, 6, 7, "Scroll up;1;2"]


def test_other_ass_tags_are_dropped_in_text_formats_and_the_style_italic_applies():
    doc = doc_of(ASS)
    assert doc.lines[0].text == "Top italic\nline two"
    assert doc.lines[1].runs == [("Big one", 3)]  # the style is bold and italic
    srt = subwrite.write(doc, "srt")
    assert "Top<i> italic</i>\nline two" in srt and "<i><b>Big one</b></i>" in srt


def test_a_styled_ass_for_burning_in():
    doc = subwrite.from_cues([(0.5, 2.0, "Hello\nthere")])
    doc.set_info("PlayResX", 1280)
    doc.set_info("PlayResY", 720)
    doc.style(font="Inter", size=40, primary=subwrite.bgr(255, 255, 255), outline_colour=subwrite.bgr(0, 0, 0),
              outline=2.4, shadow=0, margin_v=36, margin_l=64, margin_r=64, alignment=2)
    out = subwrite.write(doc, "ass")
    assert "PlayResX: 1280\nPlayResY: 720" in out
    assert "Style: Default,Inter,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2.4,0,2,64,64,36,1" in out
    assert out.rstrip().endswith("Dialogue: 0,0:00:00.50,0:00:02.00,Default,,0,0,0,,Hello\\Nthere")


def test_microdvd_frames_follow_the_documents_rate():
    doc = subwrite.from_cues([(10.0, 20.0, "x")])
    doc.fps = 25
    assert subwrite.write(doc, "sub") == "{1}{1}25\n{250}{500}x\n"
    assert read_back(doc, "sub").fps == 25


def test_vtt_keeps_a_vtt_sources_cue_settings():
    src = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000 line:0 position:50% align:center region:r1\nTop\n"
    out = subwrite.write(doc_of(src), "vtt")
    assert "00:00:01.000 --> 00:00:02.000 line:0 position:50% align:center\nTop\n" in out


def test_blank_and_empty_cues_do_not_break_the_text_formats():
    doc = subwrite.Doc([subwrite.Line(0, 1000, [("a\n\n  \nb", 0)]), subwrite.Line(1000, 2000, []),
                        subwrite.Line(2000, 3000, [("c", 0)])])
    for fmt in ("srt", "vtt", "sbv", "smi", "ttml", "sub"):
        back = read_back(doc, fmt)
        assert [ln.text for ln in back] == ["a\nb", "c"], fmt


def test_a_refused_file_says_so(tmp_path):
    junk = tmp_path / "junk.srt"
    junk.write_text("this is not\na subtitle file\n", encoding="utf-8")
    with pytest.raises(ConversionError, match="No subtitles found in this file"):
        subtitles.subs_convert(junk, tmp_path / "x.ass", "srt", "ass")
    vob = tmp_path / "vob.sub"
    vob.write_bytes(b"\x00\x00\x01\xba" + b"\x00" * 64)
    with pytest.raises(ConversionError, match="VobSub"):
        subtitles.subs_convert(vob, tmp_path / "x.srt", "sub", "srt")


def test_a_legacy_code_page_is_read_and_written_as_utf8(tmp_path):
    src = tmp_path / "ru.srt"
    src.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nПривет, мир\n".encode("cp1251"))
    for fmt in ("ass", "vtt"):
        dst = tmp_path / f"out.{fmt}"
        (subtitles.subs_convert if fmt == "ass" else subtitles.srt_vtt)(src, dst, "srt", fmt)
        assert reelport.read_subtitles(dst).cues[0].text == "Привет, мир"


@pytest.mark.parametrize("keep_script", (True, False))
def test_each_line_of_a_script_has_its_own_styles_look(keep_script):
    """An italic style's line stays italic, and a bold Default makes no other style's line bold, also in a Doc made
    for the formats without styles (keep_script False), which once took every line for the Default style's."""
    text = ("[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, Bold, Italic\n"
            "Style: Default,Arial,40,-1,0\nStyle: Narrator,Arial,40,0,-1\nStyle: Plain,Arial,40,0,0\n\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            + "".join(f"Dialogue: 0,0:00:0{i}.00,0:00:0{i}.50,{s},,0,0,0,,{s} speaks\n"
                      for i, s in enumerate(("Narrator", "Default", "Plain", "Narrator"), 1)))
    doc = subwrite.from_reelport(reelport.read_subtitles(text.encode("utf-8")), keep_script)
    want = [subwrite.ITALIC, subwrite.BOLD, 0, subwrite.ITALIC]
    assert [(ln.text, ln.runs[0][1]) for ln in doc.lines] == [(f"{s} speaks", f) for s, f in
                                                              zip(("Narrator", "Default", "Plain", "Narrator"), want)]
    assert [ln.fields[1] for ln in doc.lines] == (["Narrator", "Default", "Plain", "Narrator"] if keep_script
                                                  else ["Default"] * 4)
    vtt = subwrite.write(doc, "vtt")
    assert "<i>Narrator speaks</i>" in vtt and "<b>Default speaks</b>" in vtt and "\nPlain speaks" in vtt
