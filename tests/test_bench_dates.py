"""Cases must hold as the data moves through the calendar. No model calls."""
from datetime import date, timedelta

from mockmcp import bench, spec


def test_validate_also_looks_one_and_two_quarters_on(monkeypatch):
    """A fact tied to "this year" or to a text month is right the week it is written and wrong later in the year."""
    seen = []
    monkeypatch.setattr(bench, "_validate_once", lambda sid: seen.append(spec.WORLD["as_of"]) or [])
    before = spec.WORLD["as_of"]
    assert bench.validate("yms") == [] and spec.WORLD["as_of"] == before
    made = date.fromisoformat(spec.WORLD["data_as_of"]) + timedelta(days=spec.WORLD["today_offset_days"])
    assert {(made + timedelta(days=n)).isoformat() for n in bench.LATER} <= set(seen) and len(seen) == len(set(seen))


def test_unquoted_yaml_dates_move_with_the_data():
    d = date(2026, 10, 12)
    assert bench._shift_args({"a": d, "b": "2026-10-12"}) == {k: (d + timedelta(days=spec.SHIFT_DAYS)).isoformat() for k in "ab"}
