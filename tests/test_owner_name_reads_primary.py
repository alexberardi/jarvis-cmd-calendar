"""#242 repro: the owner's name (what Google Calendar shows for the primary) reads the primary."""
import pytest
from get_calendar_events_shared import google_calendar_service as gsvc
from get_calendar_events_shared.google_calendar_service import GoogleCalendarService
from get_calendar_events_shared.icloud_calendar_service import CalendarReadError
from tests.test_read_failures import http, DAY  # noqa: F401

REAL = {"items": [{"id": "me@gmail.com", "summary": "me@gmail.com", "primary": True},
                  {"id": "en.usa#holiday@group.v.calendar.google.com", "summary": "Holidays in United States"}]}

def test_owner_name_reads_primary(http):
    calls, routes = http
    routes["/users/me/calendarList"] = (200, REAL)
    routes["/events"] = (200, {"items": []})
    GoogleCalendarService("tok", "", "", calendar_id="Alexander Berardi").read_events(DAY, 1)
    assert calls[-1][1] == f"{gsvc.BASE_URL}/calendars/me@gmail.com/events"
