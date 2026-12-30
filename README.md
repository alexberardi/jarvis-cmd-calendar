# jarvis-cmd-calendar

Calendar integration for [Jarvis](https://github.com/alexberardi/jarvis-node-setup). Supports iCloud, any CalDAV server, Google Calendar and Outlook / Microsoft 365.

## Install

```bash
python scripts/command_store.py install --url https://github.com/alexberardi/jarvis-cmd-calendar
```

## Voice Commands

- "What's on my calendar today?"
- "Show me my schedule for tomorrow"
- "What appointments do I have this weekend?"
- "Do I have any meetings?"
- "What's on my calendar the day after tomorrow?"

## Components

| Component | Type | Description |
|-----------|------|-------------|
| get_calendar_events | command | Read calendar events for any date range |
| calendar_alerts | agent | Alerts for upcoming events (15min and 60min windows) |

## Providers

| Provider | Auth | Setup |
|----------|------|-------|
| iCloud | App-specific password | Set CALENDAR_USERNAME + CALENDAR_PASSWORD |
| Other CalDAV (Nextcloud, Radicale, Fastmail…) | Username + password | Also set CALENDAR_URL to the server |
| Google | Shared Google sign-in | Set CALENDAR_TYPE to `google` and sign in to Google under Accounts in the app (reads every calendar shown in Google Calendar; adds events to the calendar for new events, or the main one) |
| Outlook / Microsoft 365 | Shared Microsoft sign-in | Set CALENDAR_TYPE to `microsoft` and sign in to Microsoft under Accounts in the app (Jarvis desktop agent or jarvisd; reads every calendar; adds events to the default calendar) |

With CALENDAR_TYPE unset, a member signed in to exactly one of Google or Microsoft uses that calendar; with neither or both it stays iCloud.

## Structure

```
commands/get_calendar_events/command.py   # Voice command
agents/calendar_alerts/agent.py           # Upcoming event alerts
lib/icloud_calendar_service.py            # iCloud CalDAV client
lib/google_calendar_service.py            # Google Calendar API
lib/date_util.py                          # Date parsing utilities
```
