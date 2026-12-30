import uuid
from datetime import datetime, timedelta
from dataclasses import dataclass
from typing import List, Dict, Any, Optional
import html
import re
from urllib.parse import urljoin, urlparse

import httpx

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

from get_calendar_events_shared.date_util import parse_ical_datetime

logger = JarvisLogger(service="jarvis-node")

_UNREACHABLE = "Couldn't reach your calendar server: try again in a bit"


@dataclass
class CalendarEvent:
    """Data class for calendar events"""
    id: str
    summary: str
    start_time: datetime
    end_time: datetime
    location: Optional[str] = None
    description: Optional[str] = None
    is_all_day: bool = False
    recurrence: Optional[str] = None


class CalendarReadError(RuntimeError):
    """A calendar read failed; the message is the plain reason to tell the person."""


class ICloudCalendarService:
    """Service for interacting with iCloud Calendar using CalDAV protocol"""

    def __init__(self, username: str, password: str, calendar_name: str = "Home", server_url: str = ""):
        """
        Initialize the iCloud Calendar service

        Args:
            username: iCloud username/Apple ID
            password: iCloud app-specific password
            calendar_name: Name of the calendar to use (default: "Home")
        """
        self.username = username
        self.password = password
        self.calendar_name = calendar_name

        # iCloud CalDAV endpoints to try, or the one CalDAV server set in CALENDAR_URL
        self.base_urls = [server_url.rstrip("/")] if server_url else [
            "https://caldav.icloud.com",
            "https://p01-caldav.icloud.com",
            "https://p02-caldav.icloud.com",
            "https://p03-caldav.icloud.com"
        ]
        self.base_url = self.base_urls[0]  # Start with the first one

        self.session = httpx.Client(auth=(username, password), timeout=30.0)
        self._authenticated = False
        self._auth_cache_time = None
        self._auth_cache_duration = 3600  # 1 hour cache
        self.calendar_home_url = None
        self.calendar_names: List[str] = []

    def authenticate(self) -> bool:
        """
        Authenticate with iCloud using CalDAV protocol

        Returns:
            bool: True if authentication successful, False otherwise
        """
        # Check if we have a valid cached authentication
        if (self._authenticated and
            self._auth_cache_time and
            self.calendar_home_url and
            (datetime.now() - self._auth_cache_time).seconds < self._auth_cache_duration):
            logger.debug("Using cached authentication", cache_age_seconds=(datetime.now() - self._auth_cache_time).seconds)
            return True

        logger.info("Authentication cache expired or missing, performing full authentication")

        try:
            # Try each base URL until one works
            for base_url in self.base_urls:
                self.base_url = base_url

                try:
                    # Step 1: Check server capabilities with OPTIONS
                    options_response = self.session.request('OPTIONS', base_url)

                    if options_response.status_code != 200:
                        continue

                    # Step 2: Get current-user-principal from root (as per SabreDAV guide)

                    principal_query = """<?xml version="1.0" encoding="utf-8" ?>
<d:propfind xmlns:d="DAV:">
  <d:prop>
     <d:current-user-principal />
  </d:prop>
</d:propfind>"""

                    principal_headers = {
                        'Content-Type': 'application/xml; charset=utf-8',
                        'Depth': '0'
                    }

                    principal_response = self.session.request('PROPFIND', base_url, content=principal_query, headers=principal_headers)

                    if principal_response.status_code in [200, 207]:
                        # Parse the response to find the principal URL
                        principal_url = self._extract_principal_url(principal_response.text)
                        if principal_url:
                            # Construct the full principal URL
                            if principal_url.startswith('/'):
                                full_principal_url = f"{base_url}{principal_url}"
                            else:
                                full_principal_url = f"{base_url}/{principal_url}"

                            # Step 3: Get calendar-home-set from the principal (as per SabreDAV guide)

                            calendar_home_query = """<?xml version="1.0" encoding="utf-8" ?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
     <c:calendar-home-set />
  </d:prop>
</d:propfind>"""

                            calendar_home_response = self.session.request('PROPFIND', full_principal_url, content=calendar_home_query, headers=principal_headers)

                            if calendar_home_response.status_code in [200, 207]:
                                # Parse the response to find the calendar home URL
                                calendar_home_url = self._extract_calendar_home_url(calendar_home_response.text)
                                if calendar_home_url:
                                    # iCloud returns absolute URLs; other servers a path
                                    calendar_home_url = urljoin(base_url + "/", calendar_home_url)
                                    full_calendar_home_url = calendar_home_url

                                    # Step 4: List calendars from the calendar home (as per SabreDAV guide)

                                    list_calendars_query = """<?xml version="1.0" encoding="utf-8" ?>
<d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
     <d:resourcetype />
     <d:displayname />
     <cs:getctag />
     <c:supported-calendar-component-set />
  </d:prop>
</d:propfind>"""

                                    list_headers = {
                                        'Content-Type': 'application/xml; charset=utf-8',
                                        'Depth': '1'
                                    }

                                    list_response = self.session.request('PROPFIND', full_calendar_home_url, content=list_calendars_query, headers=list_headers)

                                    if list_response.status_code in [200, 207]:
                                        # Success! We've completed the full CalDAV discovery sequence
                                        self._authenticated = True
                                        self.calendar_home_url = calendar_home_url
                                        self.calendar_names = self._calendar_names(list_response.text)
                                        self._auth_cache_time = datetime.now()
                                        logger.info("Authentication successful, caching credentials for 1 hour")
                                        return True

                except Exception as e:
                    continue

            return False

        except Exception as e:
            return False

    def clear_auth_cache(self):
        """Clear the authentication cache to force re-authentication"""
        self._authenticated = False
        self._auth_cache_time = None
        self.calendar_home_url = None

    def is_authenticated(self) -> bool:
        """Check if currently authenticated (including cache validity)"""
        if (self._authenticated and
            self._auth_cache_time and
            self.calendar_home_url and
            (datetime.now() - self._auth_cache_time).seconds < self._auth_cache_duration):
            return True
        return False

    def get_cache_status(self) -> dict:
        """Get the current authentication cache status for debugging"""
        if not self._auth_cache_time:
            return {
                "cached": False,
                "reason": "No cache time set"
            }

        cache_age = (datetime.now() - self._auth_cache_time).seconds
        cache_valid = cache_age < self._auth_cache_duration

        return {
            "cached": self._authenticated and cache_valid,
            "cache_age_seconds": cache_age,
            "cache_duration_seconds": self._auth_cache_duration,
            "cache_valid": cache_valid,
            "has_calendar_home_url": bool(self.calendar_home_url),
            "authenticated": self._authenticated
        }

    @staticmethod
    def _prop_href(response_text: str, prop: str) -> str | None:
        """The href inside a DAV property, whatever namespace prefix the server uses (iCloud
        writes d:/c:, Radicale none or C:)."""
        m = re.search(r"<(?:[\w-]+:)?%s\b[^>]*>\s*<(?:[\w-]+:)?href\b[^>]*>([^<]+)</" % re.escape(prop),
                      response_text or "", re.IGNORECASE)
        return m.group(1).strip() if m else None

    def _extract_principal_url(self, response_text: str) -> str:
        """Extract the principal URL from the current-user-principal response"""
        return self._prop_href(response_text, "current-user-principal")

    def _extract_calendar_home_url(self, response_text: str) -> str:
        """Extract the calendar home URL from the calendar-home-set response"""
        return self._prop_href(response_text, "calendar-home-set")

    def _find_calendar_url(self, response_text: str, calendar_name: str) -> str:
        """Find the URL of a specific calendar by name: the href of the <response> whose
        displayname matches (case-insensitive), on one line or many, with any namespace prefix."""
        p = r"(?:[\w-]+:)?"
        for block in re.findall(r"<%sresponse\b[^>]*>(.*?)</%sresponse>" % (p, p), response_text or "", re.S | re.I):
            href = re.search(r"<%shref\b[^>]*>([^<]+)</" % p, block, re.I)
            name = re.search(r"<%sdisplayname\b[^>]*>([^<]*)</" % p, block, re.I)
            if href and name and name.group(1).strip().lower() == calendar_name.lower():
                return href.group(1).strip()
        return None

    def read_events(self, date: Optional[datetime] = None, look_ahead_days: int = 1) -> List[CalendarEvent]:
        """
        Read calendar events for a specific date or date range

        Args:
            date: Start date (default: today)
            look_ahead_days: Number of days to look ahead (default: 1)

        Returns:
            List of CalendarEvent objects
        """
        if not self._authenticated and not self.authenticate():
            raise CalendarReadError("Calendar sign-in failed: check your calendar username and password")

        if date is None:
            date = datetime.now()

        # Calculate date range
        end_date = date + timedelta(days=look_ahead_days)

        try:
            # Build CalDAV query for events in date range
            # According to OneCal, we need to discover the actual calendar URL first

            # Use the discovered calendar home URL directly (it already contains /calendars/)
            if not getattr(self, 'calendar_home_url', None):
                raise CalendarReadError(_UNREACHABLE)

            calendars_url = self.calendar_home_url

            # Use PROPFIND to discover calendars as per OneCal article
            propfind_query = """<?xml version="1.0" encoding="utf-8" ?>
<D:propfind xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
    <D:prop>
        <D:resourcetype/>
        <D:displayname/>
        <D:getctag/>
        <C:supported-calendar-component-set/>
    </D:prop>
</D:propfind>"""

            propfind_headers = {
                'Content-Type': 'application/xml; charset=utf-8',
                'Depth': '1'
            }

            try:
                logger.debug("Discovering calendars", url=calendars_url)
                calendars_response = self.session.request('PROPFIND', calendars_url, content=propfind_query, headers=propfind_headers)
                logger.debug("Calendar discovery response", status_code=calendars_response.status_code)

                if calendars_response.status_code in [200, 207]:
                    # Parse the calendar list to find the specific calendar we want
                    if self.calendar_name:
                        calendar_url = self._find_calendar_url(calendars_response.text, self.calendar_name)
                        if not calendar_url:
                            names = ", ".join(self._calendar_names(calendars_response.text)) or "none found"
                            raise CalendarReadError(f"No calendar named '{self.calendar_name}'. Your calendars: {names}")
                        hrefs = [calendar_url]
                    else:
                        # No calendar picked: read every calendar the account has.
                        hrefs = [h for _, h in self._calendars(calendars_response.text)]

                    # Now try to query events using the calendar-query REPORT
                    # This follows the OneCal article's approach

                    # Debug: Show the exact dates being used
                    logger.debug("Querying calendar for date range", start=date.strftime('%Y-%m-%d %H:%M:%S'), end=end_date.strftime('%Y-%m-%d %H:%M:%S'))

                    calendar_query = f"""<?xml version="1.0" encoding="utf-8" ?>
<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
    <D:prop>
        <D:getetag/>
        <C:calendar-data/>
    </D:prop>
    <C:filter>
        <C:comp-filter name="VCALENDAR">
            <C:comp-filter name="VEVENT">
                <C:time-range start="{date.strftime('%Y%m%dT%H%M%SZ')}" end="{end_date.strftime('%Y%m%dT%H%M%SZ')}"/>
            </C:comp-filter>
        </C:comp-filter>
    </C:filter>
</C:calendar-query>"""



                    headers = {
                        'Content-Type': 'application/xml; charset=utf-8',
                        'Depth': '1'
                    }

                    events, answered = [], False
                    for href in hrefs:
                        url = f"{self.base_url}{href}" if href.startswith('/') else href
                        response = self.session.request('REPORT', url, content=calendar_query, headers=headers)
                        if response.status_code in [200, 207]:  # CalDAV returns 207 Multi-Status for successful queries
                            answered = True
                            events.extend(self._parse_calendar_response(response.text, date, end_date))
                        else:
                            logger.warning("Calendar query failed", status_code=response.status_code, href=href)
                    if hrefs and not answered:
                        raise CalendarReadError(_UNREACHABLE)
                    return sorted(events, key=lambda e: e.start_time)

                else:
                    logger.warning("Calendar discovery failed", status_code=calendars_response.status_code)
                    raise CalendarReadError(_UNREACHABLE)

            except CalendarReadError:
                raise
            except Exception as e:
                logger.error("Calendar request failed", error=str(e))
                raise CalendarReadError(_UNREACHABLE) from e

        except CalendarReadError:
            raise
        except Exception as e:
            raise CalendarReadError(_UNREACHABLE) from e

    def _parse_calendar_response(self, response_text: str, start_date: datetime, end_date: datetime) -> List[CalendarEvent]:
        """
        Parse the CalDAV response into CalendarEvent objects

        Args:
            response_text: Raw CalDAV response
            start_date: Start date for filtering events
            end_date: End date for filtering events

        Returns:
            List of parsed CalendarEvent objects
        """
        events = []

        try:
            # Each response's calendar-data, whatever namespace prefix and line breaks the
            # server uses (iCloud: one element per line; Radicale: C:, all on one line).
            p = r"(?:[\w-]+:)?"
            for data in re.findall(r"<%scalendar-data\b[^>]*>(.*?)</%scalendar-data>" % (p, p), response_text or "", re.S | re.I):
                data = data.strip()
                if data.startswith("<![CDATA[") and data.endswith("]]>"):
                    data = data[9:-3]
                else:
                    data = html.unescape(data)
                if data.strip():
                    events.extend(self._parse_ical_content(data, start_date, end_date))
            return events

        except Exception as e:
            return []

    def _resolve_collection_url(self) -> Optional[str]:
        """Resolve the full CalDAV collection URL for ``self.calendar_name``.

        iCloud collections are addressed by a per-account host shard and a UUID
        collection id under the discovered calendar-home — NOT by
        ``{base_url}/{username}/calendars/{display_name}`` (that form is rejected
        with 403). PROPFIND the calendar-home (Depth: 1), match the collection
        whose displayname is ``self.calendar_name``, and build an absolute URL
        from its href. Returns a URL ending in '/', or None if unresolved.
        """
        if not self.calendar_home_url:
            return None
        query = (
            '<?xml version="1.0" encoding="utf-8" ?>'
            '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:prop><d:resourcetype/><d:displayname/><c:supported-calendar-component-set/></d:prop></d:propfind>'
        )
        try:
            resp = self.session.request(
                'PROPFIND', self.calendar_home_url, content=query,
                headers={'Content-Type': 'application/xml; charset=utf-8', 'Depth': '1'},
            )
        except Exception as e:
            logger.error("iCloud collection PROPFIND failed", error=str(e))
            return None
        if resp.status_code not in (200, 207):
            logger.warning("iCloud collection PROPFIND non-2xx", status=resp.status_code)
            return None
        name = self.calendar_name
        if not name:
            # No calendar picked: new events go to Home, else the first calendar.
            names = [n for n, _ in self._calendars(resp.text)]
            name = next((n for n in names if n.lower() == "home"), names[0] if names else "")
        href = self._find_calendar_url(resp.text, name) if name else None
        if not href:
            logger.warning("iCloud calendar not found by name", calendar_name=self.calendar_name)
            return None
        if href.startswith('http'):
            full = href
        elif href.startswith('/'):
            parsed = urlparse(self.calendar_home_url)
            full = f"{parsed.scheme}://{parsed.netloc}{href}"
        else:
            full = self.calendar_home_url.rstrip('/') + '/' + href
        return full if full.endswith('/') else full + '/'

    def add_event(self, event_data: Dict[str, Any]) -> bool:
        """Add a new calendar event. Returns True on success, False otherwise.

        Writes to the resolved collection URL (see ``_resolve_collection_url``).
        The previous naive ``{base_url}/{username}/calendars/{name}/`` form was
        rejected by iCloud with 403 (wrong host shard + Apple-ID path + display
        name instead of the collection UUID). Failures are logged rather than
        silently swallowed.
        """
        if not self._authenticated and not self.authenticate():
            logger.warning("add_event: not authenticated")
            return False

        try:
            collection_url = self._resolve_collection_url()
            if not collection_url:
                return False

            # Unique, collision-safe resource id (two events in the same second
            # must not overwrite each other).
            event_id = f"jarvis-{datetime.now().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
            ical_event = self._create_ical_event(event_id, event_data)
            put_url = f"{collection_url}{event_id}.ics"

            response = self.session.put(
                put_url, content=ical_event,
                headers={'Content-Type': 'text/calendar; charset=utf-8'},
            )
            if response.status_code not in (200, 201, 204):
                logger.warning("add_event PUT failed", status=response.status_code)
                return False
            return True

        except Exception as e:
            logger.error("add_event exception", error=str(e))
            return False

    def _create_ical_event(self, event_id: str, event_data: Dict[str, Any]) -> str:
        """
        Create an iCal formatted event string

        Args:
            event_id: Unique identifier for the event
            event_data: Event details

        Returns:
            iCal formatted string
        """
        # Basic iCal format
        ical = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Jarvis//Calendar Service//EN
