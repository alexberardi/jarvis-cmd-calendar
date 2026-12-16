"""CALENDAR_URL: any CalDAV server, not only iCloud. The XML helpers read both iCloud's
d:/c:-prefixed, line-per-element answers and Radicale's C:-prefixed, one-line answers."""

from datetime import datetime

from get_calendar_events_shared.icloud_calendar_service import ICloudCalendarService

ICLOUD_PRINCIPAL = """<?xml version="1.0" encoding="UTF-8"?>
<multistatus xmlns="DAV:">
<response>
<href>/</href>
<propstat>
<prop>
<current-user-principal><href>/123456/principal/</href></current-user-principal>
</prop>
</propstat>
</response>
</multistatus>"""

ICLOUD_HOME = """<?xml version="1.0" encoding="UTF-8"?>
<multistatus xmlns="DAV:">
<response>
<href>/123456/principal/</href>
<propstat><prop>
<calendar-home-set xmlns="urn:ietf:params:xml:ns:caldav"><href xmlns="DAV:">https://p42-caldav.icloud.com:443/123456/calendars/</href></calendar-home-set>
</prop></propstat>
</response>
</multistatus>"""

ICLOUD_LIST = """<?xml version="1.0" encoding="UTF-8"?>
<multistatus xmlns="DAV:">
<response>
<href>/123456/calendars/inbox/</href>
<propstat><prop><displayname xmlns="DAV:">Inbox</displayname></prop></propstat>
</response>
<response>
<href>/123456/calendars/ABC-UUID/</href>
<propstat><prop><displayname xmlns="DAV:">Home</displayname></prop></propstat>
</response>
</multistatus>"""

RADICALE_PRINCIPAL = ("<?xml version='1.0' encoding='utf-8'?>\n<multistatus xmlns=\"DAV:\"><response><href>/</href><propstat><prop>"
                      "<current-user-principal><href>/demo/</href></current-user-principal></prop>"
                      "<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>")
RADICALE_HOME = ("<?xml version='1.0' encoding='utf-8'?>\n<multistatus xmlns=\"DAV:\" xmlns:C=\"urn:ietf:params:xml:ns:caldav\">"
                 "<response><href>/demo/</href><propstat><prop><C:calendar-home-set><href>/demo/</href></C:calendar-home-set>"
                 "</prop></propstat></response></multistatus>")
RADICALE_LIST = ("<?xml version='1.0' encoding='utf-8'?>\n<multistatus xmlns=\"DAV:\" xmlns:C=\"urn:ietf:params:xml:ns:caldav\">"
                 "<response><href>/demo/</href><propstat><prop><displayname /></prop></propstat></response>"
                 "<response><href>/demo/home/</href><propstat><prop><displayname>Home</displayname></prop></propstat></response>"
                 "</multistatus>")

ICAL = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:x1\r\nDTSTART:20261216T190000\r\n"
        "DTEND:20261216T200000\r\nSUMMARY:Dentist &amp; cleaning\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
RADICALE_REPORT = ("<?xml version='1.0' encoding='utf-8'?>\n<multistatus xmlns=\"DAV:\" xmlns:C=\"urn:ietf:params:xml:ns:caldav\">"
                   "<response><href>/demo/home/x1.ics</href><propstat><prop><getetag>\"e\"</getetag>"
                   "<C:calendar-data>" + ICAL + "</C:calendar-data></prop></propstat></response></multistatus>")
ICLOUD_REPORT = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<multistatus xmlns=\"DAV:\">\n<response>\n"
                 "<href>/123456/calendars/ABC-UUID/x1.ics</href>\n<propstat>\n<prop>\n"
                 "<calendar-data xmlns=\"urn:ietf:params:xml:ns:caldav\"><![CDATA[" + ICAL.replace("&amp;", "&")
                 + "]]></calendar-data>\n</prop>\n</propstat>\n</response>\n</multistatus>")


def svc(url=""):
    return ICloudCalendarService("u", "p", "Home", url)


def test_server_url_replaces_the_icloud_endpoints():
    assert svc().base_urls[0] == "https://caldav.icloud.com"
    assert svc("http://radicale.local:5232/").base_urls == ["http://radicale.local:5232"]


def test_icloud_answers_still_parse():
    s = svc()
    assert s._extract_principal_url(ICLOUD_PRINCIPAL) == "/123456/principal/"
    assert s._extract_calendar_home_url(ICLOUD_HOME) == "https://p42-caldav.icloud.com:443/123456/calendars/"
    assert s._find_calendar_url(ICLOUD_LIST, "home") == "/123456/calendars/ABC-UUID/"


def test_radicale_answers_parse():
    s = svc("http://127.0.0.1:5232")
    assert s._extract_principal_url(RADICALE_PRINCIPAL) == "/demo/"
    assert s._extract_calendar_home_url(RADICALE_HOME) == "/demo/"
    assert s._find_calendar_url(RADICALE_LIST, "Home") == "/demo/home/"
    assert s._find_calendar_url(RADICALE_LIST, "Work") is None


def test_events_parse_from_both_servers():
    day = datetime(2026, 12, 16)
    for report in (RADICALE_REPORT, ICLOUD_REPORT):
        events = svc()._parse_calendar_response(report, day, datetime(2026, 12, 18))
        assert [e.summary for e in events] == ["Dentist & cleaning"], report[:80]


def test_ical_dates_utc_local_and_all_day():
    from get_calendar_events_shared.date_util import parse_ical_datetime
    # UTC times (common from other calendar apps) show in local time; they were dropped before.
    assert parse_ical_datetime("20261217T061500Z") == datetime(2026, 12, 17, 1, 15)
    assert parse_ical_datetime("20261217T061500") == datetime(2026, 12, 17, 6, 15)
    assert parse_ical_datetime("20261217") == datetime(2026, 12, 17)
    assert parse_ical_datetime("soon") is None
