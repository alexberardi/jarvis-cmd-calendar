import time
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta
from typing import Optional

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

logger = JarvisLogger(service="jarvis-node")


# ---------------------------------------------------------------------------
# Timezone utilities (inlined from utils/timezone_util.py)
# ---------------------------------------------------------------------------

def get_user_timezone() -> str:
    """
    Detect the user's timezone using system timezone information

    Returns:
        str: Timezone identifier (e.g., 'America/New_York', 'Europe/London')
    """
    try:
        # Get the local timezone offset
        # Note: time.timezone is negative for timezones ahead of UTC, positive for behind UTC
        local_offset = time.timezone if not time.daylight else time.altzone

        # Convert offset to hours
        offset_hours = abs(local_offset) // 3600
        offset_minutes = (abs(local_offset) % 3600) // 60

        # Determine if it's ahead or behind UTC
        # Negative offset means ahead of UTC, positive means behind UTC
        if local_offset < 0:  # Ahead of UTC
            if offset_hours == 0:
                result = "Europe/London"
            elif offset_hours == 1:
                result = "Europe/Paris"
            elif offset_hours == 2:
                result = "Europe/Kiev"
            elif offset_hours == 3:
                result = "Europe/Moscow"
            elif offset_hours == 5:
                result = "Asia/Kolkata"
            elif offset_hours == 8:
                result = "Asia/Shanghai"
            elif offset_hours == 9:
                result = "Asia/Tokyo"
            elif offset_hours == 10:
                result = "Australia/Sydney"
            elif offset_hours == 12:
                result = "Pacific/Auckland"
            else:
                sign = "+"
                result = f"UTC{sign}{offset_hours:02d}:{offset_minutes:02d}"
        else:  # Behind UTC
            if offset_hours == 4:
                result = "America/New_York"  # EDT
            elif offset_hours == 5:
                result = "America/New_York"  # EST
            elif offset_hours == 6:
                result = "America/Chicago"
            elif offset_hours == 7:
                result = "America/Denver"
            elif offset_hours == 8:
                result = "America/Los_Angeles"
            else:
                sign = "-"
                result = f"UTC{sign}{offset_hours:02d}:{offset_minutes:02d}"

        return result

    except Exception as e:
        logger.warning("Timezone detection failed, falling back to UTC", error=str(e))
        return "UTC"


def get_timezone_offset(timezone_name: str) -> int:
    """
    Get the UTC offset in hours for a given timezone name

    Args:
        timezone_name: IANA timezone name (e.g., 'America/New_York')

    Returns:
        int: UTC offset in hours (negative for behind UTC, positive for ahead)
    """
    timezone_offsets = {
        "America/New_York": -5,
        "America/Chicago": -6,
        "America/Denver": -7,
        "America/Los_Angeles": -8,
        "Europe/London": 0,
        "Europe/Paris": 1,
        "Europe/Kiev": 2,
        "Europe/Moscow": 3,
        "Asia/Kolkata": 5,
        "Asia/Shanghai": 8,
        "Asia/Tokyo": 9,
        "Australia/Sydney": 10,
        "Pacific/Auckland": 12,
    }
    return timezone_offsets.get(timezone_name, 0)


# ---------------------------------------------------------------------------
# Date utilities (from utils/date_util.py)
# ---------------------------------------------------------------------------

