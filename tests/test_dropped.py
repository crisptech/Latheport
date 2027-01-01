"""Formats 2.0 does not build (M16 16m, table-16h): Visio 2003-2010 (.vsd), Microsoft Works (.wps), CorelDRAW (.cdr) and
Publisher (.pub) as inputs, and .doc, .xls and .ppt as outputs; Apple's iWork files to anything but their preview; and
the pair with no writer yet (16n, decision B: .odg from .vsdx; the .pptx ones went when 16o's writer came). Since 2.0
took LibreOffice out (16n) each says so in one plain sentence, always, and never offers to install anything."""

import gc
import os
import sys

import pytest

from latheport import cli, engines, formats, pipeline, registry
from latheport.errors import (
    ConversionError,
    DroppedError,
    EngineMissingError,
    NoRouteError,
)

INPUTS = ("vsd", "wps", "cdr", "pub")
OUTPUTS = (("txt", "doc"), ("csv", "xls"), ("pptx", "ppt"))
SEVEN = [(s, "pdf") for s in INPUTS] + list(OUTPUTS)
NOT_YET = [("vsdx", "odg")]
WRITTEN_NOW = [("odp", "pptx"), ("odg", "pptx"), ("pps", "pptx"), ("ppt", "pptx"), ("vsdx", "pptx")]  # 16o


def _file(tmp_path, name, body=b"x" * 64):
    path = tmp_path / name
    path.write_bytes(body)
    return path


def _cli(path, target, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)  # as the built exe can have: no question can be asked
    code = cli.cmd_convert([path], target, False, str(path.parent / "out"), False)
    return code, capsys.readouterr().err


def _expect_sentence(src, dst, tmp_path, capsys, monkeypatch, want=None):
    """Converting src to dst fails with the table's sentence, from the library and from the command line."""
    want = want or formats.DROPPED_IN.get(src) or formats.DROPPED_OUT.get(dst)
    path = _file(tmp_path, f"f.{src}")
    with pytest.raises(ConversionError) as caught:
        pipeline.convert(path, dst, tmp_path / "o")
    assert isinstance(caught.value, DroppedError), f"{type(caught.value).__name__}: {caught.value}"
    assert str(caught.value) == want
    code, err = _cli(path, dst, capsys, monkeypatch)
    assert code == 1
    assert err.strip() == f"{path.name}: {want}"
    assert "is required" not in err and "not installed" not in err and "Install" not in err


# ---- the sentences

def test_the_table_names_exactly_the_four_inputs_and_the_three_outputs():
    assert set(formats.DROPPED_IN) == set(INPUTS)
    assert set(formats.DROPPED_OUT) == {"doc", "xls", "ppt"}


def test_an_input_says_what_it_is_and_why():
    assert formats.DROPPED_IN["vsd"] == (
        "Visio 2003-2010 files aren't supported in Latheport 2.0 (no description of the format was ever published).")
    assert formats.DROPPED_IN["wps"].startswith("Microsoft Works files aren't supported in Latheport 2.0")
    assert formats.DROPPED_IN["cdr"].startswith("CorelDRAW files aren't supported in Latheport 2.0")
    assert formats.DROPPED_IN["pub"].startswith("Publisher files aren't supported in Latheport 2.0")


def test_an_output_names_the_format_to_choose_instead():
    assert formats.DROPPED_OUT["doc"] == ".doc isn't written by Latheport 2.0: choose .docx, which every Word since 2007 opens."
    assert formats.DROPPED_OUT["xls"] == ".xls isn't written by Latheport 2.0: choose .xlsx, which every Excel since 2007 opens."
    assert formats.DROPPED_OUT["ppt"] == (
        ".ppt isn't written by Latheport 2.0: choose .pptx, which every PowerPoint since 2007 opens.")


OLD_NAME = "convert" + "all"  # what the program was called before 2.0


def test_no_message_has_a_dash_or_the_old_name():
    for text in [*formats.DROPPED_IN.values(), *formats.DROPPED_OUT.values(), *formats.NOT_YET.values()]:
        assert "—" not in text and "–" not in text and "--" not in text
        assert OLD_NAME not in text.lower() and "libreoffice" not in text.lower()


def test_the_formats_stay_detected_and_named():
    for fmt in INPUTS:
        assert formats.category(fmt) != "Other"
    assert formats.label("vsd") == "Visio 2003-2010"
    assert formats.label("cdr") == "CorelDRAW"


# ---- each one said plainly

@pytest.mark.parametrize("src,dst", SEVEN)
def test_each_of_the_seven_says_it_plainly(src, dst, tmp_path, capsys, monkeypatch):
    _expect_sentence(src, dst, tmp_path, capsys, monkeypatch)


