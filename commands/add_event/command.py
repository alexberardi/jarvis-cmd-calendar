"""add_event — a calendar WRITE command exposed as a proposable action.

Unlike `get_calendar_events` (read-only), this command creates an event. Its
``create_event`` ``@callback`` is declared in :meth:`proposable_actions` so an
agent — e.g. the email agent that spots "let's meet Tuesday at 3" — can surface
an "Add to your calendar?" confirm card. On tap, command-center's generic
dispatcher validates the proposed data against the declaration and runs this
callback on the node.

Backend selection, user scoping, and secret keys mirror ReadCalendarCommand:
credentials are user-scoped, so the speaker must be resolvable (request_info or
the SDK ContextVar) or we refuse rather than write to the wrong calendar. No new
secrets are introduced — the existing CALENDAR_* / GOOGLE_* creds are reused.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any, List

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

from jarvis_command_sdk import (
    BlastTier,
    CommandExample,
    CommandResponse,
    IJarvisCommand,
    IJarvisParameter,
    IJarvisSecret,
    JarvisParameter,
    JarvisSecret,
    JarvisStorage,
    ProposableAction,
    RequestInformation,
    callback,
    get_current_user_id,
)

from get_calendar_events_shared.icloud_calendar_service import CalendarReadError, ICloudCalendarService
from get_calendar_events_shared.google_calendar_service import GoogleCalendarService

logger = JarvisLogger(service="jarvis-node")

_CALENDAR_TYPES = ["icloud", "google", "microsoft", "caldav"]  # iCloud, Google, Outlook / Microsoft 365, other CalDAV server

# How long an idempotency record is retained. Long enough to absorb any
# dispatch retry / timeout-after-success window; well short of forever so the
# command-data table doesn't grow unbounded.
_IDEMPOTENCY_TTL = timedelta(days=30)


def _parse_dt(value: Any) -> datetime | None:
    """Accept an ISO-8601 string or a datetime; return a datetime or None.

    The card/agent sends ISO strings; a direct voice/tool call may already pass
    a datetime. The iCloud/Google services need real datetime objects (they call
    ``.strftime`` / ``.isoformat``), so normalise here.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        logger.warning("add_event could not parse datetime", value=text)
        return None


# When the post-call model may offer "Add to Calendar": something the person will attend, not a
# pickup or an order (the reminder covers those).
OFFER_AFTER_CALLS = (
    "the call booked an appointment, reservation or visit that the person will attend at a "
    "specific date and time (not an order or a pickup)"
)


# Apple ID fields wait until iCloud is picked: a member on a Google or Microsoft sign-in never sees them.
_ICLOUD_ONLY = {"CALENDAR_TYPE": ["icloud"]}

