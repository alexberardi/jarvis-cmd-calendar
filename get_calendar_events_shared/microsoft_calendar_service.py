"""Outlook / Microsoft 365 calendar over Microsoft Graph.

Same interface as GoogleCalendarService (read_events, create_event). The token comes
from the household's shared Microsoft sign-in (jarvisd), not from this package's secrets.
A failed read raises CalendarReadError with the reason to tell the person. It always uses
the default Outlook calendar (CALENDAR_DEFAULT_NAME is not read here).
"""

from datetime import datetime, timedelta, timezone
from typing import List

import httpx
from urllib.parse import quote

from get_calendar_events_shared import google_calendar_service as gsvc
from get_calendar_events_shared.google_calendar_service import _node_local_tz, logger
from get_calendar_events_shared.icloud_calendar_service import CalendarEvent, CalendarReadError

BASE_URL = "https://graph.microsoft.com/v1.0"
SCOPES = ["Calendars.ReadWrite"]
MICROSOFT_NEEDS_PERMISSION = "Calendar needs permission: sign in to Microsoft again under Accounts in the Jarvis app"
MICROSOFT_UNREACHABLE = "Couldn't reach Outlook Calendar: try again in a bit"


def microsoft_access_token() -> str | None:
    """The asking person's Microsoft token from the shared sign-in, or None."""
    try:
        from jarvis_command_sdk import get_access_token  # SDK 0.34.0+
    except ImportError:
        return None
    return get_access_token("microsoft")


