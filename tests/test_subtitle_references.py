"""SRT holds plain text; WebVTT writes '&' and '<' as character references (issue #95)."""

from latheport.pipeline import convert


def test_vtt_references_are_read_in_srt(tmp_path):
    src = tmp_path / "a.vtt"
    src.write_text("WEBVTT\n\n00:01.000 --> 00:03.000\n<v Ann>Tom &amp; Jerry &lt;3</v>\n"
                   "&#8217;a&nbsp;b&lrm; &amp;lt; AT&T <i>x</i>\n\n00:04.000 --> 00:05.000\nc&#10;&#10;d\n",
                   encoding="utf-8")
    srt = convert(src, "srt", out_dir=tmp_path / "out").read_text(encoding="utf-8-sig")
    assert srt == ("1\n00:00:01,000 --> 00:00:03,000\nTom & Jerry <3\n\u2019a\xa0b\u200e &lt; AT&T <i>x</i>\n\n"
                   "2\n00:00:04,000 --> 00:00:05,000\nc d\n")


def test_srt_text_is_escaped_in_vtt_and_comes_back(tmp_path):
    text = 'Tom & Jerry <3 a<b &amp; <bold> <i>x</i> <U>y</U> <font color="#ff0000">red</font>'
    src = tmp_path / "a.srt"
    src.write_text(f"1\n00:00:01,000 --> 00:00:03,000\n{text}\n", encoding="utf-8")
    vtt = convert(src, "vtt", out_dir=tmp_path / "out")
    assert vtt.read_text(encoding="utf-8-sig").splitlines()[-1] == (
        'Tom &amp; Jerry &lt;3 a&lt;b &amp;amp; &lt;bold> <i>x</i> <U>y</U> <font color="#ff0000">red</font>')
    back = convert(vtt, "srt", out_dir=tmp_path / "back").read_text(encoding="utf-8-sig")
    assert back.splitlines()[-1] == text
