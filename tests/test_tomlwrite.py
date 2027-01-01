"""The in-house TOML writer: tomllib (the reader) judges every case."""

import datetime as dt
import math
import random
import tomllib

import pytest

from latheport.tomlwrite import dumps

UTC = dt.UTC
PLUS5 = dt.timezone(dt.timedelta(hours=5, minutes=30))

CASES = {
    "empty": {},
    "scalars": {"s": "hi", "i": 42, "neg": -7, "zero": 0, "f": 1.5, "t": True, "n": False},
    "big ints": {"a": 2**63 - 1, "b": -(2**63)},
    "floats": {"a": 1.0, "b": 0.1, "c": 1e100, "d": -1e-100, "e": 1e16, "f": 123456789.0, "g": 5e-324,
               "h": 1.7976931348623157e308, "i": -0.0, "j": 100.0},
    "inf": {"a": math.inf, "b": -math.inf},
    "datetimes": {"offset": dt.datetime(2024, 5, 6, 7, 8, 9, tzinfo=UTC),
                  "offset2": dt.datetime(2024, 5, 6, 7, 8, 9, 123456, tzinfo=PLUS5),
                  "local": dt.datetime(1999, 12, 31, 23, 59, 59),  # noqa: DTZ001
                  "localfrac": dt.datetime(1999, 12, 31, 23, 59, 59, 5),  # noqa: DTZ001
                  "date": dt.date(2000, 2, 29), "time": dt.time(1, 2, 3), "timefrac": dt.time(1, 2, 3, 400000),
                  "early": dt.date(5, 1, 1)},
    "arrays": {"a": [], "b": [1, 2, 3], "c": [1, "two", 3.0, True, [1, [2]], {"k": 1}],
               "d": [[1, 2], ["x"]], "e": [[]], "f": [dt.date(2020, 1, 1), dt.time(3, 4)]},
    "nested tables": {"a": {"b": {"c": {"d": 1}}, "x": 2}, "z": {}},
    "empty tables": {"a": {}, "b": {"c": {}}},
    "array of tables": {"t": [{"a": 1}, {"a": 2, "b": "x"}, {}]},
    "aot inside aot": {"a": [{"n": 1, "b": [{"m": 1}, {"m": 2}]}, {"n": 2, "b": [{"m": 3, "c": {"d": [{"e": 1}]}}]}]},
    "aot in table in aot": {"a": [{"t": {"u": [{"v": 1}, {"v": 2}], "w": 3}, "x": 4}]},
    "list of dicts mixed": {"a": [{"x": 1}, 2]},
    "dict in list of lists": {"a": [[{"x": 1}], [{"y": [{"z": 2}]}]]},
    "inline table inline arrays": {"a": [{"x": [1, {"y": []}], "z": {}}, 5]},
    "empty list of dicts": {"a": [], "b": [[]]},
    "ordering": {"t": {"x": 1}, "plain": 1, "aot": [{"q": 1}], "last": [1, 2], "u": {"v": {"w": 1}, "k": 2}},
    "table then plain after": {"sub": {"a": 1}, "after": "plain", "arr": [{"a": 1}], "tail": True},
}

KEYS = ["", ".", "a.b", "a b", "é", "日本語", "123", "1.5", "true", "false", "nan", "inf", "-", "_", "a-b_c",
        "[x]", "x]", '"', "'", "\\", "a\nb", "tab\t", "\x7f", "=", "#", "ünï", "😀", " ", "a=b", "[[a]]"]


def judge(x):
    text = dumps(x)
    got = tomllib.loads(text)
    assert got == x, text
    assert _typed(got) == _typed(x), text  # 1 == 1.0 in Python: the types must match too
    return text


def _typed(v):
    if isinstance(v, dict):
        return sorted((k, _typed(x)) for k, x in v.items())
    if isinstance(v, list):
        return [_typed(x) for x in v]
    return (type(v).__name__, repr(v))


@pytest.mark.parametrize("name", list(CASES))
def test_round_trips(name):
    judge(CASES[name])