@pytest.mark.parametrize("src,dst", SEVEN)
def test_the_seven_are_never_an_engine_error(src, dst, tmp_path):
    path = _file(tmp_path, f"f.{src}")
    with pytest.raises(DroppedError) as caught:
        pipeline.convert(path, dst, tmp_path / "o")
    assert not isinstance(caught.value, EngineMissingError)


@pytest.mark.parametrize("src,dst", SEVEN)
def test_the_plan_says_the_same_sentence(src, dst, tmp_path):
    with pytest.raises(DroppedError) as caught:
        pipeline.plan(_file(tmp_path, f"f.{src}"), dst)
    assert str(caught.value) == (formats.DROPPED_IN.get(src) or formats.DROPPED_OUT[dst])


@pytest.mark.parametrize("src,dst", SEVEN + NOT_YET)
def test_the_dropped_pairs_have_no_route_at_all(src, dst):
    assert registry.all_routes(src).get(dst) is None


def test_the_list_command_says_it_instead_of_nothing(tmp_path, capsys):
    cli.cmd_list([_file(tmp_path, "f.vsd")])
    out = capsys.readouterr().out
    assert formats.DROPPED_IN["vsd"] in out and "*" not in out and "needs an engine" not in out


def test_the_target_lists_leave_out_the_dropped_ones():
    assert "pdf" not in registry.targets("vsd")
    for src, dst in OUTPUTS + tuple(NOT_YET):
        assert dst not in registry.targets(src)
    assert "docx" in registry.targets("txt") and "xlsx" in registry.targets("csv") and "pdf" in registry.targets("pptx")
    assert "doc" not in registry.common_targets(["txt", "txt"])


def test_a_route_of_our_own_always_wins_over_a_sentence():
    """The sentence is asked only when there is no route, and every target list is every route. The pairs with both
    are a file put in an archive (any file can be: the "*" edges), and they convert."""
    both, said = [], 0
    for src in formats.FORMATS:
        routes = registry.all_routes(src)
        assert registry.targets(src).keys() == routes.keys()
        both += [(src, d) for d in routes if formats.dropped(src, d)]
        said += sum(1 for d in formats.FORMATS if d not in routes and d != src and formats.dropped(src, d))
    assert both, "the control: some pairs have a route and a sentence"
    for src, dst in both:
        assert formats.category(dst) == "Archive", (src, dst)
        assert registry.find_route(src, dst).dst == dst  # the route, not the sentence
    assert said > 500, "the control: sentences are there to be said"


def test_no_route_needs_libreoffice_and_nothing_offers_it():
    """2.0 took LibreOffice out (16n): no engine of that name, no edge that runs it."""
    registry._ensure_loaded()
    assert "libreoffice" not in engines.ENGINES
    assert not [e for es in registry._edges.values() for e in es if e.engine == "libreoffice"]


# ---- the pairs with no writer yet (16n, decision B)

def test_the_not_yet_table_is_exactly_the_one_pair():
    assert set(formats.NOT_YET) == set(NOT_YET)


@pytest.mark.parametrize("src,dst", WRITTEN_NOW)
def test_the_pairs_the_pptx_writer_took_out_have_a_route_and_no_sentence(src, dst):
    """16o: officeport writes .pptx, so these five are routes now, not sentences."""
    assert formats.dropped(src, dst) is None
    route = registry.find_route(src, dst)
    assert route.dst == dst and len(route.edges) == 1


@pytest.mark.parametrize("src,dst", NOT_YET)
def test_a_pair_with_no_writer_yet_says_what_to_choose(src, dst, tmp_path, capsys, monkeypatch):
    want = formats.NOT_YET[(src, dst)]
    assert want == "Latheport 2.0 can't write OpenDocument drawings (.odg) yet: choose PDF, SVG or PNG."
    assert {"pdf", "svg", "png"} <= set(registry.targets(src))
    _expect_sentence(src, dst, tmp_path, capsys, monkeypatch, want=want)


# ---- the window

@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtCore")
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    from latheport import gui
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    gc.collect()
    win = gui.Window()
    yield win
    win.close()


def test_the_window_says_the_sentence_for_a_dropped_input(window, tmp_path):
    window.set_files([_file(tmp_path, "f.vsd")])
    assert window.status.text() == formats.DROPPED_IN["vsd"]
    assert "pdf" not in window.picker.formats()


def test_the_picker_leaves_out_dropped_outputs(window, tmp_path):
    window.set_files([_file(tmp_path, "f.csv", b"a,b\n1,2\n")])
    shown = window.picker.formats()
    assert "xlsx" in shown and "xls" not in shown


