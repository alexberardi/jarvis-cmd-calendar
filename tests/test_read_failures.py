"""A failed calendar read is a failure with a plain reason, never an empty day (#225),
and CALENDAR_DEFAULT_NAME is a Google calendar's name, resolved to its id (the main calendar if none matches)."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

import get_calendar_events_shared.google_calendar_service as gsvc
import get_calendar_events_shared.microsoft_calendar_service as msvc
from get_calendar_events_shared.google_calendar_service import GoogleCalendarService
from get_calendar_events_shared.icloud_calendar_service import CalendarReadError, ICloudCalendarService
from get_calendar_events_shared.microsoft_calendar_service import MicrosoftCalendarService

DAY = datetime(2026, 12, 28)
CAL_LIST = {"items": [
    {"id": "me@gmail.com", "summary": "me@gmail.com", "primary": True},
    {"id": "abc@group.calendar.google.com", "summary": "alexander berardi"},
]}


@pytest.fixture
def http(monkeypatch):
    """Fake httpx for both REST services: records GETs/POSTs, answers by URL substring."""
    # one calendar by default; tests that care set their own list
    calls, routes = [], {"/users/me/calendarList": (200, {"items": []}), "/me/calendars": (200, {"value": []})}

    def fake(method):
        def handler(url, **kw):
            calls.append((method, url, kw))
            for part, answer in routes.items():
                if part in url:
                    if isinstance(answer, Exception):
                        raise answer
                    status, body = answer
                    return httpx.Response(status, json=body, request=httpx.Request(method, url))
            raise AssertionError(f"unexpected {method} {url}")
        return handler

    for mod in (gsvc, msvc):
        monkeypatch.setattr(mod.httpx, "get", fake("GET"))
        monkeypatch.setattr(mod.httpx, "post", fake("POST"))
        monkeypatch.setattr(mod, "_node_local_tz", lambda: None)
    return calls, routes


# --- (1) provider errors raise a plain reason --------------------------------------------

@pytest.mark.parametrize("status", [401, 403])
def test_google_permission_error_asks_to_sign_in_again(http, status):
    _, routes = http
    routes["/events"] = (status, {"error": {"message": "insufficient scopes"}})
    with pytest.raises(CalendarReadError, match="sign in to Google again under Accounts"):
        GoogleCalendarService("tok", "", "").read_events(DAY, 1)


@pytest.mark.parametrize("answer", [(500, {}), httpx.ConnectTimeout("slow")])
def test_google_outage_is_an_error(http, answer):
    _, routes = http
    routes["/events"] = answer
    with pytest.raises(CalendarReadError, match="Couldn't reach Google Calendar"):
        GoogleCalendarService("tok", "", "").read_events(DAY, 1)


@pytest.mark.parametrize("status", [401, 403])
def test_microsoft_permission_error_asks_to_sign_in_again(http, status):
    _, routes = http
    routes["/me/calendarView"] = (status, {})
    with pytest.raises(CalendarReadError, match="sign in to Microsoft again under Accounts"):
        MicrosoftCalendarService("tok").read_events(DAY, 1)


@pytest.mark.parametrize("answer", [(503, {}), httpx.ConnectError("down")])
def test_microsoft_outage_is_an_error(http, answer):
    _, routes = http
    routes["/me/calendarView"] = answer
    with pytest.raises(CalendarReadError, match="Couldn't reach Outlook"):
        MicrosoftCalendarService("tok").read_events(DAY, 1)


def _caldav(monkeypatch, report_status=207, home_list="<multistatus/>"):
    svc = ICloudCalendarService("u", "p", "Home", "https://dav.example")
    svc._authenticated = True
    svc.calendar_home_url = "https://dav.example/cal/"
    answers = {"PROPFIND": httpx.Response(207, text=home_list), "REPORT": httpx.Response(report_status, text="")}
    svc.session = SimpleNamespace(request=lambda method, url, **kw: answers[method])
    return svc


HOME_LIST = ("<multistatus><response><href>/cal/home/</href><propstat><prop><displayname>Home</displayname>"
             "<resourcetype><collection/><C:calendar/></resourcetype></prop></propstat></response></multistatus>")


def test_caldav_sign_in_failure_is_an_error(monkeypatch):
    svc = ICloudCalendarService("u", "bad", "Home", "https://dav.example")
    monkeypatch.setattr(svc, "authenticate", lambda: False)
    with pytest.raises(CalendarReadError, match="check your calendar username and password"):
        svc.read_events(DAY, 1)


def test_caldav_failed_query_is_an_error(monkeypatch):
    svc = _caldav(monkeypatch, report_status=500, home_list=HOME_LIST)
    with pytest.raises(CalendarReadError, match="Couldn't reach your calendar server"):
        svc.read_events(DAY, 1)


def test_caldav_unknown_calendar_name_says_so(monkeypatch):
    svc = _caldav(monkeypatch, home_list=HOME_LIST)
    svc.calendar_name = "Work"
    with pytest.raises(CalendarReadError, match="No calendar named 'Work'.*Home"):
        svc.read_events(DAY, 1)


def test_caldav_empty_day_is_still_empty(monkeypatch):
    assert _caldav(monkeypatch, home_list=HOME_LIST).read_events(DAY, 1) == []


def _read_cmd(service):
    from commands.get_calendar_events.command import ReadCalendarCommand
    cmd = ReadCalendarCommand()
    cmd._storage = MagicMock()
    cmd._storage.get_secret.side_effect = lambda key, **kw: {"CALENDAR_TYPE": "google"}.get(key)
    cmd._build_calendar_service = MagicMock(return_value=service)
    return cmd


def test_run_reports_the_reason_not_an_empty_day(http):
    _, routes = http
    routes["/events"] = (403, {})
    cmd = _read_cmd(GoogleCalendarService("tok", "", ""))
    response = cmd.run(SimpleNamespace(voice_command="what's on tomorrow", user_id=1), resolved_datetimes=["2026-12-28"])
    assert not response.success
    assert "sign in to Google again under Accounts" in response.context_data["error"]
    assert "nothing on your calendar" not in str(response.context_data)


def test_availability_is_a_failure_not_all_free(http):
    _, routes = http
    routes["/events"] = (403, {})
    from jarvis_command_sdk import set_current_user_id
    cmd = _read_cmd(GoogleCalendarService("tok", "", ""))
    set_current_user_id(1)
    try:
        result = cmd.execute_context_operation("availability", {"start": "2026-12-28", "end": "2026-12-29"})
    finally:
        set_current_user_id(None)
    assert not result.ok and "sign in to Google again" in result.error


# --- (2) CALENDAR_DEFAULT_NAME is a name -------------------------------------------------

def test_google_calendar_name_resolves_to_its_id(http):
    calls, routes = http
    routes["/users/me/calendarList"] = (200, CAL_LIST)
    svc = GoogleCalendarService("tok", "", "", calendar_id="Alexander Berardi")
    assert svc._resolved_calendar_id() == svc._resolved_calendar_id() == "abc@group.calendar.google.com"
    assert len(calls) == 1  # resolved once, then cached


def test_summary_override_matches_too(http):
    _, routes = http
    routes["/users/me/calendarList"] = (200, {"items": [{"id": "x@group", "summary": "Fam", "summaryOverride": "Family"}]})
    assert GoogleCalendarService("tok", "", "", calendar_id="family")._resolved_calendar_id() == "x@group"


@pytest.mark.parametrize("configured", ["primary", "me@gmail.com"])
def test_ids_are_used_as_they_are(http, configured):
    calls, _ = http
    assert GoogleCalendarService("tok", "", "", calendar_id=configured)._resolved_calendar_id() == configured
    assert calls == []


def test_unknown_google_calendar_name_writes_to_the_main_calendar(http):
    """#242: Google Calendar shows the primary under the owner's name; the API says the email."""
    _, routes = http
    routes["/users/me/calendarList"] = (200, {"items": [CAL_LIST["items"][0]]})
    svc = GoogleCalendarService("tok", "", "", calendar_id="Alexander Berardi")
    assert svc._resolved_calendar_id() == "me@gmail.com"
    assert svc.fallback_note == ("I couldn't find a Google calendar named 'Alexander Berardi', "
                                 "so I used your main calendar (me@gmail.com). ")


