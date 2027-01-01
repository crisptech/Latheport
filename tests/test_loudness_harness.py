"""The loudness harness (benchmarks/loudness): its signals are right, FFmpeg's meter is judged by it, and a
meter with a known fault fails it. Signals are written once per session into a temp folder."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "loudness"))
import harness
import signals

# Tech 3341 case 13 (a 400 ms tone at 20 ms steps): FFmpeg's ebur128 reports momentary loudness every 100 ms,
# so a tone that starts between two reports reads low by up to 0.5 LU. A real finding, not loosened here.
KNOWN_FFMPEG_MISSES = {f"T3341-13/{i:02d}" for i in range(20) if i % 5}


@pytest.fixture(scope="session")
def folder(tmp_path_factory):
    path = tmp_path_factory.mktemp("loudness")
    signals.write_all(path)
    return path


@pytest.fixture(scope="session")
def need_ffmpeg():
    if not harness.ffmpeg_path():
        pytest.skip("FFmpeg is not installed: the FFmpeg meter cannot be measured")


@pytest.fixture(scope="session")
def ffmpeg_rows(folder, need_ffmpeg):
    return harness.run(harness.ffmpeg_meter, folder)


def test_every_case_is_written_with_its_rate_channels_and_length(folder):
    for case in signals.CASES:
        rate, channels, seconds = harness.wav_facts(folder / case.file)
        assert (rate, channels) == (48000, case.channels), case.id
        assert seconds == pytest.approx(case.seconds, abs=1 / rate), case.id


def test_the_five_channel_case_carries_the_speaker_mask(folder):
    raw = (folder / "T3341-6.wav").read_bytes()
    assert int.from_bytes(raw[20:22], "little") == 0xFFFE
    assert int.from_bytes(raw[40:44], "little") == signals.MASK_5_0


def test_true_peak_cases_go_over_full_scale_only_where_the_document_says(folder):
    peaks = {c.id: float(abs(harness.read_wav(folder / c.file)[0]).max()) for c in signals.CASES
             if c.id in ("T3341-15", "T3341-17", "T3341-19")}
    assert peaks["T3341-15"] == pytest.approx(0.5, abs=1e-6)  # fs/4 at phase 0 lands on the zero crossings
    assert peaks["T3341-17"] == pytest.approx(0.433, abs=1e-3)  # sample peak under the 0.5 true peak
    assert peaks["T3341-19"] == pytest.approx(1.41 * 0.7071, abs=1e-3)


def test_left_out_cases_are_not_also_in_the_table():
    assert not set(signals.LEFT_OUT) & {c.id for c in signals.CASES}
    assert all(reason for reason in signals.LEFT_OUT.values())


def test_a_correct_numpy_meter_passes_everything_it_measures(folder):
    """The base the controls break: if it failed, the controls would prove nothing."""
    rows = harness.run(harness.numpy_meter(), folder)
    assert [r.case for r in rows if r.status == harness.FAILED] == []
    assert harness.counts(rows)[harness.PASSED] > 50


def test_ffmpeg_meter_passes_every_case_but_its_known_misses(ffmpeg_rows):
    failed = {r.case for r in ffmpeg_rows if r.status == harness.FAILED}
    assert failed == KNOWN_FFMPEG_MISSES, sorted(failed ^ KNOWN_FFMPEG_MISSES)


def test_ffmpeg_meter_gives_all_five_readings(ffmpeg_rows):
    assert harness.counts(ffmpeg_rows)[harness.NOT_MEASURED] == 0
    assert {r.reading for r in ffmpeg_rows} == set(signals.READINGS)


def test_the_latheport_meter_gives_integrated_only(folder, need_ffmpeg):
    rows = harness.run(harness.latheport_meter, folder, [c for c in signals.CASES if c.id.startswith("T3341-")][:6])
    by_reading = {}
    for r in rows:
        by_reading.setdefault(r.reading, set()).add(r.status)
    assert by_reading["integrated"] == {harness.PASSED}
    assert by_reading["momentary_max"] == {harness.NOT_MEASURED}


CONTROLS = {
    "no K-weighting": lambda: harness.numpy_meter(k_weight=False),
    "no gating": lambda: harness.numpy_meter(gate=False),
    "1 LU off": lambda: harness.offset_meter(harness.numpy_meter(), 1.0),
    "1 LU off (FFmpeg)": lambda: harness.offset_meter(harness.ffmpeg_meter, 1.0),
}


@pytest.mark.parametrize("name", CONTROLS)
def test_a_meter_with_a_known_fault_fails_at_least_one_case(name, folder, need_ffmpeg):
    rows = harness.run(CONTROLS[name](), folder)
    failed = {r.case for r in rows if r.status == harness.FAILED}
    assert failed, f"the {name} control passed every case: the harness cannot catch it"
    if name == "no gating":
        assert {"T3341-3", "T3341-4"} <= failed  # the quiet sections are what the gates take out
    if name == "no K-weighting":
        assert "T3341-1" in failed  # the 1 kHz calibration tone
    if name == "1 LU off":
        assert "T3341-1" in failed and not any(c.startswith("T3342") for c in failed)  # loudness moves, range not
