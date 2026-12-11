"""Google Calendar source: free slots (availability) and creating invites.

Availability follows the same rules as the `zaki-availability` Claude skill:
UK time (Europe/London), weekdays 9am to 6pm, 30 minute calls, 15 minutes
clear before and after any existing event, starts on the hour or half hour,
earliest first, never today, consecutive starts merged into ranges.

Busy rules (free/busy alone misses some, so events are read directly):
  - out-of-office events: busy
  - all-day / multi-day events: busy only if the title says the person is
    absent (away, holiday, OOO, off, leave, sick); otherwise flagged, not busy
  - timed events: busy unless declined. Ones marked "Free" still count when
    they have other attendees (a real meeting) or an absence title; solo
    "Free" reminders don't block time but are flagged
  - invites not yet answered count as busy and are flagged
Working-location and birthday entries are ignored.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from googleapiclient.discovery import build

from sources import google_auth
from sources.google_auth import CALENDAR_EVENTS

TZ = ZoneInfo("Europe/London")
TZ_NOTE = "(All times UK)"
DAY_START, DAY_END = time(9, 0), time(18, 0)
SLOT = timedelta(minutes=30)
BUFFER = timedelta(minutes=15)

_ABSENCE = re.compile(r"\b(away|holiday|holidays|ooo|out of office|off|leave|annual leave|sick|vacation)\b", re.I)


def _service():
    creds = google_auth.get_credentials([CALENDAR_EVENTS])
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def default_window(today: date | None = None) -> tuple[date, date]:
    """Tomorrow through the end of next working week (covers 'this week' and 'next week')."""
    today = today or datetime.now(TZ).date()
    next_monday = today + timedelta(days=7 - today.weekday())
    return today + timedelta(days=1), next_monday + timedelta(days=4)


def _fmt_time(t: datetime) -> str:
    s = t.strftime("%I:%M%p").lstrip("0").lower()
    return s.replace(":00", "")


def _fmt_day(d: date) -> str:
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def _join_ranges(ranges: list[str]) -> str:
    return ranges[0] if len(ranges) == 1 else ", ".join(ranges[:-1]) + " or " + ranges[-1]


def _parse(ev_time: dict) -> datetime:
    return datetime.fromisoformat(ev_time["dateTime"]).astimezone(TZ)


def get_free_slots(start: date | None = None, end: date | None = None) -> dict:
    """Free call slots per weekday in [start, end] (default: default_window()).

    {timezone, tz_note, window: [start, end],
     days: [{date, label, ranges: ["10:30am to 12:30pm", ...], line, starts: ["2026-12-14T10:30", ...]}],
     no_slot_days: ["Thu 3 Dec", ...], flags: [str]}
    `line` is ready to paste: "Tue 29 Sep: 10:30am to 12:30pm or 3:30pm to 6pm".
    """
    if start is None or end is None:
        start, end = default_window()
    today = datetime.now(TZ).date()
    start = max(start, today + timedelta(days=1))  # never offer today

    service = _service()
    events = []
    page_token = None
    while True:
        resp = service.events().list(
            calendarId="primary",
            timeMin=datetime.combine(start, time.min, TZ).isoformat(),
            timeMax=datetime.combine(end + timedelta(days=1), time.min, TZ).isoformat(),
            singleEvents=True, orderBy="startTime", maxResults=250, pageToken=page_token,
        ).execute()
        events += resp.get("items", [])
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    busy: list[tuple[datetime, datetime]] = []
    flags: list[str] = []
    for ev in events:
        etype = ev.get("eventType", "default")
        title = ev.get("summary", "(no title)")
        if etype in ("workingLocation", "birthday") or ev.get("status") == "cancelled":
            continue
        me = next((a for a in ev.get("attendees", []) if a.get("self")), None)
        if me and me.get("responseStatus") == "declined":
            continue

        if "date" in ev.get("start", {}):  # all-day / multi-day
            d0 = date.fromisoformat(ev["start"]["date"])
            d1 = date.fromisoformat(ev["end"]["date"])  # exclusive
            if etype == "outOfOffice" or _ABSENCE.search(title):
                busy.append((datetime.combine(d0, time.min, TZ), datetime.combine(d1, time.min, TZ)))
            else:
                flags.append(f"All-day “{title}” on {_fmt_day(d0)} isn't blocking time; double-check it.")
            continue

        s, e = _parse(ev["start"]), _parse(ev["end"])
        free_marked = ev.get("transparency") == "transparent"
        others = [a for a in ev.get("attendees", []) if not a.get("self")]
        if etype == "outOfOffice" or not free_marked or others or _ABSENCE.search(title):
            busy.append((s, e))
            if me and me.get("responseStatus") == "needsAction":
                flags.append(f"Unanswered invite “{title}” on {_fmt_day(s.date())} {_fmt_time(s)} is treated as busy.")
        else:
            flags.append(f"“{title}” on {_fmt_day(s.date())} is marked Free and isn't blocking time.")

    days, no_slot_days = [], []
    d = start
    while d <= end:
        if d.weekday() < 5:
            starts = []
            t = datetime.combine(d, DAY_START, TZ)
            last = datetime.combine(d, DAY_END, TZ) - SLOT
            while t <= last:
                if not any(t - BUFFER < be and t + SLOT + BUFFER > bs for bs, be in busy):
                    starts.append(t)
                t += SLOT
            ranges, run = [], []
            for st in starts:
                if run and st - run[-1] != SLOT:
                    ranges.append((run[0], run[-1] + SLOT)); run = []
                run.append(st)
            if run:
                ranges.append((run[0], run[-1] + SLOT))
            label = _fmt_day(d)
            if ranges:
                texts = [f"{_fmt_time(a)} to {_fmt_time(b)}" for a, b in ranges]
                days.append({"date": d.isoformat(), "label": label, "ranges": texts,
                             "line": f"{label}: {_join_ranges(texts)}",
                             # Each free 30-minute start, for slot pickers: "YYYY-MM-DDTHH:MM" UK time.
                             "starts": [st.strftime("%Y-%m-%dT%H:%M") for st in starts]})
            else:
                no_slot_days.append(label)
        d += timedelta(days=1)

    return {"timezone": "Europe/London", "tz_note": TZ_NOTE, "window": [start.isoformat(), end.isoformat()],
            "days": days, "no_slot_days": no_slot_days, "flags": flags}


def create_event(title: str, start_local: str, duration_minutes: int, attendees: list[str],
                 description: str = "") -> dict:
    """Create an event with a Google Meet link and email invites to attendees.

    start_local: "YYYY-MM-DDTHH:MM" in UK time. Returns {event_id, html_link, meet_link}.
    """
    start = datetime.fromisoformat(start_local).replace(tzinfo=TZ)
    end = start + timedelta(minutes=duration_minutes)
    body = {
        "summary": title,
        "description": description,
        "start": {"dateTime": start.isoformat(), "timeZone": "Europe/London"},
        "end": {"dateTime": end.isoformat(), "timeZone": "Europe/London"},
        "attendees": [{"email": a} for a in attendees],
        "conferenceData": {"createRequest": {"requestId": uuid.uuid4().hex,
                                             "conferenceSolutionKey": {"type": "hangoutsMeet"}}},
    }
    ev = _service().events().insert(
        calendarId="primary", body=body, conferenceDataVersion=1, sendUpdates="all"
    ).execute()
    return {"event_id": ev.get("id"), "html_link": ev.get("htmlLink"), "meet_link": ev.get("hangoutLink")}


def get_availability(working_days: int | None = None) -> list[dict]:
    """Free slots, one dict per day (see get_free_slots).

    Default window: default_window(). With `working_days`, from tomorrow through
    that many weekdays ahead.
    """
    if not working_days:
        return get_free_slots()["days"]
    start = datetime.now(TZ).date() + timedelta(days=1)
    end, counted = start, 0
    while True:
        if end.weekday() < 5:
            counted += 1
            if counted == working_days:
                break
        end += timedelta(days=1)
    return get_free_slots(start, end)["days"]


def find_clashes(start_local: str, end_local: str) -> list[dict]:
    """Events that overlap [start, end) (UK time "YYYY-MM-DDTHH:MM"), by the same
    busy rules as get_free_slots (declined, cancelled, solo "Free" and
    non-absence all-day events don't count). [{title, start, end, all_day}]"""
    start = datetime.fromisoformat(start_local).replace(tzinfo=TZ)
    end = datetime.fromisoformat(end_local).replace(tzinfo=TZ)
    events = _service().events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=50,
    ).execute().get("items", [])
    clashes = []
    for ev in events:
        etype = ev.get("eventType", "default")
        title = ev.get("summary", "(no title)")
        if etype in ("workingLocation", "birthday") or ev.get("status") == "cancelled":
            continue
        me = next((a for a in ev.get("attendees", []) if a.get("self")), None)
        if me and me.get("responseStatus") == "declined":
            continue
        if "date" in ev.get("start", {}):
            if etype == "outOfOffice" or _ABSENCE.search(title):
                clashes.append({"title": title, "start": ev["start"]["date"], "end": ev["end"]["date"], "all_day": True})
            continue
        s, e = _parse(ev["start"]), _parse(ev["end"])
        if not (s < end and e > start):
            continue
        others = [a for a in ev.get("attendees", []) if not a.get("self")]
        if etype == "outOfOffice" or ev.get("transparency") != "transparent" or others or _ABSENCE.search(title):
            clashes.append({"title": title, "start": s.strftime("%Y-%m-%dT%H:%M"),
                            "end": e.strftime("%Y-%m-%dT%H:%M"), "all_day": False})
    return clashes