def test_unknown_name_without_a_primary_in_the_list_uses_primary(http):
    assert GoogleCalendarService("tok", "", "", calendar_id="Work")._resolved_calendar_id() == "primary"


def test_google_reads_every_shown_calendar_whatever_the_new_events_one(http):
    calls, routes = http
    routes["/users/me/calendarList"] = (200, {"items": [
        {"id": "me@gmail.com", "primary": True, "selected": True},
        {"id": "fam@group", "selected": True},
        {"id": "hidden@group"},  # unticked in Google Calendar
    ]})
    routes["/calendars/me@gmail.com/events"] = (200, {"items": [
        {"id": "2", "summary": "Lunch", "start": {"dateTime": "2026-12-28T12:00:00Z"}, "end": {"dateTime": "2026-12-28T13:00:00Z"}}]})
    routes["/calendars/fam@group/events"] = (200, {"items": [
        {"id": "1", "summary": "School run", "start": {"dateTime": "2026-12-28T08:00:00Z"}, "end": {"dateTime": "2026-12-28T08:30:00Z"}}]})
    events = GoogleCalendarService("tok", "", "", calendar_id="Family").read_events(DAY, 1)
    assert [e.summary for e in events] == ["School run", "Lunch"]
    assert not any("hidden" in url for _, url, _ in calls)