BEGIN:VEVENT
UID:{event_id}
DTSTAMP:{datetime.now().strftime('%Y%m%dT%H%M%SZ')}
DTSTART:{event_data.get('start_time', datetime.now()).strftime('%Y%m%dT%H%M%S')}
DTEND:{event_data.get('end_time', datetime.now() + timedelta(hours=1)).strftime('%Y%m%dT%H%M%S')}
SUMMARY:{event_data.get('summary', 'New Event')}
"""

        if event_data.get('location'):
            ical += f"LOCATION:{event_data['location']}\n"

        if event_data.get('description'):
            ical += f"DESCRIPTION:{event_data['description']}\n"

        ical += """END:VEVENT
END:VCALENDAR"""

        return ical

    def update_event(self, event_id: str, event_data: Dict[str, Any]) -> bool:
        """
        Update an existing calendar event

        Args:
            event_id: ID of the event to update
            event_data: Updated event details

        Returns:
            bool: True if successful, False otherwise
        """
        if not self._authenticated and not self.authenticate():
            return False

        try:
            # For updates, we typically need to get the current event first
            # then modify and PUT it back
            # This is a simplified implementation

            # Create updated iCal event
            ical_event = self._create_ical_event(event_id, event_data)

            # PUT to update
            calendar_url = f"{self.base_url}/{self.username}/calendars/{self.calendar_name}/{event_id}.ics"

            headers = {
                'Content-Type': 'text/calendar; charset=utf-8'
            }

            response = self.session.put(calendar_url, content=ical_event, headers=headers)

            return response.status_code == 200

        except Exception as e:
            return False

    def delete_event(self, event_id: str) -> bool:
        """
        Delete a calendar event

        Args:
            event_id: ID of the event to delete

        Returns:
            bool: True if successful, False otherwise
        """
        if not self._authenticated and not self.authenticate():
            return False

        try:
            calendar_url = f"{self.base_url}/{self.username}/calendars/{self.calendar_name}/{event_id}.ics"

            response = self.session.delete(calendar_url)

            return response.status_code == 200

        except Exception as e:
            return False

    def get_calendar_list(self) -> List[str]:
        """Names of the account's calendars, as discovery found them ([] if it fails)."""
        if not self._authenticated and not self.authenticate():
            return []
        return self.calendar_names

    @staticmethod
    def _calendar_names(response_text: str) -> List[str]:
        """Display names of the calendar collections in a Depth-1 PROPFIND answer."""
        return [n for n, _ in ICloudCalendarService._calendars(response_text)]

    @staticmethod
    def _calendars(response_text: str) -> List[tuple]:
        """(display name, href) of the calendar collections in a Depth-1 PROPFIND answer (not
        the home itself, nor iCloud's scheduling inbox/outbox)."""
        p = r"(?:[\w-]+:)?"
        found = []
        for block in re.findall(r"<%sresponse\b[^>]*>(.*?)</%sresponse>" % (p, p), response_text or "", re.S | re.I):
            rtype = re.search(r"<%sresourcetype\b[^>]*>(.*?)</%sresourcetype>" % (p, p), block, re.S | re.I)
            name = re.search(r"<%sdisplayname\b[^>]*>([^<]+)</" % p, block, re.I)
            href = re.search(r"<%shref\b[^>]*>([^<]+)</" % p, block, re.I)
            # A collection that says which components it holds and leaves out events (iCloud's
            # Reminders: VTODO only) has no events to read or add to.
            comps = re.search(r"<%ssupported-calendar-component-set\b[^>]*>(.*?)</%ssupported-calendar-component-set>" % (p, p),
                              block, re.S | re.I)
            if comps and re.search(r"<%scomp\b" % p, comps.group(1), re.I) and not re.search(r'name="VEVENT"', comps.group(1), re.I):
                continue
            if rtype and name and href and re.search(r"<%scalendar[\s/>]" % p, rtype.group(1), re.I):
                found.append((html.unescape(name.group(1).strip()), href.group(1).strip()))
        return found

    def _parse_ical_content(self, ical_content: str, start_date: datetime, end_date: datetime) -> List[CalendarEvent]:
        """
        Parse iCal content and filter events by date range

        Args:
            ical_content: Raw iCal content
            start_date: Start date for filtering
            end_date: End date for filtering

        Returns:
            List of CalendarEvent objects
        """
        try:
            # This is a simplified parser - in practice, you'd want to use the 'icalendar' library
            # For now, we'll return a basic structure
            events = []

            # Basic iCal parsing (handle semicolon-separated parameters)
            lines = ical_content.split('\n')
            current_event = {}

            for line in lines:
                line = line.strip()
                if line.startswith('BEGIN:VEVENT'):
                    current_event = {}
                elif line.startswith('END:VEVENT'):
                    if current_event:
                        # Create CalendarEvent object
                        try:
                            # Parse datetime strings to datetime objects with timezone info
                            start_time = self._parse_ical_datetime(
                                current_event.get('dtstart'),
                                current_event.get('dtstart_full')
                            )
                            end_time = self._parse_ical_datetime(
                                current_event.get('dtend'),
                                current_event.get('dtend_full')
                            )

                            # Handle events with missing start time (like notes/reminders)
                            if not start_time and end_time:
                                # If no start time but has end time, use end time as start time
                                # This is common for reminder notes
                                start_time = end_time


                            # Only include events that have both start and end times
                            if start_time and end_time:
                                # Check if event overlaps with requested range
                                # Event starts before end_date AND ends after start_date
                                if start_time < end_date and end_time > start_date:
                                    event = CalendarEvent(
                                        id=current_event.get('uid', f"event_{len(events)}"),
                                        summary=current_event.get('summary', 'No Title'),
                                        start_time=start_time,
                                        end_time=end_time,
                                        location=current_event.get('location'),
                                        description=current_event.get('description'),
                                        is_all_day=current_event.get('dtstart', '').endswith('VALUE=DATE:'),
                                        recurrence=current_event.get('rrule')
                                    )
                                    events.append(event)

                        except Exception as e:
                            continue
                elif ':' in line:
                    # Handle iCal format: KEY;PARAM1=VAL1;PARAM2=VAL2:VALUE
                    parts = line.split(':', 1)
                    if len(parts) == 2:
                        key_part = parts[0]
                        value = parts[1]

                        # Extract the base key (before any semicolons)
                        base_key = key_part.split(';')[0].lower()
                        current_event[base_key] = value

                        # Store the full line for timezone extraction
                        current_event[f"{base_key}_full"] = line



            return events

        except Exception as e:
            return []

    def _parse_ical_datetime(self, datetime_str: str, timezone_info: str = None) -> Optional[datetime]:
        """Use the utility function for parsing iCal datetime strings"""
        return parse_ical_datetime(datetime_str, timezone_info)
