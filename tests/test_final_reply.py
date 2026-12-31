"""A successful read or add marks its message as the whole reply ("final_reply": true), so
jarvisd says it with no second model call; a failure leaves the reply to the model."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from get_calendar_events_shared.google_calendar_service import GoogleCalendarService
from get_calendar_events_shared.icloud_calendar_service import CalendarEvent
from tests.test_read_failures import _read_cmd, http  # noqa: F401  (fixture)

ASK = SimpleNamespace(voice_command="what's on tomorrow", user_id=1)


def test_empty_day_is_the_final_reply(http):  # noqa: F811
    _, routes = http
    routes["/events"] = (200, {"items": []})
    r = _read_cmd(GoogleCalendarService("tok", "", "")).run(ASK, resolved_datetimes=["2026-12-28"])
    assert r.success and r.context_data["final_reply"] is True
    assert "nothing on your calendar" in r.context_data["message"]


def test_events_are_the_final_reply():
    svc = MagicMock(spec=["read_events"])
    svc.read_events.return_value = [CalendarEvent("e1", "Dentist", datetime(2026, 12, 28, 9), datetime(2026, 12, 28, 10))]
    r = _read_cmd(svc).run(ASK, resolved_datetimes=["2026-12-28"])
    assert r.success and r.context_data["final_reply"] is True
    assert "Dentist" in r.context_data["message"]


def test_failed_read_is_not_a_final_reply(http):  # noqa: F811
    _, routes = http
    routes["/events"] = (403, {})
    r = _read_cmd(GoogleCalendarService("tok", "", "")).run(ASK, resolved_datetimes=["2026-12-28"])
    assert not r.success and "final_reply" not in r.context_data
