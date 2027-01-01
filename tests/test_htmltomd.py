"""HTML to Markdown (latheport/htmltomd.py, used by html_to_markdown): each rule has a page and the Markdown it
must give. The expected text was read through by eye (headings, lists, tables, links, escapes); a change that
moves any of it fails here."""

import pytest

from latheport import htmltomd, htmltree

CASES = [
    ('headings',
     '<h1>T <em>x</em></h1><h2>  spaced   out </h2><h3></h3><h4>d</h4><h5>e</h5><h6>f</h6>',
     '# T *x*\n\n## spaced out\n\n#### d\n\n##### e\n\n###### f\n'),
    ('paragraphs',
     '<h1>T</h1><p>para one</p><p>para two</p>text after<div>div <b>text</b></div>',
     '# T\n\npara one\n\npara two\n\ntext after\n\ndiv **text**\n'),
    ('emphasis',
     '<p>a <b>bold</b> <strong>strong</strong> <i>it</i> <em>em</em> <s>s</s> <del>d</del> <u>u</u> <sub>s</sub> <sup>p</sup></p>',
     'a **bold** **strong** *it* *em* ~~s~~ ~~d~~ u s p\n'),
    ('emphasis spaces',
     '<p><b>bold </b>next <b> lead</b> <i></i><b> </b>x</p>',
     '**bold** next  **lead**  x\n'),
    ('emphasis nested',
     '<strong><em>both</em></strong> <em><strong>both2</strong></em>',
     '***both*** ***both2***\n'),
    ('escapes',
     '<p>a*b_c *x* _y_ snake_case [t](u) `c` ~~s~~ 1 &lt;b&gt; &lt;/p&gt; &amp;amp; \\ \\* a &lt; b</p>',
     'a\\*b_c \\*x\\* \\_y\\_ snake_case [t\\](u) \\`c\\` \\~\\~s\\~\\~ 1 \\<b> \\</p> \\&amp; \\ \\\\\\* a < b\n'),
    ('line starts',
     '<p>*start</p><p># head</p><p>- dash</p><p>+ plus</p><p>&gt; quote</p><p>1. one</p><p>2) two</p><p>---</p><p>===</p><p>```</p><p>#hashtag</p><p>-5 degrees</p>',
     '\\*start\n\n\\# head\n\n\\- dash\n\n\\+ plus\n\n\\> quote\n\n1\\. one\n\n2\\) two\n\n\\---\n\n\\===\n\n\\`\\`\\`\n\n#hashtag\n\n-5 degrees\n'),
    ('line start inside paragraph',
     '<p>line one\n- not a list\n# not a heading</p>',
     'line one\n\\- not a list\n\\# not a heading\n'),
    ('whitespace',
     '<p>  lots   of\n\n whitespace\t here  </p><p>x</p>\n\n\n<p>y</p>',
     'lots of\nwhitespace here\n\nx\n\ny\n'),
    ('nbsp kept',
     '<p>&nbsp;a&nbsp;b</p>',
     '\xa0a\xa0b\n'),
    ('ul nested',
     '<ul><li>a</li><li>b<ul><li>c<ul><li>d</li></ul></li></ul></li></ul>',
     '- a\n- b\n  - c\n    - d\n'),
    ('ol nested',
     '<ol><li>a</li><li>b<ol><li>c</li></ol></li></ol>',
     '1. a\n2. b\n   1. c\n'),
    ('ol start and wide numbers',
     "<ol start='9'><li>a</li><li>b<ul><li>c</li></ul></li><li>d</li></ol>",
     '9. a\n10. b\n    - c\n11. d\n'),
    ('loose item',
     '<ul><li><p>para</p><p>two</p></li><li>x</li></ul>',
     '- para\n\n  two\n- x\n'),
    ('list then text',
     '<p>x</p><ul><li>a</li></ul>text after<ol><li>two</li></ol>',
     'x\n\n- a\n\ntext after\n\n1. two\n'),
    ('list whitespace and empty item',
     '<ul>\n  <li>\n    a\n  </li>\n  <li></li>\n  <li>\n    b\n  </li>\n</ul>',
     '- a\n- b\n'),
    ('list in list',
     '<ul><ul><li>nested without li</li></ul></ul><ul><li>a</li><ul><li>b</li></ul></ul>',
     '- nested without li\n\n- a\n  - b\n'),
    ('stray li',
     '<li>stray</li>',
     '- stray\n'),
    ('link',
     '<a href=\'http://x.example/p?a=1&amp;b=2\' title=\'tt "q"\'>link text</a> <a href=\'x\'>  spaced  </a>after',
     '[link text](http://x.example/p?a=1&b=2 "tt \\"q\\"")  [spaced](x) after\n'),
    ('link odd addresses',
     "<a href='a b(c)'>sp</a> <a href='a(b'>paren</a> <a href='a(b)'>ok</a> <a href=''>none</a> <a>bare</a> <a href='x'></a>",
     '[sp](<a b(c)>) [paren](<a(b>) [ok](a(b)) none bare\n'),
    ('autolink',
     "<a href='http://x.example/'>http://x.example/</a> <a href='rel/path'>rel/path</a>",
     '<http://x.example/> [rel/path](rel/path)\n'),
    ('link scripted',
     "<a href='javascript:alert(1)'>js</a> <a href=' JaVa\tScRiPt:x'>js2</a> <a href='mailto:a@b.example'>mail</a>",
     'js js2 [mail](mailto:a@b.example)\n'),
    ('link with picture',
     "<a href='http://x.example/'><img src='i.png' alt='pic'></a>",
     '[![pic](i.png)](http://x.example/)\n'),
    ('link text blocks',
     "<a href='http://x.example/'><div>one</div><div>two</div></a>",
     '[one two](http://x.example/)\n'),
    ('image',
     "<img src='a.png' alt='alt [x]' title='ti'> <img src='b c.png'> <img alt='no src'> <img src='data:image/png;base64,AAAA' alt='d'>",
     '![alt \\[x\\]](a.png "ti") ![](<b c.png>) no src ![d](data:image/png;base64,AAAA)\n'),
    ('br',
     '<p>one<br>two<br/>three<br></p><p>a</p><br><p>b</p>',
     'one  \ntwo  \nthree\n\na\n\nb\n'),
    ('hr',
     '<hr><p>x</p><hr/>',
     '---\n\nx\n\n---\n'),
    ('blockquote',
     '<blockquote><p>q1</p><p>q2</p></blockquote><blockquote>plain <b>b</b><blockquote>nested</blockquote></blockquote>',
     '> q1\n>\n> q2\n\n> plain **b**\n>\n> > nested\n'),
    ('pre',
     "<pre>line1\n  line2\n</pre><pre><code class='language-python'>def f():\n    return 1\n</code></pre>",
     '```\nline1\n  line2\n```\n\n```python\ndef f():\n    return 1\n```\n'),
    ('pre with fences',
     '<pre>a\n```\nb\n````\n</pre>',
     '`````\na\n```\nb\n````\n`````\n'),
    ('pre keeps markup as text',
     '<pre>x &lt;b&gt;y&lt;/b&gt; <b>bold</b>\n<br>z</pre>',
     '```\nx <b>y</b> bold\n\nz\n```\n'),
    ('inline code',
     '<p>inline <code>code</code> and <code>a`b</code> <kbd>k</kbd> <samp>s</samp> <code>`x`</code> <code>  </code> <code>a\nb</code></p>',
     'inline `code` and ``a`b`` `k` `s` `` `x` ``  `a b`\n'),
    ('table header',
     '<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>',
     '| a | b |\n| --- | --- |\n| 1 | 2 |\n'),
    ('table sections and short rows',
     '<table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr><tr><td>3</td></tr></tbody><tfoot><tr><td>f</td></tr></tfoot></table>',
     '| a | b |\n| --- | --- |\n| 1 | 2 |\n| 3 |  |\n| f |  |\n'),
    ('table without header',
     '<table><tr><td>a</td><td>b</td></tr><tr><td>1</td><td>2</td></tr></table>',
     '|  |  |\n| --- | --- |\n| a | b |\n| 1 | 2 |\n'),
    ('table colspan',
     "<table><tr><th colspan=2>a</th></tr><tr><td>1</td><td>2</td></tr><tr><td colspan='x'>3</td></tr></table>",
     '| a |  |\n| --- | --- |\n| 1 | 2 |\n| 3 |  |\n'),
    ('table cells',
     "<table><tr><td>p|ipe</td><td>x<br>y</td><td><p>para</p><ul><li>item</li></ul></td><td><a href='u'>l</a> <b>b</b></td></tr></table>",
     '|  |  |  |  |\n| --- | --- | --- | --- |\n| p\\|ipe | x y | para item | [l](u) **b** |\n'),
    ('table caption',
     '<table><caption>cap</caption><tr><th>a</th></tr><tr><td>1</td></tr></table>',
     'cap\n\n| a |\n| --- |\n| 1 |\n'),
    ('table empty',
     '<table></table><p>after</p><table><tr></tr></table>',
     'after\n'),
    ('dl',
     '<dl><dt>term</dt><dd>def</dd><dd>def two</dd><dt>t2</dt><dd>d2</dd></dl>',
     'term\n:   def\n:   def two\n\nt2\n:   d2\n'),
    ('read through',
     "<span>span one</span><span> span two</span><center>c</center><font color='red'>f</font><article><section><header>H</header><footer>F</footer></section></article>",
     'span one span two\n\nc\n\nf\n\nH\n\nF\n'),
    ('not content',
     '<html><head><title>T</title><style>b{}</style></head><body><p>b</p><script>alert(1)</script><style>x{}</style><!-- c --></body></html>',
     'b\n'),
    ('heading breaks and hash',
     '<h1>a<br>b</h1><h2>c #</h2><h3>d ##</h3>',
     '# a b\n\n## c \\#\n\n### d \\##\n'),
    ('ol directly in ol',
     '<ol><li>a</li><ol><li>b</li></ol></ol>',
     '1. a\n   1. b\n'),
    ('pre starts on its own line',
     '<pre>\nfirst\nsecond</pre>',
     '```\nfirst\nsecond\n```\n'),
    ('table colspan widest',
     '<table><tr><td colspan=3>a</td></tr><tr><td>1</td></tr></table>',
     '|  |  |  |\n| --- | --- | --- |\n| a |  |  |\n| 1 |  |  |\n'),
    ('dl starting with dd',
     '<dl><dd>orphan</dd><dt>t</dt></dl>',
     ':   orphan\n\nt\n'),
    ('quote tag',
     '<q>quote</q>',
     '"quote"\n'),
]



