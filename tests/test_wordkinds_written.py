"""Word documents (.docx, .docm, .dotx), OpenDocument text and RTF into each other, written by officeport from its
document model (M16 16c-3): none won on the held-out documents against LibreOffice, so KINDS_MOVED holds only
Hangul and the others keep cost 2 (LibreOffice is no longer used, 16n); a file officeport refuses, or an officeport
that can't load, is refused with a sentence."""

import builtins

import officeport
import pytest

from latheport import registry
from latheport.converters import wordpages
from latheport.pipeline import convert

from .test_wordkinds import MAKE, _doc, _odt, _rtf
from .test_wordpages import _word

PAIRS = sorted(wordpages.KINDS)


def _source(tmp_path, src):
    if src in ("doc", "dot"):
        return _doc(tmp_path / f"a.{src}")
    if src in ("odt", "rtf"):
        return (_odt if src == "odt" else _rtf)(tmp_path / f"a.{src}")
    if src in wordpages.TEXT_KINDS:
        return MAKE[src](tmp_path / f"a.{src}")
    return _word(tmp_path / f"a.{src}", src)


def test_the_written_pairs_are_the_ones_measured_against_the_old_route():
    # 16c-3: on the held-out documents the writer beat the route these pairs took without LibreOffice (HTML through
    # bookport, or PDF rebuilt as text) on every look measure under both renderers; pinned here
    assert wordpages.KINDS == {("docx", "odt"), ("docm", "odt"), ("dotx", "odt"), ("odt", "docx"), ("docx", "rtf"),
                               ("docm", "rtf"), ("dotx", "rtf"), ("odt", "rtf"), ("rtf", "docx"), ("rtf", "odt"),
                               ("doc", "docx"), ("dot", "docx"),  # these two: 16f-2, no route at all without LibreOffice
                               # 16k: Hangul and WordPerfect into Word, OpenDocument text, RTF and plain text, which had
                               # no route without LibreOffice (and Hangul none with it: LibreOffice made 0 of 92)
                               *{(s, d) for s in ("hwp", "hwpx", "wpd") for d in ("docx", "odt", "rtf", "txt")}}


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_what_the_writer_does_not_keep_is_in_the_report(src, dst):
    lost = [x.text for e in registry.find_route(src, dst).edges for x in e.losses()]
    assert any("Comments" in x and "tracked changes" in x and "table of contents" in x for x in lost)
    assert any("Charts become drawings" in x for x in lost) == (dst == "rtf")
    assert not any("Headings keep their look" in x or "empty frames" in x for x in lost)  # kept since M24


MOVED = {(s, d) for s in ("hwp", "hwpx") for d in ("docx", "odt", "rtf", "txt")}


def test_only_hangul_moved_ahead_of_libreoffice():
    # the held-out results (CHANGELOG), pinned: moving a route is a decision. Hangul moved in 16k because LibreOffice
    # made none of these from the 23 held-out files
    assert wordpages.KINDS_MOVED == MOVED
    for src, dst in PAIRS:
        assert registry.find_route(src, dst).edges[0].cost == (1 if (src, dst) in MOVED else 2)


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_officeport_writes_the_pair(tmp_path, src, dst):
    assert [e.func for e in registry.find_route(src, dst).edges] == [wordpages.word_kinds]
    source = _source(tmp_path, src)
    original = officeport.read_document(source, kind=src)
    out = convert(source, dst, out_dir=tmp_path / "out", src_fmt=src)
    assert out.suffix == f".{dst}"
    words = [i.text for b in original.blocks for i in getattr(b, "items", []) if i.kind == "t"]
    if dst == "txt":  # officeport writes text but doesn't read it: each paragraph's words a line
        lines = out.read_text(encoding="utf-8").splitlines()
        assert words and all(w in lines for w in words), (words, lines)
        return
    back = officeport.read_document(out)
    assert words and [i.text for b in back.blocks for i in getattr(b, "items", []) if i.kind == "t"] == words


@pytest.mark.parametrize(("src", "dst"), [("docx", "odt"), ("odt", "docx"), ("docx", "rtf"), ("rtf", "docx"), ("doc", "docx")])
def test_a_file_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path, src, dst):
    from latheport.errors import ConversionError
    from latheport.formats import label

    def refuse(*a, **k):
        raise officeport.OfficeportError("The document is damaged (KeyError)")

    monkeypatch.setattr(officeport, "write_document", refuse)
    out = tmp_path / f"out.{dst}"
    with pytest.raises(ConversionError) as caught:
        wordpages.word_kinds(_source(tmp_path, src), out, src, dst)
    assert str(caught.value) == f"Couldn't read this {label(src)} file: the document is damaged (KeyError)"
    assert not out.exists()


def test_an_officeport_that_cannot_load_says_so(monkeypatch, tmp_path):
    from latheport.errors import ConversionError
    real_import = builtins.__import__

    def broken(name, *a, **k):
        if name == "officeport":
            raise OSError("[WinError 126] typeport.dll could not be loaded")
        return real_import(name, *a, **k)

    source = _source(tmp_path, "docx")
    monkeypatch.setattr(builtins, "__import__", broken)
    with pytest.raises(ConversionError, match="^Word and OpenDocument files can't be written: .*typeport.dll"):
        wordpages.word_kinds(source, tmp_path / "a.odt", "docx", "odt")


@pytest.mark.parametrize("src", ["doc", "dot"])
def test_a_word_97_file_becomes_a_docx(tmp_path, src):
    # 16f-2: written out so that taking the edge out of KINDS fails it (the parametrized tests above would just vanish)
    route = registry.find_route(src, "docx")
    assert [e.func for e in route.edges] == [wordpages.word_kinds] and [e.cost for e in route.edges] == [2]
    source = _doc(tmp_path / f"a.{src}")
    out = convert(source, "docx", out_dir=tmp_path / "out", src_fmt=src)
    words = [i.text for b in officeport.read_document(source, kind=src).blocks for i in getattr(b, "items", []) if i.kind == "t"]
    back = officeport.read_document(out)
    assert words and [i.text for b in back.blocks for i in getattr(b, "items", []) if i.kind == "t"] == words