def get_example_date_with_offset(offset: Optional[int] = 0, user_timezone: str = None) -> str:
    """
    Get an example date string in ISO format with optional offset from current date.
    Returns the UTC representation of the start of day in the user's timezone.

    Args:
        offset: Days offset from current date. Positive adds days, negative subtracts.
               Default is 0 (today).
        user_timezone: The user's timezone (if None, will auto-detect)

    Returns:
        ISO datetime string in UTC format (YYYY-MM-DDTHH:MM:SSZ)

    Examples:
        get_example_date_with_offset()     -> "2025-01-20T05:00:00Z" (today, EST = 5 AM UTC)
        get_example_date_with_offset(0)    -> "2025-01-20T05:00:00Z" (today, EST = 5 AM UTC)
        get_example_date_with_offset(1)    -> "2025-01-21T05:00:00Z" (tomorrow, EST = 5 AM UTC)
        get_example_date_with_offset(-1)   -> "2025-01-19T05:00:00Z" (yesterday, EST = 5 AM UTC)
        get_example_date_with_offset(7)    -> "2025-01-27T05:00:00Z" (next week, EST = 5 AM UTC)
    """
    # Auto-detect user timezone if not provided
    if user_timezone is None:
        user_timezone = get_user_timezone()

    try:
        import pytz

        # Get current time in user's timezone
        user_tz = pytz.timezone(user_timezone)
        now_in_user_tz = datetime.now(user_tz)

        # Calculate target date in user's timezone
        target_date_in_user_tz = now_in_user_tz + timedelta(days=offset)

        # Set to start of day (midnight) in user's timezone
        start_of_day = target_date_in_user_tz.replace(hour=0, minute=0, second=0, microsecond=0)

        # Convert to UTC
        utc_tz = pytz.UTC
        start_of_day_utc = start_of_day.astimezone(utc_tz)

        return start_of_day_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    except ImportError:
        # Fallback if pytz is not available
        logger.warning("pytz not available, using fallback timezone calculation", timezone=user_timezone)

        # Simple offset-based calculation (less accurate but functional)
        offset_hours = get_timezone_offset(user_timezone)

        # Get UTC time and adjust for timezone
        utc_now = datetime.utcnow()
        target_date_utc = utc_now + timedelta(days=offset)

        # Adjust for timezone offset (start of day in user's timezone)
        start_of_day_utc = target_date_utc.replace(hour=abs(offset_hours), minute=0, second=0, microsecond=0)

        return start_of_day_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ical_datetime(datetime_str: str, timezone_info: str = None, target_timezone: str = "America/New_York") -> Optional[datetime]:
    """
    Parse iCal datetime string to Python datetime object with timezone conversion

    Args:
        datetime_str: iCal datetime string (e.g., "20250817T070000")
        timezone_info: Timezone information (e.g., "TZID=America/New_York")
        target_timezone: Target timezone for conversion (default: America/New_York)

    Returns:
        datetime object or None if parsing fails
    """
    if not datetime_str:
        return None

    try:
        s = datetime_str.strip()
        if s.endswith('Z') and len(s) == 16:  # UTC: 20250817T110000Z, shown in target_timezone
            dt = datetime.strptime(s[:-1], '%Y%m%dT%H%M%S').replace(tzinfo=ZoneInfo('UTC'))
            return dt.astimezone(ZoneInfo(target_timezone)).replace(tzinfo=None)
        if len(s) == 15 and 'T' in s:  # YYYYMMDDTHHMMSS, floating or TZID local time, as given
            return datetime.strptime(s, '%Y%m%dT%H%M%S')
        if len(s) == 8:  # YYYYMMDD (all-day event)
            return datetime.strptime(s, '%Y%m%d')
        return None

    except Exception as e:
        return None


def _household_tz():
    """The node's time zone (same lookup as the command's _node_local_tz); UTC off a node."""
    try:
        from utils.timezone_util import get_user_timezone as node_tz
        return ZoneInfo(node_tz())
    except Exception:  # noqa: BLE001 — not on a node / tz lookup failed
        return ZoneInfo("UTC")


_DATE_WORDS = {"yesterday": -1, "today": 0, "tomorrow": 1}