@pytest.mark.parametrize("status", [403, 404, httpx.ReadTimeout("hung")])
def test_google_one_broken_calendar_does_not_hide_the_rest(http, status):
    _, routes = http
    routes["/users/me/calendarList"] = (200, {"items": [{"id": "me@gmail.com", "primary": True}, {"id": "gone@group", "selected": True}]})
    routes["/calendars/gone@group/events"] = status if isinstance(status, Exception) else (status, {})
    routes["/calendars/me@gmail.com/events"] = (200, {"items": [
        {"id": "1", "summary": "Lunch", "start": {"dateTime": "2026-12-28T12:00:00Z"}, "end": {"dateTime": "2026-12-28T13:00:00Z"}}]})
    svc = GoogleCalendarService("tok", "", "")
    assert [e.summary for e in svc.read_events(DAY, 1)] == ["Lunch"] and svc._authenticated


def test_google_holidays_show_but_never_make_time_busy(http):
    from get_calendar_events_shared.availability import build_availability
    _, routes = http
    routes["/users/me/calendarList"] = (200, {"items": [
        {"id": "me@gmail.com", "primary": True},
        {"id": "en.usa#holiday@group.v.calendar.google.com", "selected": True, "accessRole": "reader"},
        {"id": "boss@x.com", "selected": True, "accessRole": "freeBusyReader"}]})
    routes["/calendars/me@gmail.com/events"] = (200, {"items": []})
    routes["/calendars/en.usa%23holiday@group.v.calendar.google.com/events"] = (200, {"items": [
        {"id": "h", "summary": "Holiday", "transparency": "transparent", "start": {"date": "2026-12-28"}, "end": {"date": "2026-12-29"}}]})
    events = GoogleCalendarService("tok", "", "").read_events(DAY, 1)
    assert [(e.summary, e.is_free) for e in events] == [("Holiday", True)]  # boss's free/busy calendar not read
    assert build_availability(events, DAY, 1)["busy"] == []


