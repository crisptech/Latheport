"""The page tree (latheport/htmltree.py) and the cleaner built on it (converters/email.py clean_html), which makes
the HTML of mail, notebooks, saved web pages and Markdown safe to open. The hostile pages come from
tests/hostile_html.py; each check has a control: the pages really hold what the check looks for, and what should
stay still does."""

import base64
import re
from email.message import EmailMessage

import pytest

from latheport import htmltree
from latheport.converters import email as mail

from .hostile_html import CASES, leaks

HOSTILE = [(n, h) for n, h in CASES if not n.startswith("keep ")]
KEEP = [(n, h) for n, h in CASES if n.startswith("keep ")]


def _fragment(html: str) -> str:
    return mail.clean_fragment(html)


def _document(html: str) -> str:
    return "".join(mail._body_html(f"<html><head></head><body>{html}</body></html>"))


def _whole(html: str) -> str:
    return "".join(mail._body_html(html))


@pytest.mark.parametrize(("name", "html"), HOSTILE, ids=[n for n, _ in HOSTILE])
def test_nothing_that_runs_or_fetches_is_left_in_a_hostile_page(name, html):
    for clean in (_fragment, _document, _whole):
        out = clean(html)
        assert leaks(out) == [], (clean.__name__, out[:300])
        assert leaks(clean(out)) == []  # cleaning what is already clean leaves nothing either


def test_the_hostile_pages_really_hold_what_the_checks_look_for():
    """The control: before cleaning, the same checks find every kind of thing they are meant to find."""
    found = [p for _, html in HOSTILE for p in leaks(html)]
    wanted = ["tag <", "handler ", "meta refresh", "remote src on", "remote srcset", "script scheme", "data html",
              "css url", "css @import", "css runs", "css string", "markup inside style", "raw cdata",
              "comment with markup", "ping", "animation sets", "remote background", "remote poster", "remote href",
              "remote manifest", "data in formaction", "processing instruction", "unterminated comment", "raw <script",
              "raw handler", "raw tag"]
    missing = [w for w in wanted if not any(w in p for p in found)]
    assert not missing, missing
    dirty = sum(1 for _, html in HOSTILE if leaks(html))
    assert dirty > 380 and len(HOSTILE) > 440


def test_the_checks_can_fail():
    """A check that never fails proves nothing: these outputs must be reported."""
    assert leaks("<img src=x onerror=a()>")
    assert leaks('<a href="javascript:a()">x</a>')
    assert leaks('<img src="http://evil.example/p.png">')
    assert leaks("<style>p{background:url(http://evil.example/p.png)}</style>")
    assert leaks("<svg><style><img src=x onerror=a()></style></svg>")
    assert leaks("<!-- --!><img src=x onerror=a()> -->")
    assert leaks('<meta http-equiv="refresh" content="0">')
    assert leaks("<p>fine</p>") == []


@pytest.mark.parametrize(("name", "html"), KEEP, ids=[n for n, _ in KEEP])
def test_what_belongs_in_a_page_stays(name, html):
    out = _whole(html)
    assert leaks(out) == []
    assert htmltree.parse(out).text(" ").split() == htmltree.parse(html).text(" ").split()  # every word is there
    assert _fragment(out) == out  # and cleaning it again changes nothing


def test_what_stays_stays_exactly():
    page = ('<table class="dataframe" border="1"><tr><td colspan=2>forty-two</td></tr></table><b>bold</b> '
            '<a href="https://example.com/a?b=1&amp;c=2" title="t">link</a> <img src="data:image/png;base64,AA==" alt="own">'
            '<p style="color:red;margin:0">x</p><style>p{color:red}p>b{margin:0}</style><ul><li>a<li>b</ul>')
    out = _fragment(page)
    assert '<table class="dataframe" border="1"><tr><td colspan="2">forty-two</td></tr></table>' in out
    assert '<a href="https://example.com/a?b=1&amp;c=2" title="t">link</a>' in out
    assert '<img src="data:image/png;base64,AA==" alt="own"/>' in out
    assert '<p style="color:red;margin:0">x</p>' in out
    assert "<style>p{color:red}p>b{margin:0}</style>" in out  # a > in a style stays
    assert "<ul><li>a<li>b</li></li></ul>" in out  # tags are never closed for you: a <li> inside a <li>


