"""Outlook / Microsoft 365 through the shared Microsoft sign-in (N13)."""

from datetime import datetime
from unittest.mock import MagicMock

import httpx
import pytest

import get_calendar_events_shared.google_calendar_service as gsvc
import get_calendar_events_shared.microsoft_calendar_service as msvc
from get_calendar_events_shared.microsoft_calendar_service import MicrosoftCalendarService
from get_calendar_events_shared.icloud_calendar_service import CalendarReadError

PAGE1 = {
    "value": [
        {"id": "a", "subject": "Standup", "isAllDay": False,
         "start": {"dateTime": "2026-12-25T15:00:00.0000000", "timeZone": "UTC"},
         "end": {"dateTime": "2026-12-25T15:30:00.0000000", "timeZone": "UTC"},
         "location": {"displayName": "Teams"}},
    ],
    "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/calendarView?$skip=1",
}
PAGE2 = {
    "value": [
        {"id": "b", "subject": "Holiday", "isAllDay": True,
         "start": {"dateTime": "2026-12-25T00:00:00.0000000", "timeZone": "UTC"},
         "end": {"dateTime": "2026-12-26T00:00:00.0000000", "timeZone": "UTC"},
         "location": {"displayName": ""}},
    ],
}


@pytest.fixture
def graph(monkeypatch):
    """Fake Graph: records requests, answers from a queue."""
    calls, answers = [], []

    def fake(method):
        def handler(url, **kw):
            calls.append((method, url, kw))
            status, body = answers.pop(0)
            return httpx.Response(status, json=body, request=httpx.Request(method, url))
        return handler

    monkeypatch.setattr(msvc.httpx, "get", fake("GET"))
    monkeypatch.setattr(msvc.httpx, "post", fake("POST"))
    monkeypatch.setattr(gsvc, "_node_local_tz", lambda: None)
    monkeypatch.setattr(msvc, "_node_local_tz", lambda: None)
    return calls, answers


def test_reads_every_page_and_maps_events(graph):
    calls, answers = graph
    answers += [(200, {"value": [{"id": "def", "isDefaultCalendar": True}, {"id": "c/1="}]}),
                (200, PAGE1), (200, PAGE2), (200, {"value": []})]
    events = MicrosoftCalendarService("tok").read_events(datetime(2026, 12, 25, 9), 1)

    assert [e.summary for e in events] == ["Holiday", "Standup"]  # by start
    holiday, standup = events
    assert (standup.start_time, standup.end_time) == (datetime(2026, 12, 25, 15), datetime(2026, 12, 25, 15, 30))
    assert standup.location == "Teams" and not standup.is_all_day
    assert holiday.is_all_day and holiday.start_time == datetime(2026, 12, 25) and holiday.location is None

    (_, url0, _), (_, url1, kw1), (_, url2, kw2), (_, url3, _) = calls
    assert url0 == "https://graph.microsoft.com/v1.0/me/calendars"
    assert url1 == "https://graph.microsoft.com/v1.0/me/calendarView"  # the default calendar
    assert url3 == "https://graph.microsoft.com/v1.0/me/calendars/c%2F1%3D/calendarView"
    assert kw1["params"]["startDateTime"] == "2026-12-25T00:00:00Z"
    assert kw1["params"]["endDateTime"] == "2026-12-26T00:00:00Z"
    assert kw1["headers"]["Authorization"] == "Bearer tok"
    assert url2 == PAGE1["@odata.nextLink"] and kw2["params"] is None