def test_fallback_note_is_said_once_per_user():
    from commands.get_calendar_events.command import ReadCalendarCommand
    cmd = ReadCalendarCommand()
    store = {}
    cmd._storage = MagicMock()
    cmd._storage.get.side_effect = store.get
    cmd._storage.save.side_effect = store.__setitem__
    svc = SimpleNamespace(fallback_note="I used your main calendar. ")
    assert cmd._fallback_note(svc, 7) == "I used your main calendar. "
    assert cmd._fallback_note(svc, 7) == ""
    assert cmd._fallback_note(svc, 8) == "I used your main calendar. "
    assert cmd._fallback_note(SimpleNamespace(fallback_note=""), 9) == ""


def test_calendar_list_permission_error_asks_to_sign_in_again(http):
    _, routes = http
    routes["/users/me/calendarList"] = (403, {})
    with pytest.raises(CalendarReadError, match="sign in to Google again"):
        GoogleCalendarService("tok", "", "", calendar_id="Work").read_events(DAY, 1)


def test_empty_setting_reads_primary(monkeypatch):
    from commands.get_calendar_events.command import ReadCalendarCommand
    monkeypatch.setattr(gsvc, "google_access_token", lambda: "tok")
    cmd = ReadCalendarCommand()
    cmd._storage = MagicMock()
    cmd._storage.get_secret.side_effect = lambda key, **kw: {"CALENDAR_TYPE": "google"}.get(key)
    assert cmd._build_calendar_service().calendar_id == "primary"


def test_add_event_writes_to_the_named_calendar(http, monkeypatch):
    from commands.add_event.command import AddEventCommand
    calls, routes = http
    routes["/users/me/calendarList"] = (200, CAL_LIST)
    routes["/events"] = (201, {"id": "new"})
    monkeypatch.setattr(gsvc, "google_access_token", lambda: "tok")
    cmd = AddEventCommand()
    cmd._storage = MagicMock()
    cmd._storage.get_secret.side_effect = lambda key, **kw: {
        "CALENDAR_TYPE": "google", "CALENDAR_DEFAULT_NAME": "Alexander Berardi"}.get(key)
    assert cmd._write_event({"summary": "x", "start_time": DAY}) == (True, None)
    assert calls[-1][:2] == ("POST", f"{gsvc.BASE_URL}/calendars/abc@group.calendar.google.com/events")


def test_add_event_unknown_calendar_name_writes_to_the_main_calendar(http, monkeypatch):
    from commands.add_event.command import AddEventCommand
    calls, routes = http
    routes["/users/me/calendarList"] = (200, CAL_LIST)
    routes["/events"] = (201, {"id": "new"})
    monkeypatch.setattr(gsvc, "google_access_token", lambda: "tok")
    cmd = AddEventCommand()
    cmd._storage = MagicMock()
    cmd._storage.get_secret.side_effect = lambda key, **kw: {
        "CALENDAR_TYPE": "google", "CALENDAR_DEFAULT_NAME": "Work"}.get(key)
    assert cmd._write_event({"summary": "x", "start_time": DAY}) == (True, None)
    assert calls[-1][:2] == ("POST", f"{gsvc.BASE_URL}/calendars/me@gmail.com/events")


def test_microsoft_read_ignores_the_calendar_name(http, monkeypatch):
    """A 'Calendar' (or any) default name never reaches Microsoft: it reads every calendar."""
    from commands.get_calendar_events.command import ReadCalendarCommand
    monkeypatch.setattr(msvc, "microsoft_access_token", lambda: "tok")
    cmd = ReadCalendarCommand()
    cmd._storage = MagicMock()
    cmd._storage.get_secret.side_effect = lambda key, **kw: {
        "CALENDAR_TYPE": "microsoft", "CALENDAR_DEFAULT_NAME": "Calendar"}.get(key)
    assert isinstance(cmd._build_calendar_service(), MicrosoftCalendarService)