def test_a_local_stylesheet_keeps_its_rules_and_loses_only_the_web():
    out = _fragment("<style>@import url(http://evil.example/x.css);@import url(data:text/css;base64,YQ==);"
                    "a{color:red;background:url(img.png);cursor:url(//evil.example/c.cur),auto}"
                    "@font-face{src:url(data:font/woff;base64,AA==)}</style>")
    assert "evil.example" not in out
    assert "a{color:red;background:url(img.png);cursor:none,auto}" in out
    assert "@import url(data:text/css;base64,YQ==)" in out and "url(data:font/woff;base64,AA==)" in out
    assert "scroll-behavior:smooth" in _fragment("<style>html{scroll-behavior:smooth}</style>")
    assert "Segoe UI" in _fragment("<style>p{font-family:'Segoe UI'}</style>")


# ---- the tree

def test_a_page_comes_back_as_it_went_in_with_tags_written_the_same_way():
    page = '<!DOCTYPE html><html><head><title>T</title></head><body><p class="a">one<br>two</p><hr><img src="x"></body></html>'
    out = htmltree.write(htmltree.parse(page))
    assert out == ('<!DOCTYPE html><html><head><title>T</title></head><body><p class="a">one<br/>two</p><hr/>'
                   '<img src="x"/></body></html>')


def test_an_end_tag_closes_everything_open_inside_it_and_a_stray_one_does_nothing():
    assert htmltree.write(htmltree.parse("<b><i>x</b>y</i>z")) == "<b><i>x</i></b>yz"
    assert htmltree.write(htmltree.parse("</div></p>x")) == "x"
    assert htmltree.write(htmltree.parse("<p>one<p>two")) == "<p>one<p>two</p></p>"  # nothing is closed for you


def test_a_tag_left_open_holds_the_rest_of_the_page_as_before():
    root = htmltree.parse("<div>a<p>b</div>c")
    assert htmltree.write(root) == "<div>a<p>b</p></div>c"
    # newer patch releases of Python (3.13.17, 3.11.15) read what is in an <iframe> as text, as browsers do
    assert htmltree.write(htmltree.parse('<iframe src=x><p>swallowed</p>')) in (
        '<iframe src="x"><p>swallowed</p></iframe>', '<iframe src="x">&lt;p&gt;swallowed&lt;/p&gt;</iframe>')


def test_attribute_values_are_quoted_and_escaped_so_none_can_break_out():
    el = htmltree.Element("p", {"title": 'a"b', "alt": "a'b", "data-x": "a\"b'c<d>&e", "id": "plain"})
    out = htmltree.write(el)
    assert out == '<p title=\'a"b\' alt="a\'b" data-x="a&quot;b\'c&lt;d&gt;&amp;e" id="plain"></p>'
    back = htmltree.parse(out).find("p")
    assert back.attrs == el.attrs  # and it reads back the same


def test_a_name_that_cannot_be_written_as_one_name_is_left_out():
    root = htmltree.parse('<p a"b=1 c\'d=2 e<f=3 g`h=4 ok=5>x</p>')
    assert htmltree.write(root) == '<p ok="5">x</p>'
    assert htmltree.write(htmltree.parse("<scr<script>ipt>alert(1)</script>")) == "ipt&gt;alert(1)"
    weird = htmltree.Element("p", {"onclick=alert(1) x": "y", "a b": "c"})
    assert htmltree.write(weird) == "<p></p>"
    assert htmltree.write(htmltree.Element("a b>")) == ""


def test_comments_cannot_end_early_or_hold_markup():
    """What comes out reads back the same and no comment holds markup. Three odd openers are a whole comment to older
    Pythons and end at once in browsers and in newer patch releases (3.13.17 all three, 3.11.15 the first): what
    follows is then an ordinary tag, which the cleaner of mail and saved pages sees like any other."""
    ended = '<img src="x" onerror="a()"/>'
    for raw, want in (("<!-- --!><img src=x onerror=a()> -->", "<!-- - -!  img src=x onerror=a()  -->"),
                      ("<!--><img src=x onerror=a()>-->", "<!--  img src=x onerror=a() -->"),
                      ("<!---><img src=x onerror=a()>-->", "<!---  img src=x onerror=a() -->"),
                      ("<!-- <!-- --><b>x</b> -->", "<!--  !- - --><b>x</b> --&gt;"),
                      ("<!-- a --- b -->", "<!-- a - - - b -->"), ("<!---->", "<!---->"),
                      ("<!-- a plain note -->text", "<!-- a plain note -->text")):
        page = htmltree.parse(raw)
        out = htmltree.write(page)
        if page.find("img") is not None:
            assert re.fullmatch(r"<!--[ -]*-->" + re.escape(ended) + " ?--&gt;", out), out
        else:
            assert out == want
        assert htmltree.write(htmltree.parse(out)) == out
        for comment in re.findall(r"<!--(.*?)-->", out):
            assert "<" not in comment and ">" not in comment and "--" not in comment


