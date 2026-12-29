"""Unset CALENDAR_TYPE: the member's only shared sign-in wins; none or both stay icloud."""

from unittest.mock import MagicMock

import pytest

import get_calendar_events_shared.google_calendar_service as gsvc
import get_calendar_events_shared.microsoft_calendar_service as msvc
from commands.add_event.command import AddEventCommand
from commands.get_calendar_events.command import ReadCalendarCommand


def _cmd(cls, secrets):
    c = cls()
    c._storage = MagicMock()
    c._storage.get_secret.side_effect = lambda key, **kw: secrets.get(key)
    return c


@pytest.fixture
def signed_in(monkeypatch):
    def set_(*providers):
        monkeypatch.setattr(gsvc, "google_access_token", lambda: "g" if "google" in providers else None)
        monkeypatch.setattr(msvc, "microsoft_access_token", lambda: "m" if "microsoft" in providers else None)
    return set_


@pytest.mark.parametrize("cls", [ReadCalendarCommand, AddEventCommand])
@pytest.mark.parametrize("providers, expected", [
    (("google",), "google"),
    (("microsoft",), "microsoft"),
    ((), "icloud"),
    (("google", "microsoft"), "icloud"),
])
def test_unset_type_uses_the_only_shared_sign_in(signed_in, cls, providers, expected):
    signed_in(*providers)
    assert _cmd(cls, {})._get_calendar_type() == expected


@pytest.mark.parametrize("cls", [ReadCalendarCommand, AddEventCommand])
def test_explicit_type_wins_over_a_sign_in(signed_in, cls):
    signed_in("google")
    assert _cmd(cls, {"CALENDAR_TYPE": "CalDAV"})._get_calendar_type() == "caldav"


def test_unset_type_with_google_builds_the_google_service_and_asks_no_password(signed_in):
    signed_in("google")
    cmd = _cmd(ReadCalendarCommand, {})
    assert isinstance(cmd._build_calendar_service(), gsvc.GoogleCalendarService)
    assert not {"CALENDAR_USERNAME", "CALENDAR_PASSWORD"} & {s.key for s in cmd.required_secrets}
    assert cmd.authentication.provider == "google"


@pytest.mark.parametrize("cls", [ReadCalendarCommand, AddEventCommand])
def test_type_and_default_name_are_optional(signed_in, cls):
    # Signed in to Google with nothing typed: execute must not refuse for a missing
    # CALENDAR_TYPE or CALENDAR_DEFAULT_NAME (staging 12-29).
    signed_in("google")
    required = {s.key for s in _cmd(cls, {}).required_secrets if s.required}
    assert not {"CALENDAR_TYPE", "CALENDAR_DEFAULT_NAME"} & required