def test_nan_reads_back_as_nan():
    got = tomllib.loads(dumps({"a": math.nan, "b": [math.nan]}))
    assert math.isnan(got["a"]) and math.isnan(got["b"][0])


def test_floats_stay_floats():
    got = tomllib.loads(dumps({"a": 1.0, "b": 1e20, "c": -3.0, "d": 1e-7}))
    assert all(type(v) is float for v in got.values())
    assert type(tomllib.loads(dumps({"a": 3}))["a"]) is int


def test_bool_is_not_an_int():
    got = tomllib.loads(dumps({"a": True, "b": 1}))
    assert got["a"] is True and type(got["b"]) is int


def test_nan_text_and_inf_text():
    assert dumps({"a": math.nan, "b": math.inf, "c": -math.inf}) == "a = nan\nb = inf\nc = -inf\n"


@pytest.mark.parametrize("key", KEYS)
def test_tricky_keys(key):
    judge({key: 1})
    judge({key: {key: [{key: key}]}})
    judge({"top": 1, key: {"x": {key: "v"}}})
    judge({"k": {key: [1, {key: 2}]}})


def test_keys_together_in_one_table():
    judge({k: i for i, k in enumerate(KEYS)})


def test_bare_keys_stay_bare():
    assert dumps({"abc-D_9": 1}) == "abc-D_9 = 1\n"
    assert dumps({"a b": 1}) == '"a b" = 1\n'
    assert dumps({"": 1}) == '"" = 1\n'


def test_every_control_character_in_a_string():
    for cp in range(0x20):
        judge({"s": chr(cp), "k" + chr(cp): "v"})
    judge({"s": "\x7f"})
    assert "\\u007f" in dumps({"s": "\x7f"})
    judge({"s": "".join(chr(c) for c in range(0x80))})
    judge({"s": "".join(chr(c) for c in range(0x80, 0x800))})


def test_string_escapes_text():
    assert dumps({"s": 'a"b\\c\n\t\r\b\f\x00'}) == 's = "a\\"b\\\\c\\n\\t\\r\\b\\f\\u0000"\n'


def test_quotes_and_backslashes_survive():
    for s in ['"', '""', '"""', "'", "'''", "\\", "\\\\", '\\"', "\"\\'", "a\\nb", "\\u0041", "\\x", "line\r\nbreak"]:
        judge({"s": s})
        judge({"s": [s, {"k": s}]})


def test_unicode_strings():
    judge({"s": "é日本語😀\u2028\u2029\ufeff\u00a0\U0010ffff"})


def test_string_that_looks_like_other_types():
    judge({"a": "true", "b": "1", "c": "1.5", "d": "2024-01-01", "e": "[1]", "f": "{}", "g": "# not a comment"})


def test_deep_nesting():
    x: dict = {"v": 1}
    for i in range(60):
        x = {f"k{i}": x, "p": i}
    judge(x)
    y: list = [1]
    for _ in range(40):
        y = [y, {"a": 1}]
    judge({"deep": y})
    z: dict = {"end": [{"a": 1}]}
    for i in range(30):
        z = {"l": [z, {"i": i}], "m": i}
    judge(z)


def test_table_after_plain_values_gets_its_header_after():
    text = judge({"t": {"x": 1}, "plain": 1, "list": [1, 2]})
    assert text.index("plain") < text.index("[t]")
    assert text.index("list") < text.index("[t]")


def test_plain_values_after_subtable_do_not_fall_into_it():
    got = tomllib.loads(dumps({"a": {"b": {"c": 1}, "d": 2}, "e": 3}))
    assert got == {"a": {"b": {"c": 1}, "d": 2}, "e": 3}
    assert "e" not in got["a"] and "e" not in got["a"]["b"]


def test_lists_of_dicts_at_several_levels():
    judge({"a": [{"b": [{"c": [{"d": 1}, {"d": 2}]}, {"c": []}]}, {"b": []}], "top": [{"x": 1}]})


def test_lists_of_dicts_use_array_of_tables_headers():
    text = dumps({"rows": [{"a": 1}, {"a": 2}]})
    assert text.count("[[rows]]") == 2


def test_mixed_list_stays_inline():
    text = dumps({"a": [{"x": 1}, 2]})
    assert "[[" not in text and "{x = 1}" in text


