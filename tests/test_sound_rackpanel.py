"""The rack panel's cards: every effect can be added, moved, taken out and shown again as it was."""

from __future__ import annotations

import dataclasses

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QCheckBox

from latheport.sound import effects as ef
from latheport.sound import eq, presets
from latheport.sound import rack as fx
from latheport.sound import rackpanel as rp
from tests.test_sound_window import app  # noqa: F401 - fixture


@pytest.fixture
def panel(app):  # noqa: F811
    p = rp.RackPanel()
    p.resize(1100, 260)
    p.show()
    p.said = []
    p.changed.connect(p.said.append)
    yield p
    p.close()


def kinds(panel):
    return [type(f) for f in panel.rack]


def test_every_effect_has_a_card_and_a_name_in_the_menu(panel):
    assert set(rp.CONTROLS) == set(fx.KINDS.values())
    menu = [a.text() for a in panel.add_menu().actions()]
    assert len(menu) == 9 and menu[0] == "Equaliser" and "Reverb" in menu
    for kind, (_title, _word, rows) in rp.CONTROLS.items():
        panel.add(kind)
        assert panel.rack[-1] == kind() and panel.said[-1] is panel.rack, kind  # as it starts, and on
        names = {f.name for f in dataclasses.fields(kind)} - {"on", "bands", "gains", "knee_db", "lookahead_ms"}
        assert names == {r[0] for r in rows}  # every setting has a control
    assert len(panel.cards) == 12 and panel.summary().endswith("gate, de-esser, delay, reverb, stereo")


@pytest.mark.parametrize("kind", rp.CONTROLS)
def test_each_control_changes_its_own_setting(panel, kind):
    panel.add(kind)
    card = panel.cards[-1]
    for name, w in card.fields.items():
        was = panel.rack[-1]
        if isinstance(w, QCheckBox):
            w.click()
            value = not getattr(was, name)
        else:
            assert w.minimum() <= getattr(kind(), name) <= w.maximum()
            value = w.minimum() if getattr(was, name) != w.minimum() else w.maximum()
            w.setValue(value)
        assert panel.rack[-1] == dataclasses.replace(was, **{name: value})
    if kind is ef.Graphic:
        card.sliders[3].setValue(45)
        assert panel.rack[-1].gains == (0, 0, 0, 4.5, 0, 0, 0, 0, 0, 0)


def test_cards_move_and_go_and_the_sound_follows_their_order(panel):
    panel.add(ef.Delay)
    d = panel.cards[-1]
    d.fields["time_ms"].setValue(100)
    panel.shift(d, -1)
    panel.shift(d, -1)
    assert kinds(panel) == [fx.EQ, ef.Delay, fx.Compress, fx.Limit] and panel.said[-1][1].time_ms == 100
    panel.shift(d, -5)
    assert kinds(panel)[0] is ef.Delay
    assert not panel.card_menu(d).actions()[0].isEnabled() and panel.card_menu(d).actions()[1].isEnabled()
    panel.take_out(d)
    assert kinds(panel) == [fx.EQ, fx.Compress, fx.Limit] and panel.said[-1] is panel.rack
    for c in list(panel.cards):
        panel.take_out(c)
    assert panel.rack == () and panel.summary() == ""


def test_a_loaded_rack_comes_back_exactly_and_says_nothing(panel):
    rack = (ef.Reverb(decay_s=2.5), fx.EQ((eq.Band("highpass", 80.0, q=0.7), eq.Band("peaking", 900.0, -3.0, q=4.0))),
            fx.Compress(knee_db=2.0, ratio=6.0), ef.Stereo(swap=True, on=False),
            ef.Graphic(gains=(1.0, 2.0, 3.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.5)))
    panel.load(rack, 48000)
    assert panel.rack == rack and not panel.said
    cards = panel.cards
    panel.load(rack[:1] + rack[1:], 48000)
    assert panel.cards is cards  # the same cards, so a knob being turned isn't pulled away
    cards[2].fields["ratio"].setValue(3.0)
    assert panel.rack[2] == fx.Compress(knee_db=2.0, ratio=3.0) and panel.rack[1] == rack[1]  # the rest as loaded
    panel.load((), 48000)
    assert kinds(panel) == [fx.EQ, fx.Compress, fx.Limit] and not fx.active(panel.rack)


def test_all_off_is_one_change_and_keeps_the_settings(panel):
    panel.add(ef.Gate)
    panel.cards[-1].fields["hold_ms"].setValue(200)
    panel.said.clear()
    panel.all_off()
    assert len(panel.said) == 1 and not fx.active(panel.rack) and panel.rack[-1].hold_ms == 200


def test_racks_are_kept_by_name(panel, tmp_path):
    ini = tmp_path / "s.ini"
    panel.settings = QSettings(str(ini), QSettings.IniFormat)

    def entries(menu):
        return {a.text(): a for a in menu.actions() if a.text()}
    assert list(entries(panel.kept_menu())) == [*presets.OURS, "Keep this rack…"]
    assert not entries(panel.kept_menu())["Keep this rack…"].isEnabled()  # nothing is on
    for name, rack in presets.ours().items():
        menu = panel.kept_menu()
        entries(menu)[name].trigger()
        assert panel.rack == rack and panel.said[-1] == rack and fx.active(rack), name
    mine = (ef.Delay(time_ms=120.0), ef.Reverb(decay_s=3.0))
    panel.load((*mine, fx.Limit(on=False)), 48000)
    panel.ask_name = lambda: ""
    panel.keep()
    assert presets.read(panel.settings) == {}
    panel.ask_name = lambda: "Écho"
    panel.keep()
    panel.settings.sync()
    again = QSettings(str(ini), QSettings.IniFormat)
    assert presets.read(again) == {"Écho": mine}  # what was off is left out
    assert presets.names(again) == [*presets.OURS, "Écho"]
    assert presets.find("Écho", again) == mine and presets.find("Hall", again) == presets.ours()["Hall"]
    assert presets.find("gone", again) is None
    panel.load((), 48000)
    menu = panel.kept_menu()
    entries(menu)["Écho"].trigger()
    assert panel.rack == mine
    again.setValue(presets.KEY, '{"New": [{"kind": "from the future"}], "Bad": 3, "Ok": [{"kind": "limiter"}]}')
    assert presets.read(again) == {"Ok": (fx.Limit(),)}
    presets.forget(again, "Ok")
    panel.ask_name = lambda: "Hall"  # a name of Latheport's own stays Latheport's
    panel.keep()
    panel.settings.sync()
    again.sync()
    assert presets.read(again).keys() == {"Hall (mine)"}
    presets.forget(again, "Hall (mine)")
    assert presets.read(again) == {} and "from the future" in str(again.value(presets.KEY))  # kept for that version
    again.setValue(presets.KEY, "nonsense")
    assert presets.read(again) == {}
