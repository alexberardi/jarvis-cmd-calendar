"""Google Calendar REST client using OAuth2 Bearer tokens.

Thin async-free wrapper around the Google Calendar v3 API.
Same interface as ICloudCalendarService: list_events via read_events().
The token comes from the household's shared Google sign-in (jarvisd), or from the
legacy google_calendar sign-in (GOOGLE_ACCESS_TOKEN) until the member signs in again.
A failed read raises CalendarReadError with the reason to tell the person (401 also flags re-auth).
Reads cover every calendar shown in Google Calendar. An unknown CALENDAR_DEFAULT_NAME writes to
the main calendar and sets fallback_note.
"""

from datetime import datetime, timedelta
from typing import List
from urllib.parse import quote

import httpx
from concurrent.futures import ThreadPoolExecutor

try:
    from jarvis_log_client import JarvisLogger
except ImportError:
    import logging

    class JarvisLogger:
        def __init__(self, **kw): self._log = logging.getLogger(kw.get("service", __name__))
        def info(self, msg, **kw): self._log.info(msg)
        def warning(self, msg, **kw): self._log.warning(msg)
        def error(self, msg, **kw): self._log.error(msg)
        def debug(self, msg, **kw): self._log.debug(msg)

from get_calendar_events_shared.icloud_calendar_service import CalendarEvent, CalendarReadError

logger = JarvisLogger(service="jarvis-node")

BASE_URL = "https://www.googleapis.com/calendar/v3"
# readonly for get_calendar_events, calendar.events for add_event.
SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]
GOOGLE_NOT_CONNECTED = "Google isn't connected: sign in to Google under Accounts in the Jarvis app"
GOOGLE_NEEDS_PERMISSION = "Calendar needs permission: sign in to Google again under Accounts in the Jarvis app"
GOOGLE_UNREACHABLE = "Couldn't reach Google Calendar: try again in a bit"


def google_access_token() -> str | None:
    """The asking person's Google token from the shared sign-in, or None."""
    try:
        from jarvis_command_sdk import get_access_token  # SDK 0.34.0+
    except ImportError:
        return None
    return get_access_token("google")


def resolve_google_token(storage) -> str | None:
    """Shared sign-in first, then the legacy google_calendar token (until the member re-signs in)."""
    return google_access_token() or storage.get_secret("GOOGLE_ACCESS_TOKEN", scope="user")


OTHER_TIMEOUT = 5.0  # a calendar besides the main one; a hung shared calendar mustn't hold up the answer


def read_others(fetch, ids: list) -> list:
    """Read the other calendars at once; one that fails or hangs is skipped (logged)."""
    def one(cal_id):
        try:
            return fetch(cal_id)
        except Exception:  # refused, hung, or not JSON (a proxy page): the other calendars still count
            logger.warning("Skipping a calendar that failed to read")
            return []
    if not ids:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(ids))) as pool:
        return [item for got in pool.map(one, ids) for item in got]


def _unique_by_start(events: List[CalendarEvent]) -> List[CalendarEvent]:
    """Sorted by start; an event in two calendars (an invite on a shared calendar) once."""
    seen: set = set()
    out = []
    for e in sorted(events, key=lambda e: e.start_time):
        key = (e.id, e.start_time)
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out


def _node_local_tz():
    """The node's local timezone, or None off a node / when unresolvable."""
    try:
        from zoneinfo import ZoneInfo

        from utils.timezone_util import get_user_timezone
        return ZoneInfo(get_user_timezone())
    except Exception:  # noqa: BLE001 — not on a node / tz lookup failed
        return None