def test_empty_values():
    assert dumps({}) == ""
    assert dumps({"a": [], "b": {}}) == "a = []\n\n[b]\n"
    judge({"a": [], "b": {}, "c": [[], {}], "d": [{}]})


def test_tuples_are_arrays():
    assert tomllib.loads(dumps({"a": (1, 2, 3), "b": ({"x": 1},)})) == {"a": [1, 2, 3], "b": [{"x": 1}]}


def test_dict_subclass_and_mapping_ok():
    from collections import OrderedDict
    judge(OrderedDict(a=1, b=OrderedDict(c=2)))


def test_tz_aware_time_refused():
    with pytest.raises(TypeError, match="time zone"):
        dumps({"t": dt.time(1, 2, tzinfo=UTC)})


@pytest.mark.parametrize("bad", [None, b"x", bytearray(b"x"), {1, 2}, frozenset([1]), object(), 1 + 2j,
                                 dt.timedelta(1), range(3), lambda: 1])
def test_unsupported_values_raise_type_error(bad):
    for shape in ({"a": bad}, {"a": [bad]}, {"a": {"b": bad}}, {"a": [{"b": bad}]}, {"a": [[bad]]},
                  {"a": [{"x": 1}, {"b": bad}]}):
        with pytest.raises(TypeError, match="TOML"):
            dumps(shape)


def test_none_message_names_the_type():
    with pytest.raises(TypeError, match="NoneType"):
        dumps({"a": None})


def test_non_string_key_raises_type_error():
    for bad in ({1: "a"}, {"a": {2: 1}}, {"a": [{3: 1}]}, {"a": [{"x": 1}, {None: 1}]}, {"a": [{4: 1}, 5]}):
        with pytest.raises(TypeError, match="keys"):
            dumps(bad)


def test_non_dict_top_level_raises_type_error():
    for bad in ([1], "x", 5, None):
        with pytest.raises(TypeError, match="top"):
            dumps(bad)


