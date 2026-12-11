"""Chase tasks added in the app. Never touches Scout.

Scout is the source of truth for follow-ups, but the app can't write to it
yet. Until it can, tasks added in the app live in data/chase_tasks.json and
are shown alongside Scout's, in the same shape (see sources/scout.py) plus
source="app". Marking one done deletes it from this file.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from datetime import date
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
TASKS_FILE = DATA_DIR / "chase_tasks.json"

CHANNELS = ("email", "linkedin")
CARD_TYPES = ("org", "person")
_EMAIL_RE = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}")
_DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
_ID_RE = re.compile(r"^app-[0-9a-f]{12}$")
_lock = threading.Lock()


class TaskError(ValueError):
    """Bad input for a new task; the message is shown to the user."""


def is_app_task_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def list_tasks() -> list[dict]:
    """App-added tasks in the Scout task shape, with days_overdue worked out for today."""
    with _lock:
        stored = _read()
    today = date.today()
    out = []
    for t in stored:
        due = t.get("due_date")
        overdue = max(0, (today - date.fromisoformat(due)).days) if due else 0
        out.append({**t, "days_overdue": overdue, "source": "app"})
    return out


def add_task(data: dict) -> dict:
    """Validate and save a new task. Returns it as list_tasks() would."""
    text = _text(data.get("text"), "What to do", 500, required=True)
    card_name = _text(data.get("card_name"), "Company or person", 200, required=True)
    notes = _text(data.get("notes"), "Notes", 2000)
    channel = data.get("channel")
    if channel not in CHANNELS:
        raise TaskError("Channel must be Email or LinkedIn.")
    card_type = data.get("card_type") or "org"
    if card_type not in CARD_TYPES:
        raise TaskError("Type must be company or person.")

    due = data.get("due_date") or None
    if due is not None:
        try:
            due = date.fromisoformat(due).isoformat()
        except (TypeError, ValueError):
            raise TaskError("Due date must be a date.") from None

    emails = data.get("contact_emails") or []
    if not isinstance(emails, list) or not all(isinstance(e, str) for e in emails):
        raise TaskError("Contact emails must be a list of addresses.")
    emails = [e.strip().lower() for e in emails if e.strip()]
    bad = [e for e in emails if not _EMAIL_RE.fullmatch(e)]
    if bad:
        raise TaskError(f"Not an email address: {bad[0]}")
    if len(emails) > 20:
        raise TaskError("At most 20 contact emails.")

    domain = _text(data.get("company_domain"), "Company domain", 253).lower()
    domain = re.sub(r"^(https?://)?(www\.)?", "", domain).split("/")[0]
    if domain and not _DOMAIN_RE.match(domain):
        raise TaskError(f"Not a domain: {domain} (e.g. acme.com)")

    task = {
        "task_id": f"app-{uuid.uuid4().hex[:12]}",
        "text": text,
        "due_date": due,
        "assignee": "me",
        "card_name": card_name,
        "card_type": card_type,
        "board": "",
        "column": "",
        "notes": notes,
        "contact_emails": emails,
        "company_domain": domain,
        "channel": channel,
        "created_at": date.today().isoformat(),
    }
    with _lock:
        tasks = _read()
        tasks.append(task)
        _write(tasks)
    return next(t for t in list_tasks() if t["task_id"] == task["task_id"])


def complete_task(task_id: str) -> bool:
    """Remove an app-added task. False if it wasn't there."""
    with _lock:
        tasks = _read()
        kept = [t for t in tasks if t.get("task_id") != task_id]
        if len(kept) == len(tasks):
            return False
        _write(kept)
        return True


def _text(value, label: str, max_len: int, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise TaskError(f"{label} must be text.")
    value = value.strip()
    if required and not value:
        raise TaskError(f"{label} is required.")
    if len(value) > max_len:
        raise TaskError(f"{label} is too long (max {max_len} characters).")
    return value


def _read() -> list[dict]:
    if not TASKS_FILE.exists():
        return []
    try:
        data = json.loads(TASKS_FILE.read_text() or "[]")
    except json.JSONDecodeError:
        # Keep a copy of a corrupt file rather than crash or silently lose it.
        TASKS_FILE.replace(TASKS_FILE.with_suffix(".json.corrupt"))
        return []
    return [t for t in data if isinstance(t, dict) and is_app_task_id(t.get("task_id"))] \
        if isinstance(data, list) else []


def _write(tasks: list[dict]) -> None:
    """Atomic write: a crash mid-save can't leave a half-written file."""
    DATA_DIR.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".chase_tasks.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(tasks, f, indent=2)
            f.write("\n")
        os.replace(tmp, TASKS_FILE)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