def to_md(html: str) -> str:
    root = htmltree.parse(html)
    return htmltomd.to_markdown(root.find("body") or root)


@pytest.mark.parametrize(("name", "html", "want"), CASES, ids=[c[0] for c in CASES])
def test_the_page_gives_this_markdown(name, html, want):
    assert to_md(html) == want


def test_every_rule_page_gives_something():
    """The control: no page above comes out empty because it was misread."""
    assert all(want.strip() for name, _, want in CASES if name != "table empty") and len(CASES) >= 40


def test_a_very_deep_page_is_read_without_running_out_of_stack():
    page = "<div>" * 5000 + "<p>deep <b>text</b> *</p>" + "</div>" * 5000
    out = to_md(page)
    assert "deep" in out and "text" in out and "\\*" in out
    nested = "<ul>" * 3000 + "<li>x</li>" + "</ul>" * 3000
    assert "x" in to_md(nested)
    quotes = "<blockquote>" * 3000 + "q" + "</blockquote>" * 3000
    assert "q" in to_md(quotes)


def test_markdown_made_from_a_hostile_page_holds_no_live_html_or_script_link():
    page = ("<p>&lt;script&gt;alert(1)&lt;/script&gt; &lt;img src=x onerror=a()&gt;</p><script>alert(1)</script>"
            "<a href=\"javascript:alert(1)\">click</a><a href=\"j&#x61;vascript:alert(1)\">two</a><iframe src=x>gone</iframe>")
    out = to_md(page)
    assert "\\<script>" in out and "\\<img" in out and "javascript" not in out.lower()
    assert "click" in out and "two" in out
    assert "<script" not in out.replace("\\<script", "") and "<img" not in out.replace("\\<img", "")