def _value(rng: random.Random, depth: int):
    kinds = ["str", "int", "float", "bool"] + (["list", "dict"] * 2 if depth < 5 else [])
    kind = rng.choice(kinds)
    if kind == "str":
        pool = "abc xyz\"\\'\n\t\x00\x1f\x7f.[]#=é日😀"
        return "".join(rng.choice(pool) for _ in range(rng.randint(0, 8)))
    if kind == "int":
        return rng.choice([0, 1, -1, rng.randint(-10**6, 10**6), rng.randint(-2**63, 2**63 - 1)])
    if kind == "float":
        return rng.choice([0.0, 1.0, -2.5, rng.uniform(-1e6, 1e6), rng.uniform(-1, 1) * 10 ** rng.randint(-300, 300)])
    if kind == "bool":
        return rng.random() < 0.5
    if kind == "list":
        return [_value(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return _dict(rng, depth + 1)


def _dict(rng: random.Random, depth: int) -> dict:
    pool = ["a", "b", "key", "k.1", "a b", "", "é", "true", "1", "x-y", "z_z", '"q"', "[t]"]
    return {rng.choice(pool) + str(rng.randint(0, 3)) * rng.randint(0, 1): _value(rng, depth)
            for _ in range(rng.randint(0, 5))}


def test_generated_json_like_values_round_trip():
    rng = random.Random(20261128)
    for _ in range(400):
        judge(_dict(rng, 0))


def test_generated_values_round_trip_with_a_second_seed():
    rng = random.Random(77)
    for _ in range(150):
        judge(_dict(rng, 0))


def _spine(rng: random.Random, depth: int, maxd: int, kinds: list):
    """One deep chain of tables, lists of tables and mixed lists, with a few plain values and short side
    branches at every level (the shape that made headers like [[k.k.k.s]] repeat)."""
    d: dict = {f"p{i}": rng.choice([1, "s", 2.5, True, "longer text value", [1, 2], []]) for i in range(rng.randint(0, 3))}
    if depth >= maxd:
        return d
    side = [{"a": 1}, [{"a": 1}], [{"a": 1, "b": {"c": 2}}], [{"q": [{"z": 1}]}]]
    for i in range(rng.choice([1, 1, 1, 1, 1, 2])):
        k = rng.choice(["k", "child", "sub", "items"]) + str(i)
        kind = rng.choice(kinds)
        if i == 1:
            d[k] = rng.choice(side)
        elif kind == "dict":
            d[k] = _spine(rng, depth + 1, maxd, kinds)
        elif kind == "aot1":
            d[k] = [_spine(rng, depth + 1, maxd, kinds)]
        elif kind == "aotn":
            d[k] = [_spine(rng, depth + 1, maxd, kinds)] + [{"n": j, "t": "x"} for j in range(rng.randint(1, 2))]
        elif kind == "mixed":
            d[k] = [_spine(rng, depth + 1, maxd, kinds), rng.choice([1, "x", [2]])]
        else:
            d[k] = [[_spine(rng, depth + 1, maxd, kinds)]]
    return d


def _sibling_chain(n: int, sibs: int) -> dict:
    x: dict = {"v": 1}
    for i in range(n):
        x = {"p": i, "k": [x], **{f"s{j}": [{"a": 1}] for j in range(sibs)}}
    return x


def _size_cases() -> list:
    rng = random.Random(12345)
    kinds = [["dict", "aot1", "aotn", "mixed", "ll"], ["aot1", "aotn"], ["aot1", "dict"], ["aotn", "dict", "aot1"],
             ["mixed", "aot1", "dict"]]
    cases = [_spine(rng, 0, rng.choice([3, 8, 20, 80]), rng.choice(kinds)) for _ in range(300)]
    cases += [_sibling_chain(n, s) for n in (20, 80) for s in (1, 2, 3)]  # tomli-w was 1.6x to 2.3x bigger
    cases.append({"rows": [{"id": i, "name": f"user{i}", "score": i * 1.5, "on": i % 2 == 0} for i in range(500)]})
    cases.append({"title": "app", "port": 80, "db": {"host": "x", "opts": {"ssl": True}},
                  "servers": [{"name": "a", "ip": "1.1.1.1"}, {"name": "b", "ip": "2.2.2.2"}]})
    return cases


def test_output_stays_small():
    """The size cases came to 599,211 bytes here; tomli-w wrote 1,892,588 for the same cases (3.2 times as much)."""
    total = sum(len(judge(x)) for x in _size_cases())
    assert total <= 599_211, f"{total} bytes"



def test_rows_of_flat_dicts_keep_their_text_and_round_trip():
    rows = [{"id": i, 'we"ird key': f'q"{i}\\', "s": "a\nb", "f": i * 1.5, "ok": i % 2 == 0,
             "d": dt.date(2026, 1, 1 + i), "e": ""} for i in range(5)]
    text = judge({"rows": rows, "n": {"rows": rows[:2]}})
    assert text.count("[[rows]]") == 5 and text.count("[[n.rows]]") == 2
    assert '"we\\"ird key" = "q\\"3\\\\"' in text


def test_flat_and_nested_rows_mixed_in_one_list():
    judge({"r": [{"a": 1}, {"a": 2, "b": [1, 2]}, {}, {"a": {"x": 1}}, {"a": 3}]})
    judge({"r": [{}, {}], "s": [{"a": 1, "b": 2.5}, {}]})


def test_scalar_subclasses_and_enums_in_rows():
    import enum

    class Color(enum.IntEnum):
        RED = 3

    class Name(str):
        pass

    got = tomllib.loads(dumps({"r": [{"c": Color.RED, "n": Name('x"y'), "b": True}], "k": Color.RED}))
    assert got == {"r": [{"c": 3, "n": 'x"y', "b": True}], "k": 3}


def test_inline_length_matches_inline_text():
    from latheport.tomlwrite import _ilen, _inline
    rng = random.Random(9)
    for _ in range(300):
        d = _dict(rng, 0)
        assert _ilen(d, {}) == len(_inline(d))
    for x in ([], {}, [[]], [{}], {"a": []}, [1, [2, {"b": "\n"}]]):
        assert _ilen(x, {}) == len(_inline(x))