def parse_date_array(date_array: list, tz=None, now: Optional[datetime] = None) -> list:
    """
    Parse date keys into the local days they fall on (naive midnights).

    Accepts YYYY-MM-DD, ISO datetimes (Z, +/-HH:MM offsets, fractional seconds)
    and the words today/tomorrow/yesterday. A zoned time is converted to the
    household's time zone (``tz``, default the node's) before taking the date,
    so 2026-12-29T03:00:00Z is Dec 28 in New York. A time without a zone is
    taken as local.

    Returns:
        Sorted, de-duplicated list of naive datetimes at midnight
    """
    if not (date_array and isinstance(date_array, list)):
        # Default to next 60 days for more useful calendar queries
        today = datetime.now()
        return [today + timedelta(days=i) for i in range(60)]

    tz = tz or _household_tz()
    days = set()
    for date_str in date_array:
        try:
            word = date_str.strip().lower()
            if word in _DATE_WORDS:
                local = (now or datetime.now(tz)).astimezone(tz) + timedelta(days=_DATE_WORDS[word])
            else:
                # replace("Z") keeps Python < 3.11 happy; 3.11 accepts Z itself
                local = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                if local.tzinfo is not None:
                    local = local.astimezone(tz)
            days.add(datetime(local.year, local.month, local.day))
        except (ValueError, TypeError, AttributeError):
            raise ValueError(
                f"Invalid date format: {date_str}. Please use YYYY-MM-DD, an ISO datetime "
                f"(e.g. 2026-12-28T22:00:00-05:00 or 2026-12-29T03:00:00Z), today, tomorrow or yesterday."
            )
    return sorted(days)


def format_date_display(target_dates: list) -> str:
    """
    Format a list of dates for display

    Args:
        target_dates: List of datetime objects

    Returns:
        Formatted date string (e.g., "Sunday, August 17" or "August 17 to August 18")
    """
    # Calendar date display is day-level. The resolved "today"/"tomorrow"
    # carries a UTC-midnight time (e.g. 04:00Z = midnight EDT) that is NOT a
    # real event time, so rendering "...at 04:00 AM" is a confusing artifact.
    # Always show the date only — actual times come from the events themselves.
    if len(target_dates) == 1:
        return target_dates[0].strftime("%A, %B %d")
    start_dt = target_dates[0]
    end_dt = target_dates[-1]
    return f"{start_dt.strftime('%B %d')} to {end_dt.strftime('%B %d')}"


def dates_to_strings(target_dates: list) -> list:
    """
    Convert datetime objects to string format for API responses

    Args:
        target_dates: List of datetime objects

    Returns:
        List of date strings in ISO format (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS)
    """
    result = []
    for d in target_dates:
        # If it's a specific time (not midnight), include the time
        if d.hour != 0 or d.minute != 0:
            result.append(d.strftime("%Y-%m-%dT%H:%M:%S"))
        else:
            result.append(d.strftime("%Y-%m-%d"))
    return result


def extract_date_from_datetime(datetime_value: str) -> str:
    """
    Extract just the date portion from a datetime string

    Args:
        datetime_value: Datetime string in YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS format

    Returns:
        str: Date string in YYYY-MM-DD format
    """
    if not datetime_value:
        return None

    try:
        # If it's already just a date (YYYY-MM-DD), return as is
        if len(datetime_value) == 10 and datetime_value.count('-') == 2:
            return datetime_value

        # If it's a timestamp (YYYY-MM-DDTHH:MM:SS), extract just the date part
        if 'T' in datetime_value:
            return datetime_value.split('T')[0]

        # Try to parse and extract date
        if len(datetime_value) >= 10:
            return datetime_value[:10]

        return None

    except (ValueError, TypeError, IndexError):
        return None


def extract_dates_from_datetimes(datetime_array: list) -> list:
    """
    Extract date portions from an array of datetime strings

    Args:
        datetime_array: List of datetime strings

    Returns:
        List: Date strings in YYYY-MM-DD format
    """
    if not datetime_array:
        return []

    dates = []
    for dt in datetime_array:
        date = extract_date_from_datetime(dt)
        if date:
            dates.append(date)

    return dates