class AddEventCommand(IJarvisCommand):

    def __init__(self) -> None:
        super().__init__()
        # Own data namespace for idempotency records. Secrets are keyed globally
        # by (key, scope, user_id), so reusing the calendar creds works despite
        # the distinct command_name.
        self._storage = JarvisStorage("add_event")

    @property
    def command_name(self) -> str:
        return "add_event"

    @property
    def description(self) -> str:
        return (
            "Add or create a new event on the user's calendar. Use when the user "
            "wants to schedule, book, or put something on their calendar."
        )

    @property
    def keywords(self) -> List[str]:
        return [
            "add event", "create event", "schedule", "book", "new appointment",
            "put on my calendar", "add to calendar", "make an appointment",
        ]

    @property
    def parameters(self) -> List[IJarvisParameter]:
        return [
            JarvisParameter("title", "string", required=True, description="Title/summary of the event, e.g. 'Dentist appointment'."),
            JarvisParameter("start", "datetime", required=True, description="Event start date and time (ISO-8601)."),
            JarvisParameter("end", "datetime", required=False, description="Event end date and time (ISO-8601). Defaults to one hour after start."),
            JarvisParameter("location", "string", required=False, description="Optional event location."),
            JarvisParameter("idempotency_key", "string", required=True, description="Stable de-dup key so a retried confirmation does not create a duplicate event."),
        ]

    @property
    def proposable_actions(self) -> List[ProposableAction]:
        # Opt create_event in to being surfaced by ANY agent as a confirm card.
        # This declaration IS the capability grant — command-center refuses to
        # dispatch a callback that isn't listed here.
        # Offered on a phone call's Call finished card too (jarvis-server
        # docs/cc/phone-followups.md), when the node's SDK knows the field: an older
        # SDK would reject the keyword and the command would not load at all.
        after_calls = {}
        if "offer_after_calls" in getattr(ProposableAction, "__dataclass_fields__", {}):
            after_calls["offer_after_calls"] = OFFER_AFTER_CALLS
        return [
            ProposableAction(
                callback="create_event",
                params=self.parameters,
                card_title="Add to your calendar?",
                confirm_label="Add to Calendar",
                editable=["title", "start", "end", "location"],
                blast_tier=BlastTier.reversible,
                idempotency_param="idempotency_key",
                **after_calls,
            )
        ]

    @property
    def listening_signal_types(self) -> List[str]:
        # This command is purpose-built to react to detected-appointment Signals:
        # command-center's situation matcher highlights add_event when an
        # "appt.detected" Signal is present (a precision hint, not a gate).
        return ["appt.detected"]

    def generate_prompt_examples(self) -> List[CommandExample]:
        return [
            CommandExample(
                voice_command="Add a dentist appointment tomorrow at 3pm",
                expected_parameters={"title": "Dentist appointment", "start": "2026-08-09T15:00:00"},
                is_primary=True,
            ),
            CommandExample(
                voice_command="Put team standup on my calendar Monday at 9am",
                expected_parameters={"title": "Team standup", "start": "2026-08-11T09:00:00"},
            ),
            CommandExample(
                voice_command="Schedule lunch with Sam Friday from noon to 1pm at The Diner",
                expected_parameters={
                    "title": "Lunch with Sam",
                    "start": "2026-08-15T12:00:00",
                    "end": "2026-08-15T13:00:00",
                    "location": "The Diner",
                },
            ),
        ]

    def generate_adapter_examples(self) -> List[CommandExample]:
        examples = [
            ("Add a dentist appointment tomorrow at 3pm", {"title": "Dentist appointment", "start": "2026-08-09T15:00:00"}, True),
            ("Create a meeting called Budget Review on Thursday at 10am", {"title": "Budget Review", "start": "2026-08-14T10:00:00"}, False),
            ("Book a haircut Saturday at 2pm", {"title": "Haircut", "start": "2026-08-16T14:00:00"}, False),
            ("Put team standup on my calendar Monday at 9am", {"title": "Team standup", "start": "2026-08-11T09:00:00"}, False),
            ("Schedule a call with mom tonight at 8pm", {"title": "Call with mom", "start": "2026-08-08T20:00:00"}, False),
            ("Add lunch with Sam Friday from noon to 1pm at The Diner", {"title": "Lunch with Sam", "start": "2026-08-15T12:00:00", "end": "2026-08-15T13:00:00", "location": "The Diner"}, False),
            ("Make an appointment for the doctor next Tuesday at 11:30am", {"title": "Doctor", "start": "2026-08-12T11:30:00"}, False),
        ]
        return [
            CommandExample(voice_command=voice, expected_parameters=params, is_primary=primary)
            for voice, params, primary in examples
        ]

    @property
    def associated_service(self) -> str:
        return "Calendar"

    @property
    def required_secrets(self) -> List[IJarvisSecret]:
        # Reuse the read command's calendar credentials — no new secrets.
        cal_type = self._get_calendar_type()
        secrets: list[IJarvisSecret] = [
            JarvisSecret("CALENDAR_TYPE", "Calendar service: icloud, google, microsoft (Outlook / Microsoft 365) or caldav (another CalDAV server)", "user", "string", required=False, is_sensitive=False, friendly_name="Calendar Type", enum_values=_CALENDAR_TYPES),
            JarvisSecret("CALENDAR_DEFAULT_NAME", "Calendar new events go into, as named in your calendar app. Leave empty for your main calendar.", "user", "string", required=False, is_sensitive=False, friendly_name="Calendar for new events"),
        ]
        if cal_type in ("google", "microsoft"):
            pass  # the shared Google / Microsoft sign-in, no secrets of its own
        elif cal_type == "caldav":
            secrets.extend([
                JarvisSecret("CALENDAR_URL", "CalDAV server URL", "user", "string", is_sensitive=False, friendly_name="Server URL"),
                JarvisSecret("CALENDAR_USERNAME", "Username on the CalDAV server", "user", "string", is_sensitive=False, friendly_name="Username"),
                JarvisSecret("CALENDAR_PASSWORD", "Password on the CalDAV server", "user", "string", friendly_name="Password"),
            ])
        else:
            secrets.extend([
                JarvisSecret("CALENDAR_USERNAME", "Your Apple ID email", "user", "string", is_sensitive=False, friendly_name="Apple ID", show_when=_ICLOUD_ONLY),
                JarvisSecret("CALENDAR_PASSWORD", "App-specific password from appleid.apple.com (xxxx-xxxx-xxxx-xxxx)", "user", "string", friendly_name="Password", show_when=_ICLOUD_ONLY),
            ])
        return secrets

    # ------------------------------------------------------------------
    # Config helpers (mirror ReadCalendarCommand)
    # ------------------------------------------------------------------

    def _get_calendar_type(self) -> str:
        try:
            value = self._storage.get_secret("CALENDAR_TYPE", scope="user")
            if value:
                return value.lower()
            from get_calendar_events_shared.microsoft_calendar_service import default_calendar_type
            return default_calendar_type()
        except Exception:
            return "icloud"


    def _resolve_speaker(self, request_info) -> int | None:
        """User scoping — request_info wins, then the SDK ContextVar."""
        if hasattr(request_info, "user_id"):
            speaker_user_id = request_info.user_id
        elif isinstance(request_info, dict):
            speaker_user_id = request_info.get("user_id")
        else:
            speaker_user_id = None
        if speaker_user_id is None:
            speaker_user_id = get_current_user_id()
        return speaker_user_id

    # ------------------------------------------------------------------
    # Write path
    # ------------------------------------------------------------------

    @callback("create_event")
    def create_event(self, data: dict, request_info) -> CommandResponse:
        """Create a calendar event from a confirmed proposable-action card.

        Signature: ``create_event(self, data: dict, request_info) -> CommandResponse``.

        event_data mapping (LLM/card params → iCloud/Google service keys):
            title           → summary
            start (ISO/dt)  → start_time (datetime)
            end (ISO/dt)    → end_time  (datetime; defaults to start + 1h)
            location        → location (omitted when absent)

        IDEMPOTENCY CONTRACT: command-center de-dupes *dispatch* on
        ``idempotency_key`` (see ProposableAction.idempotency_param), but a
        confirm that succeeds on the calendar yet times out on the way back can
        be retried. This no-op guard — checking for an existing record under the
        key BEFORE writing and recording one AFTER a successful write — is the
        only thing that prevents that timeout-after-success from double-booking.
        """
        speaker_user_id = self._resolve_speaker(request_info)
        if speaker_user_id is None:
            message = (
                "I'm not sure whose calendar to add this to — I couldn't tell "
                "who's asking. Try training your voice in the app."
            )
            logger.warning("add_event refused: no speaker_user_id")
            return CommandResponse.error_response(
                error_details="Unknown speaker — cannot resolve a personal calendar.",
                context_data={"error": "unknown_speaker", "added": False, "message": message},
            )

        data = data or {}
        title = data.get("title")
        start = _parse_dt(data.get("start"))
        if not title or start is None:
            return CommandResponse.error_response(
                error_details="add_event requires a title and a valid start datetime.",
                context_data={"error": "invalid_params", "added": False, "message": "I need an event title and a start time to add it."},
            )

        end = _parse_dt(data.get("end"))
        if end is None or end <= start:
            # No end — or a zero/negative-length one (the extractor sometimes
            # echoes start as end) — defaults to a 1-hour event, matching typical
            # calendar behaviour.
            end = start + timedelta(hours=1)
        location = data.get("location")
        idempotency_key = data.get("idempotency_key")

        # Idempotency guard (see contract above): if we've already written this
        # key, do NOT write again — just report success.
        if idempotency_key:
            existing = self._storage.get(idempotency_key)
            if existing is not None:
                logger.info("add_event idempotent no-op", idempotency_key=idempotency_key)
                return CommandResponse.final_response(
                    context_data={"added": True, "idempotent": True, "message": "That's already on your calendar.", "final_reply": True}
                )

        # Map to the service-layer event_data keys.
        event_data: dict[str, Any] = {"summary": title, "start_time": start, "end_time": end}
        if location:
            event_data["location"] = location

        ok, error_message = self._write_event(event_data)
        if not ok:
            return CommandResponse.error_response(
                error_details=error_message or "Failed to add the calendar event.",
                context_data={"added": False, "message": error_message or "I couldn't add that to your calendar."},
            )

        # Record the idempotency key AFTER a confirmed write (JSON-serialisable).
        if idempotency_key:
            self._storage.save(
                idempotency_key,
                {
                    "summary": title,
                    "start_time": start.isoformat(),
                    "end_time": end.isoformat(),
                    "location": location,
                    "user_id": speaker_user_id,
                    "created_at": datetime.now().isoformat(),
                },
                expires_at=datetime.now() + _IDEMPOTENCY_TTL,
            )

        return CommandResponse.final_response(
            context_data={"added": True, "message": "Added to your calendar.", "final_reply": True}
        )

    def _write_event(self, event_data: dict) -> tuple[bool, str | None]:
        """Pick the configured backend and write. Returns (ok, error_message)."""
        calendar_type = self._get_calendar_type()
        default_calendar = self._storage.get_secret("CALENDAR_DEFAULT_NAME", scope="user")

        if calendar_type == "google":
            from get_calendar_events_shared.google_calendar_service import (
                GOOGLE_NOT_CONNECTED,
                resolve_google_token,
            )
            token = resolve_google_token(self._storage)
            if not token:
                return False, GOOGLE_NOT_CONNECTED + "."
            service = GoogleCalendarService(
                access_token=token, refresh_token="", client_id="", calendar_id=default_calendar or "primary",
            )
            try:
                return bool(service.create_event(event_data)), None
            except CalendarReadError as e:  # the calendar name didn't resolve
                return False, str(e)

        if calendar_type == "microsoft":
            from get_calendar_events_shared.microsoft_calendar_service import (
                MicrosoftCalendarService,
                microsoft_access_token,
            )
            token = microsoft_access_token()
            if not token:
                return False, "Microsoft isn't connected yet: sign in to Microsoft under Accounts in the Jarvis app."
            return bool(MicrosoftCalendarService(token).create_event(event_data)), None

        if calendar_type in ("icloud", "caldav"):
            username = self._storage.get_secret("CALENDAR_USERNAME", scope="user")
            password = self._storage.get_secret("CALENDAR_PASSWORD", scope="user")
            if not all([username, password]):
                return False, "Calendar isn't set up yet. Sign in to Google or Microsoft in Jarvis, or open the Calendar add-on, pick iCloud and enter your Apple ID."
            server_url = self._storage.get_secret("CALENDAR_URL", scope="user") or ""
            if calendar_type == "caldav" and not server_url:
                return False, "Your CalDAV server URL isn't set up yet."
            service = ICloudCalendarService(username, password, default_calendar or "", server_url)
            return bool(service.add_event(event_data)), None

        return False, f"Unsupported calendar type: {calendar_type}"

    def _derive_idempotency_key(self, title: Any, start: Any) -> str:
        """Deterministic fallback key for the voice/tool path.

        The proposable-action card always carries a stable idempotency_key; a
        direct voice call rarely does, so derive one from the event identity to
        keep repeated phrasings within the TTL window from double-writing.
        """
        raw = f"{title}|{start}"
        return "voice_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def run(self, request_info, **kwargs) -> CommandResponse:
        """Voice/tool entry point — delegate to the same write path as the card.

        Directory inference registers this command as an LLM tool, so a user can
        say "add a dentist appointment tomorrow at 3pm" directly. We funnel it
        through create_event so there is one write + idempotency code path.
        """
        idempotency_key = kwargs.get("idempotency_key") or self._derive_idempotency_key(
            kwargs.get("title"), kwargs.get("start")
        )
        data = {
            "title": kwargs.get("title"),
            "start": kwargs.get("start"),
            "end": kwargs.get("end"),
            "location": kwargs.get("location"),
            "idempotency_key": idempotency_key,
        }
        return self.create_event(data, request_info)
