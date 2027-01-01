"""Convert's Effects: a rack kept by name in the sound editor, over any sound or video that is converted."""

from __future__ import annotations

import subprocess

import numpy as np
import pytest
from PySide6.QtCore import QSettings

from latheport import engines, options, pipeline, registry
from latheport.assurance import Report, _ffprobe
from latheport.converters import media
from latheport.errors import ConversionError
from latheport.sound import effects as ef
from latheport.sound import model, presets
from latheport.sound import rack as fx
from tests.test_av_tools import FFMPEG, make, needs_ffmpeg
from tests.test_sound_window import app  # noqa: F401 - fixture

HALF = (ef.Stereo(gain_db=-12.0),)


@pytest.fixture
def kept(tmp_path, monkeypatch):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    monkeypatch.setattr(presets, "store", lambda: s)
    presets.keep(s, "Softer", HALF)
    return s


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    d = tmp_path_factory.mktemp("rack")
    tone = ("-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100:duration=6")
    return {
        "song": make(d / "song.mp3", *tone, "-ac", "2", "-b:a", "256k", "-metadata", "title=Écho", "-metadata", "artist=A"),
        "wav": make(d / "t.wav", *tone, "-ac", "2"),
        "six": make(d / "six.flac", "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=8000:duration=2", "-ac", "6"),
        "film": make(d / "film.mp4", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30000/1001", "-itsoffset", "1.5",
                     *tone, "-t", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"),
        "mute": make(d / "mute.mkv", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-t", "1", "-c:v", "libx264"),
    }


def level(path, a=0.0, b=None):
    """dBFS of the sound from a to b seconds, read with the first moment of the file at 0."""
    said = subprocess.run([engines.require("ffmpeg"), "-v", "error", "-i", str(path), "-vn", "-af",
                           "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                          capture_output=True, check=True).stdout
    x = np.frombuffer(said, "<f4")[round(a * 48000):None if b is None else round(b * 48000)].astype(np.float64)
    return 10 * np.log10((x ** 2).mean() + 1e-20)


def probe(path, what):
    return subprocess.run([_ffprobe(), "-v", "error",
                           "-count_frames", "-show_entries", what, "-of", "default=nw=1:nk=1", str(path)],
                          capture_output=True, check=True, text=True, encoding="utf-8").stdout.split("\n")


def test_the_setting_takes_a_racks_name(kept):
    st = options.SETTINGS["rack"]
    assert st.check("Clear voice") == "Clear voice" and st.check(" softer ") == "Softer"
    with pytest.raises(ValueError, match="Softer"):
        st.check("Underwater")
    assert options.rack_names() == [*presets.OURS, "Softer"]
    presets.forget(kept, "Softer")
    assert options.readable({"rack": "Softer", "bitrate": 128}) == {"bitrate": 128}
    assert options.readable({"quality": 500}) == {"quality": 500}  # another bad value is clean's to refuse


def test_sound_and_video_take_effects_and_pictures_do_not():
    for a, b, has in (("mp3", "mp3", True), ("wav", "flac", True), ("mp4", "mp4", True), ("mp4", "mp3", True),
                      ("png", "jpg", False), ("mp4", "gif", False)):
        assert ("rack" in registry.find_route(a, b).settings) is has, (a, b)


@needs_ffmpeg
@pytest.mark.parametrize("to", ["mp3", "flac", "m4a"])
def test_a_song_goes_through_the_rack_and_keeps_its_tags(files, kept, tmp_path, to):
    report = Report()
    out = pipeline.convert(files["song"], to, tmp_path, report=report, options={"rack": "Softer"})
    assert level(out, 1, 5) - level(files["song"], 1, 5) == pytest.approx(-12, abs=0.2)
    tags = probe(out, "format_tags=title,artist:stream_tags=title,artist")
    assert "Écho" in tags and "A" in tags
    assert any("Softer" in n for n in report.notes)
    plain = pipeline.convert(files["song"], to, tmp_path / "plain")
    assert media.probe(out)["duration"] == pytest.approx(media.probe(plain)["duration"], abs=0.03)


@needs_ffmpeg
def test_it_is_the_editors_own_sound(files, kept, tmp_path):
    out = pipeline.convert(files["wav"], "flac", tmp_path, options={"rack": "Louder, no peaks"})
    tl = model.Timeline(model.open_source(files["wav"], tmp_path / "s"))
    want = np.concatenate(list(fx.stream(tl, 0, len(tl), presets.ours()["Louder, no peaks"])))
    got = model.open_source(out, tmp_path / "s")
    got = np.asarray(got.frames, np.float64) * got.scale
    assert got.shape == want.shape and np.abs(got - want).max() <= 1.01 / 32768


@needs_ffmpeg
def test_a_video_keeps_its_picture_and_its_step(files, kept, tmp_path):
    out = pipeline.convert(files["film"], "mp4", tmp_path, options={"rack": "Softer"})
    plain = pipeline.convert(files["film"], "mp4", tmp_path / "plain")
    what = "stream=codec_type,r_frame_rate,nb_read_frames"
    got, want = probe(out, what), probe(plain, what)
    assert got[:3] == want[:3]  # the picture: as many frames at the same rate
    assert level(out, 0, 1.4) < -60  # the sound starts 1.5 s in, as before
    assert level(out, 2, 5) - level(files["film"], 2, 5) == pytest.approx(-12, abs=0.2)


@needs_ffmpeg
def test_with_a_cut_and_evened_loudness(files, kept, tmp_path):
    cut = {"start": "2", "end": "5", "loudness": "streaming"}
    out = pipeline.convert(files["film"], "mp3", tmp_path, options={"rack": "Softer", **cut})
    same = pipeline.convert(files["film"], "mp3", tmp_path / "even", options=cut)
    assert media.probe(out)["duration"] == pytest.approx(media.probe(same)["duration"], abs=0.03)
    early = pipeline.convert(files["film"], "wav", tmp_path, options={"rack": "Softer", "start": "1", "end": "3"})
    same = pipeline.convert(files["film"], "wav", tmp_path / "plain", options={"start": "1", "end": "3"})
    assert media.probe(early)["duration"] == pytest.approx(media.probe(same)["duration"], abs=0.03)
    from latheport import assurance
    assert abs(assurance.loudness(out) + 14) <= 1.0  # evened out after the effects, not before


@needs_ffmpeg
def test_odd_sound_and_none(files, kept, tmp_path):
    for name in presets.OURS:
        out = pipeline.convert(files["six"], "flac", tmp_path / name[:4], options={"rack": name})
        assert media.probe(out)["rate"] == 8000 and media.probe(out)["channels"] == 6
    out = pipeline.convert(files["mute"], "mp4", tmp_path, options={"rack": "Hall"})
    assert not media.probe(out)["audio"]


@needs_ffmpeg
def test_joined_files_each_go_through_it(files, kept, tmp_path):
    out = pipeline.join([files["wav"], files["wav"]], "mp3", tmp_path, options={"rack": "Softer"})
    assert media.probe(out)["duration"] == pytest.approx(12, abs=0.1)
    for a in (1, 7):
        assert level(out, a, a + 4) - level(files["wav"], 1, 5) == pytest.approx(-12, abs=0.3)


@needs_ffmpeg
def test_a_rack_that_cannot_be_read_says_so(files, kept, tmp_path):
    kept.setValue(presets.KEY, '{"New": [{"kind": "from the future"}]}')
    with pytest.raises(ConversionError, match="New can't be read"):
        pipeline.convert(files["wav"], "mp3", tmp_path, options={"rack": "New"})


def test_the_options_panel_lists_the_racks_kept(kept, app):  # noqa: F811
    from latheport import gui
    box = gui.RackSetting(options.SETTINGS["rack"], "None")
    said = []
    box.changed.connect(said.append)

    def listed():
        return [box.itemText(i) for i in range(box.count())]
    assert listed() == ["None", *presets.OURS, "Softer"] and box.value() is None and not box.isEditable()
    box.activated.emit(6)
    assert said == ["Softer"] and box.currentText() == "Softer"
    presets.keep(kept, "Brighter", HALF)
    box._fill()  # as when the list opens
    assert listed()[-1] == "Brighter" and box.currentText() == "Softer" and said == ["Softer"]
    assert ("Sound", ["bitrate", "rack", "loudness"]) in gui.sections(["loudness", "bitrate", "rack", "start"])