def test_a_page_with_no_body_is_read_whole_and_head_is_left_out():
    assert to_md("<head><title>T</title></head><p>one</p>") == "one\n"
    assert to_md("") == "\n"
    assert to_md("plain words") == "plain words\n"


def test_the_converter_writes_the_file(tmp_path):
    from latheport.converters import markup
    src = tmp_path / "p.html"
    src.write_text("<html><head><style>x{}</style></head><body><h2>Hi</h2><p>A <a href='https://example.com'>link</a>"
                   "</p></body></html>", encoding="utf-8")
    dst = tmp_path / "p.md"
    markup.html_to_markdown(src, dst, "html", "md")
    assert dst.read_text(encoding="utf-8") == "## Hi\n\nA [link](https://example.com)\n"


def test_equations_become_tex_and_money_stays_money():
    ns = 'xmlns="http://www.w3.org/1998/Math/MathML"'
    half = "<mfrac><mi>a</mi><mn>2</mn></mfrac>"
    assert to_md(f'<p><math {ns} display="block">{half}</math></p>') == "$$\\frac{a}{2}$$\n"
    assert to_md(f"<p>It costs $5, so <math {ns}>{half}</math> &amp; $6.</p>") == "It costs \\$5, so $\\frac{a}{2}$ & \\$6.\n"
    assert to_md("<p>It costs $5 or $6.</p>") == "It costs $5 or $6.\n"  # no equations: nothing to tell apart
    bars = f'<math {ns} display="block"><mo>|</mo><mi>x</mi><mo>|</mo></math>'
    row = to_md(f"<table><tr><th>A</th><th>B</th></tr><tr><td>{bars}</td><td>2</td></tr></table>").splitlines()[-1]
    assert row.count("|") == 3 and row.count("\\vert") == 2 and "$$" not in row  # its bars don't end the cell


