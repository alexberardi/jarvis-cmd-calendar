"""The "today" board tile: a personal list of the viewer's events today, or a notice saying how
to connect a calendar."""

from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

jcs = pytest.importorskip("jarvis_command_sdk")
if not hasattr(jcs, "BoardTile"):
    pytest.skip("SDK before 0.25.0 has no board tiles", allow_module_level=True)

from jarvis_command_sdk import set_current_user_id  # noqa: E402
from jarvis_command_sdk.board_tiles import tile_data_to_dict  # noqa: E402


@dataclass
class _Ev:
    summary: str
    start_time: datetime
    location: str | None = None
    is_all_day: bool = False


VIEWER = SimpleNamespace(user_id=7, voice_command="", conversation_id="tile")


@pytest.fixture
def cmd():
    from commands.get_calendar_events.command import ReadCalendarCommand
    c = ReadCalendarCommand()
    c._storage = MagicMock()
    c._storage.get_secret.return_value = None  # no calendar connected
    return c


@pytest.fixture
def viewer():
    # The node runs a personal tile as the viewer: request_info.user_id and the SDK context.
    set_current_user_id(7)
    yield VIEWER
    set_current_user_id(None)


def _wire(cmd, data):
    return tile_data_to_dict(cmd.get_board_tiles()["today"], data, cmd.command_name, set())


def test_the_declaration_passes_the_sdk_check(cmd):
    tile = cmd.get_board_tiles()["today"]
    assert (tile.shape, tile.scope, tile.refresh_seconds, tile.params) == ("list", "personal", 900, [])
    assert tile.to_dict()["scope"] == "personal"


def test_the_tile_has_a_preview_for_the_store(cmd):
    if not hasattr(cmd, "get_tile_preview"):
        pytest.skip("SDK before 0.26.0")
    rows = cmd.get_tile_preview(cmd.get_board_tiles()["today"])["rows"]
    assert rows[0] == {"title": "9:00 AM · Team standup", "subtitle": "Zoom"}


def test_the_viewers_events_today(cmd, viewer):
    service = MagicMock(_authenticated=True)
    service.read_events.return_value = [
        _Ev("Dentist", datetime(2026, 12, 16, 15, 15), location="Main Street Dental"),
        _Ev("Standup", datetime(2026, 12, 16, 9, 0), location=""),
        _Ev("Mom's birthday", datetime(2026, 12, 16), is_all_day=True),
        _Ev("  ", datetime(2026, 12, 16, 18, 0)),
    ]
    cmd._build_calendar_service = MagicMock(return_value=service)
    d = _wire(cmd, cmd.tile_data("today", {}, viewer))
    assert d["rows"] == [
        {"title": "All day · Mom's birthday"},
        {"title": "9:00 AM · Standup"},
        {"title": "3:15 PM · Dentist", "subtitle": "Main Street Dental"},
        {"title": "6:00 PM · Untitled"},
    ]
    start, days = service.read_events.call_args.args
    assert (start.hour, start.minute, start.date(), days) == (0, 0, datetime.now().date(), 1)


def test_an_empty_day(cmd, viewer):
    service = MagicMock(_authenticated=True)
    service.read_events.return_value = []
    cmd._build_calendar_service = MagicMock(return_value=service)
    assert _wire(cmd, cmd.tile_data("today", {}, viewer))["empty"] == "Nothing on your calendar today"


def test_a_viewer_without_a_calendar_gets_the_connect_notice(cmd, viewer):
    d = _wire(cmd, cmd.tile_data("today", {}, viewer))
    assert d["notice"].startswith("Connect your calendar")
    assert "rows" not in d


def test_a_google_viewer_without_a_token_gets_the_notice(cmd, viewer):
    cmd._storage.get_secret.side_effect = lambda key, **kw: "google" if key == "CALENDAR_TYPE" else None
    assert _wire(cmd, cmd.tile_data("today", {}, viewer))["notice"].startswith("Connect your calendar")


def test_no_viewer_gets_the_notice_not_anyones_calendar(cmd):
    cmd._build_calendar_service = MagicMock()
    tile = cmd.tile_data("today", {}, SimpleNamespace(user_id=None))
    assert _wire(cmd, tile)["notice"].startswith("Connect your calendar")
    cmd._build_calendar_service.assert_not_called()


def test_a_failed_sign_in_is_the_tiles_error(cmd, viewer):
    service = MagicMock(_authenticated=False)
    service.read_events.return_value = []
    cmd._build_calendar_service = MagicMock(return_value=service)
    with pytest.raises(ValueError, match="sign-in failed"):
        cmd.tile_data("today", {}, viewer)


def test_a_provider_error_is_the_tiles_error(cmd, viewer):
    service = MagicMock()
    service.read_events.side_effect = ConnectionError("caldav down")
    cmd._build_calendar_service = MagicMock(return_value=service)
    with pytest.raises(ConnectionError):
        cmd.tile_data("today", {}, viewer)


def test_unknown_tile(cmd, viewer):
    with pytest.raises(ValueError, match="Unknown tile"):
        cmd.tile_data("week", {}, viewer)
