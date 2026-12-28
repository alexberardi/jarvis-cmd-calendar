"""parse_date_array: ISO keys from jarvisd (Z, offsets, fractions) land on the household's local day."""
import importlib.util
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

# Load the real module by path: other tests stub get_calendar_events_shared.date_util in sys.modules.
_spec = importlib.util.spec_from_file_location(
    "_real_date_util", Path(__file__).parent.parent / "get_calendar_events_shared" / "date_util.py")
du = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(du)

NY = ZoneInfo("America/New_York")


def day(s, tz=NY, now=None):
    return du.parse_date_array([s], tz=tz, now=now)


@pytest.mark.parametrize("s, expected", [
    ("2026-12-29T03:00:00Z", datetime(2026, 12, 28)),          # 10 PM ET on the 28th
    ("2026-12-29T04:59:59Z", datetime(2026, 12, 28)),          # 11:59:59 PM ET
    ("2026-12-29T05:00:00Z", datetime(2026, 12, 29)),          # midnight ET
    ("2026-12-28T22:00:00-05:00", datetime(2026, 12, 28)),
    ("2026-12-29T12:00:00+09:00", datetime(2026, 12, 28)),     # 10 PM ET on the 28th
    ("2026-12-29T03:00:00.000Z", datetime(2026, 12, 28)),
    ("2026-12-29T05:00:00.123456+00:00", datetime(2026, 12, 29)),
    # DST spring forward (Mar 8): EST before, EDT after
    ("2026-03-08T04:30:00Z", datetime(2026, 3, 7)),
    ("2026-03-09T04:30:00Z", datetime(2026, 3, 9)),
    # DST fall back (Nov 1): EDT before, EST after
    ("2026-11-01T04:30:00Z", datetime(2026, 11, 1)),
    ("2026-11-02T04:59:00Z", datetime(2026, 11, 1)),
    ("2026-11-02T05:00:00Z", datetime(2026, 11, 2)),
    # no zone: taken as given
    ("2026-12-28", datetime(2026, 12, 28)),
    ("2026-12-28T23:00:00", datetime(2026, 12, 28)),
])
def test_iso_lands_on_local_day(s, expected):
    assert day(s) == [expected]


def test_other_household_zone():
    assert day("2026-12-29T03:00:00Z", tz=ZoneInfo("Europe/London")) == [datetime(2026, 12, 29)]


def test_date_words_relative_to_now_in_tz():
    now = datetime(2026, 12, 29, 3, 0, tzinfo=ZoneInfo("UTC"))  # 10 PM ET on the 28th
    assert day("today", now=now) == [datetime(2026, 12, 28)]
    assert day("Tomorrow", now=now) == [datetime(2026, 12, 29)]
    assert day("yesterday", now=now) == [datetime(2026, 12, 27)]


def test_sorted_and_deduped():
    got = du.parse_date_array(["2026-12-30", "2026-12-29T03:00:00Z", "2026-12-28"], tz=NY)
    assert got == [datetime(2026, 12, 28), datetime(2026, 12, 30)]


@pytest.mark.parametrize("s", ["garbage", "next week", "2026-13-01", ""])
def test_garbage_raises(s):
    with pytest.raises(ValueError, match="Invalid date format"):
        day(s)