class GoogleCalendarService:
    """REST client for Google Calendar v3 API."""

    def __init__(
        self,
        access_token: str,
        refresh_token: str,
        client_id: str,
        calendar_id: str = "primary",
    ) -> None:
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.client_id = client_id
        self.calendar_id = calendar_id
        self.fallback_note = ""
        self._authenticated = True

    def read_events(self, date: datetime | None = None, look_ahead_days: int = 1) -> List[CalendarEvent]:
        """Fetch events from Google Calendar for a date range.

        Args:
            date: Start date (default: now).
            look_ahead_days: Number of days to fetch.

        Returns:
            List of CalendarEvent objects.
        """
        if date is None:
            date = datetime.now()

        time_min = date.strftime("%Y-%m-%dT00:00:00Z")
        time_max = (date + timedelta(days=look_ahead_days)).strftime("%Y-%m-%dT00:00:00Z")

        params = {
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "50",
        }

        # Every calendar shown in Google Calendar; CALENDAR_DEFAULT_NAME is only where new events go.
        # shortcut: one page (250 calendars); page through nextPageToken if a household ever has more.
        listed = self._get(f"{BASE_URL}/users/me/calendarList", {"maxResults": "250"}).json().get("items", [])
        main = next((c["id"] for c in listed if c.get("primary")), "primary")
        others = [c["id"] for c in listed if c.get("selected") and not c.get("primary")
                  and c.get("accessRole") != "freeBusyReader"]  # free/busy only: no event details
        # The main calendar's errors are the read's; another calendar (a shared one you lost
        # access to, a rate limit) is skipped without calling the sign-in bad.
        items = self._get(f"{BASE_URL}/calendars/{quote(main, safe='@')}/events", params).json().get("items", [])
        items += read_others(lambda cal_id: self._get(
            f"{BASE_URL}/calendars/{quote(cal_id, safe='@')}/events", params, OTHER_TIMEOUT).json().get("items", []), others)
        self._authenticated = True  # the main calendar answered: a skipped one says nothing about the sign-in
        return _unique_by_start(self._parse_events(items))

    def _get(self, url: str, params: dict, timeout: float = 15.0) -> httpx.Response:
        """GET from the API, or raise CalendarReadError with the reason to tell the person."""
        try:
            response = httpx.get(url, params=params, headers={"Authorization": f"Bearer {self.access_token}"}, timeout=timeout)
        except Exception as e:
            logger.error("Google Calendar request failed", error=str(e))
            raise CalendarReadError(GOOGLE_UNREACHABLE) from e
        if response.status_code in (401, 403):
            # 403 is a token without the calendar scope: only a new sign-in fixes either.
            logger.warning("Google Calendar refused the token", status_code=response.status_code)
            self._authenticated = False
            if response.status_code == 401:
                self._flag_reauth()
            raise CalendarReadError(GOOGLE_NEEDS_PERMISSION)
        if response.is_error:
            logger.error("Google Calendar API error", status_code=response.status_code)
            raise CalendarReadError(GOOGLE_UNREACHABLE)
        return response

    def _resolved_calendar_id(self) -> str:
        """CALENDAR_DEFAULT_NAME is the name Google Calendar shows: look its id up once.
        "primary" and anything that already looks like an id (has an @) are used as they are."""
        if self.calendar_id == "primary" or "@" in self.calendar_id:
            return self.calendar_id
        # shortcut: one page (250 calendars); page through nextPageToken if a household ever has more.
        items = self._get(f"{BASE_URL}/users/me/calendarList", {"maxResults": "250"}).json().get("items", [])
        wanted = self.calendar_id.strip().casefold()
        for item in items:
            if wanted in ((item.get("summaryOverride") or "").casefold(), (item.get("summary") or "").casefold()):
                self.calendar_id = item["id"]
                return self.calendar_id
        # No match (e.g. the owner's name, which Google shows for the primary but the API doesn't):
        # use the main calendar rather than fail, and say so once (fallback_note).
        primary = next((item["id"] for item in items if item.get("primary")), "primary")
        self.fallback_note = (f"I couldn't find a Google calendar named '{self.calendar_id}', "
                              f"so I used your main calendar ({primary}). ")
        logger.warning("Google calendar name not found, using primary", calendar_name=self.calendar_id, used=primary)
        self.calendar_id = primary
        return self.calendar_id

    def create_event(self, event_data: dict) -> bool:
        """Create an event on Google Calendar via the v3 API.

        Mirrors ICloudCalendarService.add_event's contract — same event_data
        keys (``summary``, ``start_time``, ``end_time``, optional ``location`` /
        ``description``) — so the add_event command can call either backend with
        one mapped dict.

        NOTE (write scope / re-consent): this needs the
        ``https://www.googleapis.com/auth/calendar.events`` OAuth scope. The read
        command previously requested only ``calendar.readonly``; users who
        authenticated before the scope bump must re-consent before writes
        succeed (a stale read-only token 401s here → _flag_reauth).

        TODO: naive datetimes serialize without an offset; if a household reports
        events landing in the wrong timezone, thread a "timeZone" field through
        from the caller. iCloud (the primary backend) is unaffected.

        Returns True on 200/201.
        """
        start_time = event_data.get("start_time")
        end_time = event_data.get("end_time")
        if start_time is None:
            logger.error("Google Calendar create_event missing start_time")
            return False
        if end_time is None:
            end_time = start_time + timedelta(hours=1)

        body: dict = {
            "summary": event_data.get("summary", "New Event"),
            "start": {"dateTime": start_time.isoformat()},
            "end": {"dateTime": end_time.isoformat()},
        }
        if event_data.get("location"):
            body["location"] = event_data["location"]
        if event_data.get("description"):
            body["description"] = event_data["description"]

        calendar_id = quote(self._resolved_calendar_id(), safe="@")  # CalendarReadError: the caller says why
        try:
            response = httpx.post(
                f"{BASE_URL}/calendars/{calendar_id}/events",
                json=body,
                headers={"Authorization": f"Bearer {self.access_token}"},
                timeout=15.0,
            )

            if response.status_code == 401:
                logger.warning("Google Calendar returned 401 on create — flagging re-auth")
                self._authenticated = False
                self._flag_reauth()
                return False

            response.raise_for_status()
            return response.status_code in (200, 201)

        except httpx.HTTPStatusError as e:
            logger.error("Google Calendar create_event API error", status_code=e.response.status_code, detail=str(e))
            return False
        except Exception as e:
            logger.error("Google Calendar create_event failed", error=str(e))
            return False

    def _parse_events(self, items: list[dict]) -> List[CalendarEvent]:
        """Convert Google Calendar API items to CalendarEvent objects."""
        events: list[CalendarEvent] = []
        for item in items:
            try:
                start_raw = item.get("start", {})
                end_raw = item.get("end", {})

                is_all_day = "date" in start_raw and "dateTime" not in start_raw

                if is_all_day:
                    start_time = datetime.strptime(start_raw["date"], "%Y-%m-%d")
                    end_time = datetime.strptime(end_raw.get("date", start_raw["date"]), "%Y-%m-%d")
                else:
                    start_time = self._parse_google_datetime(start_raw.get("dateTime", ""))
                    end_time = self._parse_google_datetime(end_raw.get("dateTime", ""))

                if not start_time or not end_time:
                    continue

                events.append(CalendarEvent(
                    id=item.get("id", ""),
                    summary=item.get("summary", "No Title"),
                    start_time=start_time,
                    end_time=end_time,
                    location=item.get("location"),
                    description=item.get("description"),
                    is_all_day=is_all_day,
                    is_free=item.get("transparency") == "transparent",
                ))
            except Exception as e:
                logger.debug("Skipping unparseable Google Calendar event", error=str(e))
                continue
        return events

    @staticmethod
    def _parse_google_datetime(dt_str: str) -> datetime | None:
        """Parse an RFC 3339 datetime from Google to the node's LOCAL wall-clock
        (NAIVE).

        Google encodes the true instant with an offset ("...-07:00") or as UTC
        ("...Z"). We parse that instant, convert it to the node's local timezone,
        and drop tzinfo — so the rest of the calendar stack (which assumes
        naive == local wall-clock) and the command's ``_event_iso`` tz-attach yield
        the CORRECT absolute time. The old ``.replace(tzinfo=None)`` kept the raw
        wall-clock (UTC for a "Z" event, or a foreign offset for a cross-tz event),
        which ``_event_iso`` then mis-stamped with the node tz → the leave-by
        reminder fired hours off.
        """
        if not dt_str:
            return None
        # Strip the colon in a "+HH:MM"/"-HH:MM" offset for %z ("Z" parses directly).
        if len(dt_str) >= 6 and dt_str[-3] == ":" and dt_str[-6] in "+-":
            dt_str = dt_str[:-3] + dt_str[-2:]
        try:
            aware = datetime.strptime(dt_str, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
        local = _node_local_tz()
        if local is not None:
            return aware.astimezone(local).replace(tzinfo=None)
        # Node tz unresolvable (non-node / tests): keep the instant's own wall-clock.
        return aware.replace(tzinfo=None)

    @staticmethod
    def _flag_reauth() -> None:
        """Flag the google_calendar provider as needing re-authentication."""
        try:
            from services.command_auth_service import set_needs_auth
            set_needs_auth("google_calendar", "401 Unauthorized from Google Calendar API")
        except Exception:
            pass
