"""Keep timestamps typed in YAML and use an ISO 8601 T in JSON."""

import datetime as dt
import json
import plistlib

import pytest
import yaml

from latheport.pipeline import convert
from latheport.textfile import read_text


@pytest.mark.parametrize("source", ["toml", "plist"])
@pytest.mark.parametrize("target", ["yaml", "json", "jsonl"])
def test_timestamp_output(tmp_path, source, target):
    src = tmp_path / f"input.{source}"
    expected = dt.datetime(2026, 1, 5, 9, tzinfo=dt.UTC)
    if source == "toml":
        src.write_text("when = 2026-01-05T09:00:00Z\n", encoding="utf-8")
    else:
        src.write_bytes(plistlib.dumps({"when": expected.replace(tzinfo=None)}))

    out = convert(src, target, out_dir=tmp_path / "out")
    text = read_text(out)
    if target == "yaml":
        assert yaml.safe_load(text)["when"] == expected
        assert f"when: {expected.isoformat()}" in text
    else:
        assert json.loads(text)["when"] == expected.isoformat()


def test_yaml_distinguishes_dates_from_text_and_keeps_local_times(tmp_path):
    src = tmp_path / "input.toml"
    src.write_text('day = 2026-01-05\nlabel = "2026-01-05"\ntime = 09:00:00\n', encoding="utf-8")
    out = convert(src, "yaml", out_dir=tmp_path / "out")
    assert yaml.safe_load(read_text(out)) == {
        "day": dt.date(2026, 1, 5), "label": "2026-01-05", "time": "09:00:00",
    }


def test_local_toml_timestamp_stays_local(tmp_path):
    src = tmp_path / "input.toml"
    src.write_text("when = 2026-01-05T09:00:00\n", encoding="utf-8")
    out = convert(src, "yaml", out_dir=tmp_path / "out")
    assert yaml.safe_load(read_text(out))["when"].isoformat() == "2026-01-05T09:00:00"
