"""Google Calendar through the shared Google sign-in (Accounts), with the old
google_calendar token as a fallback until the member signs in again."""

from datetime import datetime
from unittest.mock import MagicMock

import httpx
import pytest

import get_calendar_events_shared.google_calendar_service as gsvc
from get_calendar_events_shared.google_calendar_service import GoogleCalendarService
from get_calendar_events_shared.icloud_calendar_service import CalendarReadError

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]


def _cmd(secrets, cls=None):
    if cls is None:
        from commands.get_calendar_events.command import ReadCalendarCommand as cls
    c = cls()
    c._storage = MagicMock()
    c._storage.get_secret.side_effect = lambda key, **kw: secrets.get(key)
    return c


# --- auth config, both providers ------------------------------------------------------

def test_google_authentication_is_the_shared_google_sign_in():
    auth = _cmd({"CALENDAR_TYPE": "google"}).authentication
    assert (auth.type, auth.provider) == ("oauth", "google")
    assert auth.scopes == GOOGLE_SCOPES
    assert auth.shared and auth.to_dict()["shared"] is True
    assert not auth.client_id and not auth.requires_background_refresh


def test_microsoft_authentication_is_the_shared_microsoft_sign_in():
    auth = _cmd({"CALENDAR_TYPE": "microsoft"}).authentication
    assert (auth.type, auth.provider) == ("oauth", "microsoft")
    assert auth.scopes == ["Calendars.ReadWrite"] and auth.shared


@pytest.mark.parametrize("cal_type", ["icloud", "caldav"])
def test_password_calendars_need_no_oauth(cal_type):
    assert _cmd({"CALENDAR_TYPE": cal_type}).authentication is None


def test_google_needs_no_secrets_of_its_own():
    from commands.add_event.command import AddEventCommand
    for cls in (None, AddEventCommand):
        keys = {s.key for s in _cmd({"CALENDAR_TYPE": "google"}, cls).required_secrets}
        assert keys == {"CALENDAR_TYPE", "CALENDAR_DEFAULT_NAME"}


# --- token resolution ---------------------------------------------------------------------

def test_token_comes_from_the_sdk_shared_sign_in(monkeypatch):
    import jarvis_command_sdk
    seen = []
    monkeypatch.setattr(jarvis_command_sdk, "get_access_token", lambda p: seen.append(p) or "tok")
    assert gsvc.google_access_token() == "tok" and seen == ["google"]


def test_shared_token_wins_over_the_legacy_one(monkeypatch):
    monkeypatch.setattr(gsvc, "google_access_token", lambda: "shared")
    cmd = _cmd({"CALENDAR_TYPE": "google", "GOOGLE_ACCESS_TOKEN": "legacy"})
    assert cmd._build_calendar_service().access_token == "shared"


def test_legacy_google_calendar_token_still_works(monkeypatch):
    monkeypatch.setattr(gsvc, "google_access_token", lambda: None)
    cmd = _cmd({"CALENDAR_TYPE": "google", "GOOGLE_ACCESS_TOKEN": "legacy", "CALENDAR_DEFAULT_NAME": "Work"})
    svc = cmd._build_calendar_service()
    assert isinstance(svc, GoogleCalendarService)
    assert (svc.access_token, svc.calendar_id) == ("legacy", "Work")


def test_not_signed_in_asks_to_connect_google(monkeypatch):
    from commands.get_calendar_events.command import CalendarConfigurationError
    monkeypatch.setattr(gsvc, "google_access_token", lambda: None)
    with pytest.raises(CalendarConfigurationError, match="sign in to Google under Accounts"):
        _cmd({"CALENDAR_TYPE": "google"})._build_calendar_service()


def test_service_rebuilds_when_the_shared_token_changes(monkeypatch):
    tokens = iter(["t1", "t1", "t2"])
    monkeypatch.setattr(gsvc, "google_access_token", lambda: next(tokens))
    cmd = _cmd({"CALENDAR_TYPE": "google"})
    first = cmd._build_calendar_service()
    assert first.access_token == "t1"
    assert cmd._build_calendar_service() is first
    assert cmd._build_calendar_service().access_token == "t2"


def test_add_event_resolves_the_token_the_same_way(monkeypatch):
    from commands.add_event.command import AddEventCommand
    written = []
    monkeypatch.setattr(GoogleCalendarService, "create_event", lambda self, data: written.append(self.access_token) or True)

    monkeypatch.setattr(gsvc, "google_access_token", lambda: "shared")
    cmd = _cmd({"CALENDAR_TYPE": "google", "GOOGLE_ACCESS_TOKEN": "legacy"}, AddEventCommand)
    assert cmd._write_event({"summary": "x"}) == (True, None)

    monkeypatch.setattr(gsvc, "google_access_token", lambda: None)
    assert cmd._write_event({"summary": "x"}) == (True, None)
    assert written == ["shared", "legacy"]

    ok, err = _cmd({"CALENDAR_TYPE": "google"}, AddEventCommand)._write_event({"summary": "x"})
    assert not ok and "sign in to Google under Accounts" in err


def test_401_marks_the_sign_in_failed(monkeypatch):
    monkeypatch.setattr(gsvc.httpx, "get", lambda url, **kw: httpx.Response(401, json={}, request=httpx.Request("GET", url)))
    svc = GoogleCalendarService("stale", "", "")
    assert svc._authenticated is True
    with pytest.raises(CalendarReadError, match="sign in to Google again"):
        svc.read_events(datetime(2026, 12, 25), 1)
    assert svc._authenticated is False


def test_icloud_reads_every_calendar_whatever_the_new_events_calendar():
    # a picked calendar is only where new events go; "what's on my calendar" reads them all
    cmd = _cmd({"CALENDAR_TYPE": "icloud", "CALENDAR_USERNAME": "u", "CALENDAR_PASSWORD": "p",
                "CALENDAR_DEFAULT_NAME": "Demo"})
    assert cmd._build_calendar_service().calendar_name == ""
