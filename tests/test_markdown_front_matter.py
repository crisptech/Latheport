import pytest

from latheport import htmltree
from latheport.pipeline import convert


def _page(tmp_path, text):
    source = tmp_path / "report.md"
    source.write_bytes(text.encode("utf-8"))
    output = convert(source, "html", out_dir=tmp_path / "out")
    return htmltree.parse(output.read_text(encoding="utf-8"))


def _title(page):
    return page.find("title").text()


def _authors(page):
    return [tag.get("content") for tag in page.find("head").find_all("meta") if tag.get("name") == "author"]


def _body(page):
    return page.find("body").text().replace("\n", "")


def test_front_matter_sets_page_metadata_and_leaves_the_body_to_markdown(tmp_path):
    page = _page(tmp_path, '---\r\ntitle: "Maps & <Routes>"\r\nauthor: \'Sam "Lee"\'\r\n---\r\n\r\n# Hello\r\n\r\nText.')

    assert _title(page) == "Maps & <Routes>"
    assert _authors(page) == ['Sam "Lee"']
    assert _body(page) == "HelloText."
    assert page.find("h1").text() == "Hello"


@pytest.mark.parametrize("authors", [
    '["Ann & Co.", \'Bob "Lee"\']',
    '\n  - Ann & Co.\n  - Bob "Lee"',
])


def test_author_list_becomes_one_escaped_meta_tag(tmp_path, authors):
    page = _page(tmp_path, f"---\nauthor: {authors}\n---\n# Hello")

    assert _authors(page) == ['Ann & Co., Bob "Lee"']
    assert _body(page) == "Hello"


def test_author_without_title_keeps_the_file_name(tmp_path):
    page = _page(tmp_path, "---\nauthor: Sam\n---\n# Hello")

    assert _title(page) == "report"
    assert _authors(page) == ["Sam"]
    assert page.find("hr") is None


@pytest.mark.parametrize("text", [
    "---\n\nHello",
    "---\n\nHello\n\n---\n",
    "Hello\n\n---\n\ntitle: Example\n\n---\n",
    "---\ntitle: [unclosed\n\n---\n\nHello",
])


def test_ordinary_markdown_is_preserved(tmp_path, text):
    page = _page(tmp_path, text)

    assert _title(page) == "report"
    assert _authors(page) == []
    assert len(list(page.find_all("hr"))) == text.count("---")
    assert "Hello" in _body(page)
