"""checkin_items: today's and tomorrow's events for Jarvis's check-in."""

from dataclasses import dataclass
from datetime import datetime
from unittest.mock import MagicMock

import pytest

jcs = pytest.importorskip("jarvis_command_sdk")
if not hasattr(jcs, "CHECKIN_ITEMS"):
    pytest.skip("SDK before 0.24.0 has no checkin_items", allow_module_level=True)

from jarvis_command_sdk import set_current_user_id  # noqa: E402


@dataclass
class _Ev:
    id: str
    summary: str
    start_time: datetime
    location: str | None = None
    is_all_day: bool = False


@pytest.fixture
def cmd():
    from commands.get_calendar_events.command import ReadCalendarCommand
    return ReadCalendarCommand()


@pytest.fixture
def member():
    set_current_user_id(7)
    yield
    set_current_user_id(None)


def test_declares_checkin_items(cmd):
    assert [op.name for op in cmd.context_operations] == ["availability", "checkin_items"]


def test_answers_with_todays_and_tomorrows_events(cmd, member):
    service = MagicMock()
    service.read_events.return_value = [
        _Ev("e1", "Dentist", datetime(2026, 12, 12, 15, 0), location="Main St"),
        _Ev("e1", "Dentist", datetime(2026, 12, 13, 15, 0)),  # a recurring event's next occurrence
        _Ev("", "No id", datetime(2026, 12, 12, 9, 0)),
    ]
    cmd._build_calendar_service = MagicMock(return_value=service)
    res = cmd.execute_context_operation("checkin_items", {}).to_dict()
    assert res["ok"] is True
    items = res["data"]["items"]
    assert [i["id"] for i in items] == ["e1@2026-12-12T15:00:00", "e1@2026-12-13T15:00:00"]
    assert items[0] == {"id": "e1@2026-12-12T15:00:00", "kind": "event", "title": "Dentist", "sender": "",
                        "snippet": "Main St", "when": "2026-12-12T15:00:00", "link": ""}
    start, days = service.read_events.call_args.args
    assert (start.hour, start.minute, days) == (0, 0, 2)


def test_no_member_no_calendar(cmd):
    res = cmd.execute_context_operation("checkin_items", {}).to_dict()
    assert res["ok"] is False and "unknown speaker" in res["error"]
