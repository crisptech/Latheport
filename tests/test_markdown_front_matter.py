import pytest
from bs4 import BeautifulSoup

from latheport.pipeline import convert


def _page(tmp_path, text):
    source = tmp_path / "report.md"
    source.write_bytes(text.encode("utf-8"))
    output = convert(source, "html", out_dir=tmp_path / "out")
    return BeautifulSoup(output.read_text(encoding="utf-8"), "html.parser")


def test_front_matter_sets_page_metadata_and_leaves_the_body_to_markdown(tmp_path):
    page = _page(tmp_path, '---\r\ntitle: "Maps & <Routes>"\r\nauthor: \'Sam "Lee"\'\r\n---\r\n\r\n# Hello\r\n\r\nText.')

    assert page.title.string == "Maps & <Routes>"
    assert page.head.find("meta", attrs={"name": "author"})["content"] == 'Sam "Lee"'
    assert page.body.get_text(strip=True) == "HelloText."
    assert page.body.h1.string == "Hello"


@pytest.mark.parametrize("authors", [
    '["Ann & Co.", \'Bob "Lee"\']',
    '\n  - Ann & Co.\n  - Bob "Lee"',
])
def test_author_list_becomes_one_escaped_meta_tag(tmp_path, authors):
    page = _page(tmp_path, f"---\nauthor: {authors}\n---\n# Hello")

    tags = page.head.find_all("meta", attrs={"name": "author"})
    assert [tag["content"] for tag in tags] == ['Ann & Co., Bob "Lee"']
    assert page.body.get_text(strip=True) == "Hello"


def test_author_without_title_keeps_the_file_name(tmp_path):
    page = _page(tmp_path, "---\nauthor: Sam\n---\n# Hello")

    assert page.title.string == "report"
    assert page.head.find("meta", attrs={"name": "author"})["content"] == "Sam"
    assert page.body.find("hr") is None


@pytest.mark.parametrize("text", [
    "---\n\nHello",
    "---\n\nHello\n\n---\n",
    "Hello\n\n---\n\ntitle: Example\n\n---\n",
    "---\ntitle: [unclosed\n\n---\n\nHello",
])
def test_ordinary_markdown_is_preserved(tmp_path, text):
    page = _page(tmp_path, text)

    assert page.title.string == "report"
    assert page.head.find("meta", attrs={"name": "author"}) is None
    assert len(page.body.find_all("hr")) == text.count("---")
    assert "Hello" in page.body.get_text()