def test_the_queue_says_the_sentence_and_does_not_ask_to_install(window, tmp_path):
    from latheport.gui import QueueEntry
    entry = QueueEntry([_file(tmp_path, "f.csv", b"a,b\n1,2\n")], "xls", {}, out_dir=tmp_path / "o")
    window.queue = [entry]
    window.next_in_queue()
    assert entry.state == "failed"
    assert entry.why == formats.DROPPED_OUT["xls"]


# ---- the controls: each check must be able to fail

def test_control_one_a_format_out_of_the_table_fails_the_check(monkeypatch, tmp_path, capsys):
    monkeypatch.delitem(formats.DROPPED_IN, "vsd")
    with pytest.raises(AssertionError):
        _expect_sentence("vsd", "pdf", tmp_path, capsys, monkeypatch)
    with pytest.raises(AssertionError):
        assert set(formats.DROPPED_IN) == set(INPUTS)


def test_control_two_without_the_sentence_a_bare_cant_convert_comes_back(monkeypatch, tmp_path, capsys):
    real = formats.dropped
    monkeypatch.setattr(registry, "dropped", lambda s, d: None if s == "vsd" else real(s, d))
    with pytest.raises(AssertionError):
        _expect_sentence("vsd", "pdf", tmp_path, capsys, monkeypatch)
    with pytest.raises(NoRouteError):
        registry.find_route("vsd", "pdf")
    code, err = _cli(_file(tmp_path, "g.vsd"), "pdf", capsys, monkeypatch)
    assert code == 1 and "Can't convert VSD to PDF" in err


def test_control_the_diff_of_the_route_table_can_see_a_change(monkeypatch):
    before = {s: {d: [e.dst for e in r.edges] for d, r in registry.all_routes(s).items()} for s in ("txt", "vsd")}
    registry._route_cache.clear()
    monkeypatch.setitem(registry._edges, "txt", [e for e in registry._edges["txt"] if e.dst != "docx"])
    after = {s: {d: [e.dst for e in r.edges] for d, r in registry.all_routes(s).items()} for s in ("txt", "vsd")}
    assert before != after
    registry._route_cache.clear()


# ---- Apple's iWork files: the preview is all there is

IWORK = {"pages": "Pages", "numbers": "Numbers", "key": "Keynote"}
KEPT = ("png", "jpg", "pdf")


def _iwork_pairs():
    """Every (src, dst) of an iWork file with no route, dst a format some edge makes (not a dropped output)."""
    registry._ensure_loaded()
    dsts = {e.dst for es in registry._edges.values() for e in es} - {registry.WILDCARD}
    return [(s, d) for s in IWORK for d in sorted(dsts)
            if d not in registry.all_routes(s) and d != s and d not in formats.DROPPED_OUT]


def test_an_iwork_file_says_it_reads_only_the_preview(tmp_path, capsys, monkeypatch):
    for src, name in IWORK.items():
        for dst in [d for s, d in _iwork_pairs() if s == src][:6]:
            want = f"Latheport 2.0 reads only the preview Apple saves in {name} files: choose PNG, JPG or PDF."
            with pytest.raises(DroppedError) as caught:
                pipeline.convert(_file(tmp_path, f"f.{src}"), dst, tmp_path / "o")
            assert str(caught.value) == want
    if capsys is None:
        return
    code, err = _cli(_file(tmp_path, "g.key"), "svg", capsys, monkeypatch)
    assert code == 1 and "Keynote files: choose PNG, JPG or PDF." in err and "Install" not in err


def test_every_iwork_pair_without_a_route_gives_the_sentence_and_png_jpg_pdf_do_not():
    pairs = _iwork_pairs()
    said = [(s, d) for s, d in pairs if "preview Apple saves" in (formats.dropped(s, d) or "")]
    assert said == pairs and len(said) >= 132  # 132: the pairs LibreOffice reached before 16n (inventory)
    for src in IWORK:
        for dst in KEPT:
            route = registry.find_route(src, dst)
            assert route.missing_engines == [] and formats.dropped(src, dst) is None
        assert not any(d in registry.targets(src) for s, d in said if s == src)


def test_the_iwork_sentence_has_no_dash_and_no_old_name():
    for src, name in IWORK.items():
        text = formats.dropped(src, "docx")
        assert text and "—" not in text and "--" not in text and OLD_NAME not in text.lower() and name in text


def test_control_three_the_iwork_sentence_out_of_the_table_fails_the_check(monkeypatch, tmp_path):
    monkeypatch.setattr(formats, "PREVIEW_ONLY", {})
    with pytest.raises((AssertionError, NoRouteError)):  # a bare "can't convert" is what comes back
        test_an_iwork_file_says_it_reads_only_the_preview(tmp_path, None, None)
    with pytest.raises(AssertionError):
        test_every_iwork_pair_without_a_route_gives_the_sentence_and_png_jpg_pdf_do_not()