def test_reads_every_calendar(monkeypatch):
    """Answers by URL: the other calendars are read in parallel."""
    birthday = {"id": "bd", "subject": "Sam's birthday", "isAllDay": True, "showAs": "free",
                "start": {"dateTime": "2026-12-25T00:00:00.0000000"}, "end": {"dateTime": "2026-12-26T00:00:00.0000000"}}
    meeting = dict(PAGE1["value"][0], iCalUId="m1")
    routes = {
        "/me/calendars?": {"value": [{"id": "work", "isDefaultCalendar": True}, {"id": "family"}, {"id": "shared"},
                                     {"id": "slow"}, {"id": "bdays"}]},
        "/me/calendarView": {"value": [meeting]},
        "/calendars/family/": {"value": [dict(meeting, id="copy-in-family", subject="Busy")]},  # same meeting, redacted
        "/calendars/shared/": 403,
        "/calendars/slow/": httpx.ReadTimeout("hung"),
        "/calendars/bdays/": {"value": [birthday]},
    }
    timeouts = {}

    def get(url, params=None, headers=None, timeout=None):
        key = url + ("?" if url.endswith("/me/calendars") else "")
        answer = next(v for k, v in routes.items() if k in key)
        timeouts[url.rsplit("/", 2)[-2]] = timeout
        if isinstance(answer, Exception):
            raise answer
        status, body = (answer, {}) if isinstance(answer, int) else (200, answer)
        return httpx.Response(status, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(msvc.httpx, "get", get)
    monkeypatch.setattr(msvc, "_node_local_tz", lambda: None)
    svc = MicrosoftCalendarService("tok")
    events = svc.read_events(datetime(2026, 12, 25), 1)
    assert [e.summary for e in events] == ["Sam's birthday", "Standup"]  # 403 + hang skipped, meeting once
    assert events[0].is_free and not events[1].is_free and svc._authenticated
    assert timeouts["slow"] == gsvc.OTHER_TIMEOUT < timeouts["me"]


def test_401_marks_the_sign_in_failed(graph):
    _, answers = graph
    answers.append((401, {}))
    svc = MicrosoftCalendarService("stale")
    with pytest.raises(CalendarReadError, match="sign in to Microsoft again"):
        svc.read_events(datetime(2026, 12, 25), 1)
    assert svc._authenticated is False


def test_create_event_posts_to_the_default_calendar(graph):
    calls, answers = graph
    answers.append((201, {"id": "new"}))
    ok = MicrosoftCalendarService("tok").create_event(
        {"summary": "Dentist", "start_time": datetime(2026, 12, 26, 10), "location": "Main St"}
    )
    assert ok
    method, url, kw = calls[0]
    assert (method, url) == ("POST", "https://graph.microsoft.com/v1.0/me/events")
    assert kw["json"]["subject"] == "Dentist"
    assert kw["json"]["start"] == {"dateTime": "2026-12-26T10:00:00", "timeZone": "UTC"}
    assert kw["json"]["end"] == {"dateTime": "2026-12-26T11:00:00", "timeZone": "UTC"}
    assert kw["json"]["location"] == {"displayName": "Main St"}


# --- the commands -----------------------------------------------------------------------

def _read_cmd(secrets):
    from commands.get_calendar_events.command import ReadCalendarCommand
    c = ReadCalendarCommand()
    c._storage = MagicMock()
    c._storage.get_secret.side_effect = lambda key, **kw: secrets.get(key)
    return c


def test_authentication_is_the_shared_microsoft_sign_in():
    auth = _read_cmd({"CALENDAR_TYPE": "microsoft"}).authentication
    assert auth.provider == "microsoft" and auth.shared
    assert auth.scopes == ["Calendars.ReadWrite"]
    assert auth.to_dict()["shared"] is True


def test_microsoft_needs_no_secrets_of_its_own():
    keys = {s.key for s in _read_cmd({"CALENDAR_TYPE": "microsoft"}).required_secrets}
    assert keys == {"CALENDAR_TYPE", "CALENDAR_DEFAULT_NAME"}


def test_service_uses_the_shared_token_and_rebuilds_when_it_changes(monkeypatch):
    tokens = iter(["t1", "t1", "t2"])
    monkeypatch.setattr(msvc, "microsoft_access_token", lambda: next(tokens))
    cmd = _read_cmd({"CALENDAR_TYPE": "microsoft"})
    first = cmd._build_calendar_service()
    assert isinstance(first, MicrosoftCalendarService) and first.access_token == "t1"
    assert cmd._build_calendar_service() is first
    assert cmd._build_calendar_service().access_token == "t2"


def test_not_signed_in_asks_to_connect_microsoft(monkeypatch):
    from commands.get_calendar_events.command import CalendarConfigurationError
    monkeypatch.setattr(msvc, "microsoft_access_token", lambda: None)
    with pytest.raises(CalendarConfigurationError, match="sign in to Microsoft"):
        _read_cmd({"CALENDAR_TYPE": "microsoft"})._build_calendar_service()


def test_token_comes_from_the_sdk_shared_sign_in(monkeypatch):
    import jarvis_command_sdk
    seen = []
    monkeypatch.setattr(jarvis_command_sdk, "get_access_token", lambda p: seen.append(p) or "tok")
    assert msvc.microsoft_access_token() == "tok" and seen == ["microsoft"]


def test_add_event_writes_through_graph(monkeypatch):
    from commands.add_event.command import AddEventCommand
    monkeypatch.setattr(msvc, "microsoft_access_token", lambda: "tok")
    written = []
    monkeypatch.setattr(MicrosoftCalendarService, "create_event", lambda self, data: written.append((self.access_token, data)) or True)
    cmd = AddEventCommand()
    cmd._storage = MagicMock()
    cmd._storage.get_secret.side_effect = lambda key, **kw: {"CALENDAR_TYPE": "microsoft"}.get(key)
    assert cmd._write_event({"summary": "x"}) == (True, None)
    assert written == [("tok", {"summary": "x"})]

    monkeypatch.setattr(msvc, "microsoft_access_token", lambda: None)
    ok, err = cmd._write_event({"summary": "x"})
    assert not ok and "sign in to Microsoft" in err
