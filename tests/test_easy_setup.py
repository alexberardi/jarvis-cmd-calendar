"""Easy setup: CALENDAR_TYPE as a pick-list
(icloud, google, caldav), and the first read after setup naming the calendars it found."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from get_calendar_events_shared.icloud_calendar_service import ICloudCalendarService

def _cmd(cls, secrets):
    c = cls()
    c._storage = MagicMock()
    c._storage.get_secret.side_effect = lambda key, **kw: secrets.get(key)
    c._storage.get.return_value = None
    return c


@pytest.fixture
def read_cls():
    from commands.get_calendar_events.command import ReadCalendarCommand
    return ReadCalendarCommand


@pytest.fixture
def add_cls():
    from commands.add_event.command import AddEventCommand
    return AddEventCommand


def _by_key(secrets):
    return {s.key: s for s in secrets}


# --- pick-list -----------------------------------------------------------------------------

@pytest.mark.parametrize("cal_type", ["icloud", "google", "microsoft", "caldav"])
def test_calendar_type_is_a_pick_list_everywhere(read_cls, add_cls, cal_type):
    read = _cmd(read_cls, {"CALENDAR_TYPE": cal_type})
    add = _cmd(add_cls, {"CALENDAR_TYPE": cal_type})
    for secrets in (read.required_secrets, read.all_possible_secrets, add.required_secrets):
        assert _by_key(secrets)["CALENDAR_TYPE"].enum_values == ["icloud", "google", "microsoft", "caldav"]


@pytest.mark.parametrize("cls_name", ["read_cls", "add_cls"])
def test_server_url_shows_and_is_required_only_for_other_caldav(request, cls_name):
    cls = request.getfixturevalue(cls_name)
    caldav = _by_key(_cmd(cls, {"CALENDAR_TYPE": "caldav"}).required_secrets)
    assert caldav["CALENDAR_URL"].required
    assert {"CALENDAR_USERNAME", "CALENDAR_PASSWORD"} <= caldav.keys()
    icloud = _by_key(_cmd(cls, {"CALENDAR_TYPE": "icloud"}).required_secrets)
    assert "CALENDAR_URL" not in icloud
    assert {"CALENDAR_USERNAME", "CALENDAR_PASSWORD"} <= icloud.keys()
    assert "CALENDAR_URL" not in _by_key(_cmd(cls, {"CALENDAR_TYPE": "google"}).required_secrets)


def test_caldav_builds_the_caldav_service_with_its_url(read_cls):
    cmd = _cmd(read_cls, {"CALENDAR_TYPE": "caldav", "CALENDAR_USERNAME": "u", "CALENDAR_PASSWORD": "p",
                          "CALENDAR_URL": "http://radicale.local:5232/"})
    service = cmd._build_calendar_service()
    assert isinstance(service, ICloudCalendarService)
    assert service.base_urls == ["http://radicale.local:5232"]


def test_icloud_still_honors_a_saved_server_url(read_cls):
    cmd = _cmd(read_cls, {"CALENDAR_TYPE": "icloud", "CALENDAR_USERNAME": "u", "CALENDAR_PASSWORD": "p",
                          "CALENDAR_URL": "http://radicale.local:5232"})
    assert cmd._build_calendar_service().base_urls == ["http://radicale.local:5232"]


def test_caldav_without_a_url_is_a_setup_error(read_cls):
    from commands.get_calendar_events.command import CalendarConfigurationError
    cmd = _cmd(read_cls, {"CALENDAR_TYPE": "caldav", "CALENDAR_USERNAME": "u", "CALENDAR_PASSWORD": "p"})
    with pytest.raises(CalendarConfigurationError):
        cmd._build_calendar_service()


def test_setup_guides(read_cls):
    icloud = _cmd(read_cls, {"CALENDAR_TYPE": "icloud"}).setup_guide
    assert icloud.index("https://account.apple.com/account/manage/section/security") < icloud.index("xxxx-xxxx-xxxx-xxxx")
    assert "first" in icloud.lower()
    assert "Server URL" in _cmd(read_cls, {"CALENDAR_TYPE": "caldav"}).setup_guide


# --- connection check ----------------------------------------------------------------------

LIST = """<?xml version="1.0" encoding="UTF-8"?>
<multistatus xmlns="DAV:">
<response><href>/1/calendars/</href><propstat><prop><displayname>Proxy</displayname><resourcetype><collection/><C:calendar-proxy-read/></resourcetype></prop></propstat></response>
<response><href>/1/calendars/inbox/</href><propstat><prop><displayname>Inbox</displayname>
<resourcetype><collection/><schedule-inbox xmlns="urn:ietf:params:xml:ns:caldav"/></resourcetype></prop></propstat></response>
<response><href>/1/calendars/A/</href><propstat><prop><displayname>Home</displayname>
<resourcetype><collection/><calendar xmlns="urn:ietf:params:xml:ns:caldav"/></resourcetype></prop></propstat></response>
<response><href>/1/calendars/B/</href><propstat><prop><resourcetype><d:collection/><C:calendar/></resourcetype>
<displayname>Work &amp; School</displayname></prop></propstat></response>
</multistatus>"""


def test_calendar_names_lists_only_calendars():
    assert ICloudCalendarService._calendar_names(LIST) == ["Home", "Work & School"]


def test_first_read_names_the_calendars_once(read_cls):
    cmd = _cmd(read_cls, {"CALENDAR_TYPE": "icloud", "CALENDAR_USERNAME": "me@icloud.com"})
    service = SimpleNamespace(read_events=lambda *a: [], _authenticated=True, calendar_names=["Home", "Work"])
    cmd._build_calendar_service = lambda: service
    req = SimpleNamespace(user_id=7, voice_command="what's on today")

    first = cmd.run(req, resolved_datetimes=["2026-12-22"]).context_data["message"]
    assert first.startswith("Your calendar is connected. I can see Home and Work.")
    saved_key, saved = cmd._storage.save.call_args.args
    assert saved_key == "connected:7"

    cmd._storage.get.side_effect = lambda key: saved if key == saved_key else None
    again = cmd.run(req, resolved_datetimes=["2026-12-22"]).context_data["message"]
    assert "connected" not in again


def test_unset_type_guide_covers_google_icloud_and_caldav(read_cls):
    # The computer's setup page has no user: it must not show an iCloud-only guide (12-29).
    guide = _cmd(read_cls, {}).setup_guide
    assert "Google" in guide and "iCloud" in guide and "CalDAV" in guide
    assert "Authenticate with Google Calendar" not in guide


def test_credential_fields_wait_for_icloud_or_caldav(read_cls):
    # A Google member sees no Apple ID or password field until they pick iCloud or CalDAV (12-29).
    by_key = {s.key: s for s in read_cls().all_possible_secrets}
    for key in ("CALENDAR_USERNAME", "CALENDAR_PASSWORD"):
        assert by_key[key].show_when == {"CALENDAR_TYPE": ["icloud", "caldav"]}
    assert by_key["CALENDAR_URL"].show_when == {"CALENDAR_TYPE": ["caldav"]}


def test_setup_page_hides_apple_id_until_icloud_is_picked(read_cls):
    # The computer's setup page is described with no member, so the type falls back to icloud;
    # the Apple ID fields it declares there must still wait for an explicit iCloud pick (12-29).
    by_key = {s.key: s for s in _cmd(read_cls, {}).required_secrets}
    for key in ("CALENDAR_USERNAME", "CALENDAR_PASSWORD"):
        assert by_key[key].show_when == {"CALENDAR_TYPE": ["icloud"]}
        assert by_key[key].is_shown({"CALENDAR_TYPE": "icloud"})
        assert not by_key[key].is_shown({"CALENDAR_TYPE": ""})