TWO_CALS = ("<multistatus>"
            "<response><href>/cal/</href><propstat><prop><resourcetype><collection/></resourcetype></prop></propstat></response>"
            "<response><href>/cal/fam/</href><propstat><prop><displayname>Berardi Family</displayname>"
            "<resourcetype><collection/><C:calendar/></resourcetype></prop></propstat></response>"
            "<response><href>/cal/home/</href><propstat><prop><displayname>Home</displayname>"
            "<resourcetype><collection/><C:calendar/></resourcetype></prop></propstat></response>"
            "<response><href>/cal/todo/</href><propstat><prop><displayname>Reminders</displayname>"
            "<resourcetype><collection/><C:calendar/></resourcetype>"
            '<C:supported-calendar-component-set><C:comp name="VTODO"/></C:supported-calendar-component-set>'
            "</prop></propstat></response></multistatus>")


def _ics(uid, hour):
    return (f"<multistatus><response><C:calendar-data>BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:{uid}\nSUMMARY:{uid}\n"
            f"DTSTART:20261228T{hour:02d}0000Z\nDTEND:20261228T{hour + 1:02d}0000Z\nEND:VEVENT\nEND:VCALENDAR\n"
            "</C:calendar-data></response></multistatus>")


def test_no_calendar_picked_reads_every_calendar():
    svc = ICloudCalendarService("u", "p", "", "https://dav.example")
    # iCloud: signed in at caldav.icloud.com, the calendars live on the home's host (pNN-caldav)
    svc._authenticated, svc.calendar_home_url = True, "https://p71.example/cal/"
    reports = {"/cal/fam/": _ics("school", 15), "/cal/home/": _ics("dentist", 9),
               "/cal/todo/": "<multistatus></multistatus>"}
    asked = []

    def request(method, url, **kw):
        if method == "PROPFIND":
            return httpx.Response(207, text=TWO_CALS)
        asked.append(url)
        return httpx.Response(207, text=reports[url.removeprefix("https://p71.example")])

    svc.session = SimpleNamespace(request=request)
    events = svc.read_events(DAY, 1)
    assert sorted(asked) == ["https://p71.example/cal/fam/", "https://p71.example/cal/home/", "https://p71.example/cal/todo/"]
    assert [e.summary for e in events] == ["dentist", "school"]


def test_calendars_are_read_at_the_same_time():
    """Each calendar's REPORT is a round trip (~170 ms on iCloud): they overlap, not queue."""
    import threading
    import time
    svc = ICloudCalendarService("u", "p", "", "https://dav.example")
    svc._authenticated, svc.calendar_home_url = True, "https://p71.example/cal/"
    inside, most, lock = 0, 0, threading.Lock()

    def request(method, url, **kw):
        nonlocal inside, most
        if method == "PROPFIND":
            return httpx.Response(207, text=TWO_CALS)
        with lock:
            inside += 1
            most = max(most, inside)
        time.sleep(0.2)
        with lock:
            inside -= 1
        return httpx.Response(207, text=_ics("dentist", 9) if url.endswith("/home/") else "<multistatus></multistatus>")

    svc.session = SimpleNamespace(request=request)
    assert [e.summary for e in svc.read_events(DAY, 1)] == ["dentist"]
    assert most == 3


def test_no_calendar_picked_adds_to_home():
    svc = ICloudCalendarService("u", "p", "", "https://dav.example")
    svc.calendar_home_url = "https://dav.example/cal/"
    svc.session = SimpleNamespace(request=lambda method, url, **kw: httpx.Response(207, text=TWO_CALS))
    assert svc._resolve_collection_url() == "https://dav.example/cal/home/"


def test_picked_calendar_is_read_on_the_homes_host():
    svc = ICloudCalendarService("u", "p", "Berardi Family", "https://dav.example")
    svc._authenticated, svc.calendar_home_url = True, "https://p71.example/cal/"
    asked = []

    def request(method, url, **kw):
        if method == "PROPFIND":
            return httpx.Response(207, text=TWO_CALS)
        asked.append(url)
        return httpx.Response(207, text=_ics("school", 15))

    svc.session = SimpleNamespace(request=request)
    assert [e.summary for e in svc.read_events(DAY, 1)] == ["school"]
    assert asked == ["https://p71.example/cal/fam/"]