def test_cdata_is_text_and_processing_instructions_are_dropped():
    assert htmltree.write(htmltree.parse("a<![CDATA[<b>x</b>]]>b")) == "a&lt;b&gt;x&lt;/b&gt;b"
    assert htmltree.write(htmltree.parse("<?php echo 1 ?>x")) == "x"
    assert htmltree.write(htmltree.parse("<![if !IE]>x<![endif]>")) in ("x", "<!--[if !IE]-->x<!--[endif]-->")  # a comment in newer Pythons


def test_the_text_of_a_style_or_script_cannot_close_it_or_hold_a_tag():
    style = htmltree.Element("style")
    style.children.append("a{content:'</style><img src=x onerror=a()>'}<!-- <b>")
    out = htmltree.write(style)
    assert out.count("<") == 2 and out.count("</style>") == 1 and "<img" not in out and "<!--" not in out
    script = htmltree.Element("script")
    script.children.append("x</script><b>")
    assert htmltree.write(script).count("</script>") == 1
    assert htmltree.write(htmltree.parse("<svg><style><img src=x></style></svg>")).count("<img") == 0


def test_text_is_escaped_and_entities_read_as_characters():
    root = htmltree.parse("<p>a &lt; b &amp; c &gt; d &copy; &unknown; &#8364; &#x20AC;</p>")
    assert root.find("p").children == ["a < b & c > d \xa9 &unknown; \u20ac \u20ac"]
    assert htmltree.write(root) == "<p>a &lt; b &amp; c &gt; d \xa9 &amp;unknown; \u20ac \u20ac</p>"


def test_the_text_of_a_page_leaves_out_scripts_styles_and_comments():
    root = htmltree.parse("<p>one</p><script>no()</script><style>x{}</style><!-- no --><p>two<b>three</b></p>")
    assert root.text("|") == "one|two|three"
    assert root.text() == "onetwothree"


def test_find_all_walks_the_page_in_order_without_recursion():
    root = htmltree.parse("<div><p><b>1</b></p><p>2</p></div><b>3</b>")
    assert [e.name for e in root.find_all()] == ["div", "p", "b", "p", "b"]
    assert [e.text() for e in root.find_all("b")] == ["1", "3"]
    assert root.find("i") is None


def test_a_very_deep_page_is_cleaned_and_written_without_running_out_of_stack():
    page = "<div>" * 20000 + "<img src=x onerror=a()>" + "</div>" * 20000
    out = mail.clean_fragment(page)
    assert "onerror" not in out and out.count("<div>") == 20000
    assert htmltree.parse(out).text() == ""


def test_the_nul_character_is_dropped_from_text_and_values():
    root = htmltree.parse('<p title="a\x00b">c\x00d</p>')
    assert root.find("p").attrs["title"] == "ab" and root.find("p").children == ["cd"]


# ---- mail and saved pages, whole

def test_a_stylesheet_part_cannot_close_its_style_and_start_a_script(tmp_path):
    root = EmailMessage()
    root["Subject"] = "Saved page"
    root.set_content("x")
    root.make_related()
    root.get_payload()[0].set_content('<html><head><link rel="stylesheet" href="http://s.example/a.css"></head>'
                                     '<body><p>kept</p></body></html>', subtype="html")
    css = "p{color:red}</style><script>alert(1)</script><img src=x onerror=a()><style>"
    root.add_related(css, "css", headers=["Content-Location: http://s.example/a.css"])
    src = tmp_path / "evil.mht"
    src.write_bytes(bytes(root))
    dst = tmp_path / "out.html"
    mail.mht_to_html(src, dst, "mht", "html")
    page = dst.read_text(encoding="utf-8")
    assert "<p>kept</p>" in page and "p{color:red}" in page
    assert leaks(page) == []
    assert "<script" not in page.lower() and "<img" not in page.lower()


def test_an_attachment_type_cannot_break_out_of_the_picture_it_is_inlined_in():
    for evil in ('image/png"><script>alert(1)</script>', "image/png onerror=x", "text/html;x=\"", "nonsense", ""):
        assert mail._data_uri(evil, b"abc") == "data:application/octet-stream;base64," + base64.b64encode(b"abc").decode()
    assert mail._data_uri("image/svg+xml", b"abc").startswith("data:image/svg+xml;base64,")