class MicrosoftCalendarService:
    """REST client for the signed-in person's default Outlook calendar."""

    def __init__(self, access_token: str) -> None:
        self.access_token = access_token
        self._authenticated = True

    def _headers(self) -> dict:
        # Graph answers in UTC; _parse_graph_datetime moves it to the node's wall-clock.
        return {"Authorization": f"Bearer {self.access_token}", "Prefer": 'outlook.timezone="UTC"'}

    def read_events(self, date: datetime | None = None, look_ahead_days: int = 1) -> List[CalendarEvent]:
        if date is None:
            date = datetime.now()
        start = date.replace(hour=0, minute=0, second=0, microsecond=0)
        window = {
            "startDateTime": _window_edge(start),
            "endDateTime": _window_edge(start + timedelta(days=look_ahead_days)),
            "$orderby": "start/dateTime",
            "$top": "50",
            "$select": "id,subject,start,end,isAllDay,location,bodyPreview,showAs,iCalUId",
        }
        # Every calendar, not only the default one (new events still go to the default).
        calendars = self._get_all(f"{BASE_URL}/me/calendars", {"$select": "id,isDefaultCalendar", "$top": "50"})
        # The default calendar's errors are the read's; another one (shared, access lost) is skipped.
        items = self._get_all(f"{BASE_URL}/me/calendarView", window)
        others = [c["id"] for c in calendars if not c.get("isDefaultCalendar")]
        items += gsvc.read_others(lambda cal_id: self._get_all(
            f"{BASE_URL}/me/calendars/{quote(cal_id, safe='')}/calendarView", window, gsvc.OTHER_TIMEOUT), others)
        self._authenticated = True  # the default calendar answered: a skipped one says nothing about the sign-in
        # Graph gives each calendar's copy of a meeting its own id; iCalUId is the meeting's.
        unique: dict = {}
        for i in items:  # the first copy wins: the default calendar's, not a redacted shared one
            unique.setdefault((i.get("iCalUId") or i.get("id"), i.get("start", {}).get("dateTime")), i)
        return gsvc._unique_by_start(self._parse_events(list(unique.values())))

    def _get_all(self, url: str | None, params: dict | None, timeout: float = 15.0) -> list[dict]:
        """GET every page, or raise CalendarReadError with the reason to tell the person."""
        items: list[dict] = []
        while url:
            try:
                response = httpx.get(url, params=params, headers=self._headers(), timeout=timeout)
            except Exception as e:
                logger.error("Microsoft Graph calendar request failed", error=str(e))
                raise CalendarReadError(MICROSOFT_UNREACHABLE) from e
            if response.status_code in (401, 403):
                logger.warning("Microsoft Graph refused the token", status_code=response.status_code)
                self._authenticated = False
                raise CalendarReadError(MICROSOFT_NEEDS_PERMISSION)
            if response.is_error:
                logger.error("Microsoft Graph calendar error", status_code=response.status_code)
                raise CalendarReadError(MICROSOFT_UNREACHABLE)
            data = response.json()
            items.extend(data.get("value", []))
            url, params = data.get("@odata.nextLink"), None  # nextLink carries the query
        return items

    def create_event(self, event_data: dict) -> bool:
        """Same event_data keys as GoogleCalendarService.create_event. True on 201."""
        start_time = event_data.get("start_time")
        if start_time is None:
            logger.error("Microsoft create_event missing start_time")
            return False
        end_time = event_data.get("end_time") or start_time + timedelta(hours=1)
        tz = _node_local_tz()
        tz_name = str(tz) if tz is not None else "UTC"  # Graph takes IANA names
        body: dict = {
            "subject": event_data.get("summary", "New Event"),
            "start": {"dateTime": start_time.replace(tzinfo=None).isoformat(), "timeZone": tz_name},
            "end": {"dateTime": end_time.replace(tzinfo=None).isoformat(), "timeZone": tz_name},
        }
        if event_data.get("location"):
            body["location"] = {"displayName": event_data["location"]}
        if event_data.get("description"):
            body["body"] = {"contentType": "text", "content": event_data["description"]}
        try:
            response = httpx.post(f"{BASE_URL}/me/events", json=body, headers=self._headers(), timeout=15.0)
            if response.status_code == 401:
                logger.warning("Microsoft Graph returned 401 on create")
                self._authenticated = False
                return False
            response.raise_for_status()
            return response.status_code in (200, 201)
        except Exception as e:
            logger.error("Microsoft create_event failed", error=str(e))
            return False

    def _parse_events(self, items: list[dict]) -> List[CalendarEvent]:
        events: list[CalendarEvent] = []
        for item in items:
            try:
                is_all_day = bool(item.get("isAllDay"))
                start_raw = item["start"]["dateTime"]
                end_raw = item["end"]["dateTime"]
                if is_all_day:
                    # All-day events are whole dates; converting them would shift the day.
                    start_time = datetime.strptime(start_raw[:10], "%Y-%m-%d")
                    end_time = datetime.strptime(end_raw[:10], "%Y-%m-%d")
                else:
                    start_time = _parse_graph_datetime(start_raw)
                    end_time = _parse_graph_datetime(end_raw)
                events.append(CalendarEvent(
                    id=item.get("id", ""),
                    summary=item.get("subject") or "No Title",
                    is_free=item.get("showAs") == "free",
                    start_time=start_time,
                    end_time=end_time,
                    location=(item.get("location") or {}).get("displayName") or None,
                    description=item.get("bodyPreview") or None,
                    is_all_day=is_all_day,
                ))
            except Exception as e:
                logger.debug("Skipping unparseable Microsoft calendar event", error=str(e))
        return events


def _window_edge(local_midnight: datetime) -> str:
    """A naive node-local time as ISO 8601 with its offset (Graph reads no offset as UTC)."""
    tz = _node_local_tz()
    if tz is None:
        return local_midnight.strftime("%Y-%m-%dT%H:%M:%SZ")
    return local_midnight.replace(tzinfo=tz).isoformat()


def _parse_graph_datetime(raw: str) -> datetime:
    """Graph's UTC "2026-12-25T15:00:00.0000000" to the node's local wall-clock, naive."""
    aware = datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    local = _node_local_tz()
    return (aware.astimezone(local) if local is not None else aware).replace(tzinfo=None)


def default_calendar_type() -> str:
    """CALENDAR_TYPE when unset: the member's only shared sign-in, else icloud."""
    signed_in = [p for p, token in (("google", gsvc.google_access_token), ("microsoft", microsoft_access_token)) if token()]
    return signed_in[0] if len(signed_in) == 1 else "icloud"