def test_a_word_equation_reaches_markdown_and_comes_back(tmp_path):
    import zipfile

    from latheport.converters import markup
    w, m = "http://schemas.openxmlformats.org/wordprocessingml/2006/main", "http://schemas.openxmlformats.org/officeDocument/2006/math"
    rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    said = "<m:f><m:num><m:r><m:t>a</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f>"
    src = tmp_path / "e.docx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
                   'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{rel}"><Relationship Id="r1" Target="word/document.xml" '
                   'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/></Relationships>')
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}" xmlns:m="{m}"><w:body><w:p><m:oMathPara><m:oMath>{said}</m:oMath></m:oMathPara></w:p>'
                   f'<w:p><w:r><w:t xml:space="preserve">so </w:t></w:r><m:oMath>{said}</m:oMath></w:p></w:body></w:document>')
    markup.docx_to_html(src, tmp_path / "e.html", "docx", "html")
    markup.html_to_markdown(tmp_path / "e.html", tmp_path / "e.md", "html", "md")
    assert (tmp_path / "e.md").read_text(encoding="utf-8") == "$$\\frac{a}{2}$$\n\nso $\\frac{a}{2}$\n"


@pytest.mark.parametrize("page", [
    "<table><tr><th>a<th>b<tr><td>1<td>2</table>",
    "<table><tr><th>a<th>b<tr><td><p>1<td>2</table>",
    "<table><thead><tr><th>a<th>b</thead><tbody><tr><td>1<td>2</tbody></table>",
    "<table><thead><tr><th>a<th>b<tbody><tr><td>1<td>2</table>",
])


def test_optional_table_end_tags(page):
    closed = "<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>"
    assert to_md(page) == to_md(closed)


def test_inner_rows_do_not_close_the_outer_cell():
    page = "<table><tr><td><table><tr><td>x<td>y</table><td>z</table>"
    outer = htmltree.parse(page).find("tr")
    assert [cell.text() for cell in outer.children] == ["xy", "z"]