def test_the_text_of_a_mail_that_has_only_html():
    m = mail.Mail(headers={"Subject": "s"}, html="<p>one</p><script>no()</script><p>two</p><style>x{}</style>")
    text = mail.mail_text(m)
    assert "one" in text and "two" in text and "no()" not in text and "x{}" not in text


# ---- single rules, each by itself (the pages above often trip two rules at once)

@pytest.mark.parametrize("scheme", ["javascript", "vbscript", "livescript", "mocha", "jscript", "JScript"])
def test_every_script_scheme_is_taken_out_of_every_attribute(scheme):
    out = _fragment(f'<a href="{scheme}:x()">a</a><img src="{scheme}:x()"><p title="{scheme}:x()" lang="en">b</p>')
    assert scheme.lower() not in out.lower() and "<a>a</a>" in out and '<p lang="en">b</p>' in out


@pytest.mark.parametrize("attr", ["src", "background", "poster", "lowsrc", "dynsrc", "data", "codebase", "archive",
                                  "manifest", "icon", "srcset", "imagesrcset"])
def test_every_attribute_that_is_fetched_is_checked(attr):
    out = _fragment(f'<span {attr}="http://evil.example/x 1x" class="k">t</span>')
    assert out == '<span class="k">t</span>'
    for address in ("//evil.example/x", "\\\\evil.example\\x", "ht\ttp://evil.example/x", "file:///x", "ftp://e.example/x"):
        assert f" {attr}=" not in _fragment(f'<span {attr}="{address}">t</span>')
    assert f' {attr}="data:image/png;base64,AA=="' in _fragment(f'<span {attr}="data:image/png;base64,AA==">t</span>')
    assert f' {attr}="cid:logo"' in _fragment(f'<span {attr}="cid:logo">t</span>')
    assert f' {attr}="images/p.png"' in _fragment(f'<span {attr}="images/p.png">t</span>')


def test_a_srcset_is_dropped_when_any_picture_in_it_is_remote():
    assert "srcset" not in _fragment('<img srcset="a.png 1x, http://evil.example/b.png 2x">')
    assert "srcset" not in _fragment('<img srcset="data:image/png;base64,AA== 1x,\n //evil.example/b.png 2x">')
    assert "srcset" in _fragment('<img srcset="a.png 1x, b.png 2x">')


@pytest.mark.parametrize("kind", ["text/html", "application/xhtml+xml", "text/xml", "application/xml", "image/svg",
                                  "image/svg+xml", "text/javascript", "application/ecmascript", "text/xsl",
                                  "TEXT/HTML;base64"])
def test_a_link_to_a_data_page_that_could_run_is_taken_out(kind):
    out = _fragment(f'<a href="da\tta:{kind},x" title="t">a</a><form action="data:{kind},x"></form>'
                    f'<button formaction="data:{kind},x">b</button>')
    assert "data:" not in out and 'title="t">a</a>' in out
    assert _fragment('<a href="data:application/pdf;base64,AA==">pdf</a><a href="data:text/plain,hi">t</a>').count("data:") == 2


def test_a_style_with_nothing_to_take_out_is_left_as_written():
    css = "/* note */a{color:\\72ed;font-family:'Segoe UI'}  p{margin:0}/* end */"
    assert mail._clean_css(css) == css
    assert _fragment(f"<style>{css}</style>") == f"<style>{css}</style>"
    assert mail._clean_css("a{background:\\75rl(http://evil.example/x)}") == "a{background:none}"
    assert mail._clean_css("a{background:url('http://evil.example/x')}") == "a{background:none}"
    assert mail._clean_css("a{background:url( ' //evil.example/x ' )}") == "a{background:none}"


def test_an_old_style_comment_wrapper_still_works_in_a_style():
    out = _fragment("<style><!--\np{color:red}\n--></style>")
    assert "p{color:red}" in out and "\\3c" not in out and "<!--" not in out


def test_a_comment_that_ends_in_a_dash_ends_cleanly():
    assert htmltree.write(htmltree.parse("<!-- x --->")) == "<!-- x - -->"


def test_a_whole_page_gives_its_styles_and_its_body():
    styles, body = mail._body_html("<!DOCTYPE html><html><head><style>s{a:b}</style><title>t</title></head>"
                                   "<body class=c><p>x</p></body></html>")
    assert styles == "<style>s{a:b}</style>" and body == "<p>x</p>"
    assert mail._body_html("<p>no body</p>") == ("", "<p>no body</p>")
