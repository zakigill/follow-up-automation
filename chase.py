"""Chase items: Scout follow-up tasks, joined with the latest Gmail thread.

A Scout task is attached to a company or person card, not to an email thread,
so for email-channel tasks we look up the latest thread with the card's
contact addresses or company domain.

Tasks come from Scout (sample data for now) plus tasks added in the app
(task_store), which can't be written to Scout yet.
"""

from __future__ import annotations

import task_store
from sources import gmail, scout

CHANNELS = ("email", "linkedin")


def all_tasks() -> list[dict]:
    """Scout tasks (source="scout") and app-added tasks (source="app"), sorted
    like Scout: dated tasks by due date (most overdue first), then undated."""
    tasks = [{**t, "source": "scout"} for t in scout.get_followup_tasks()]
    tasks += task_store.list_tasks()
    return sorted(tasks, key=lambda t: (t["due_date"] is None, t["due_date"] or ""))


def get_chase_items(channel: str) -> list[dict]:
    """Open Scout tasks for one channel. Email tasks gain `last_thread`.

    last_thread: the gmail.find_latest_thread summary (with last_from_me,
    days_since_last, gmail_url), or None if there's no email history with
    that contact. If the lookup fails, `last_thread_error` says why.
    """
    items = [t for t in all_tasks() if t["channel"] == channel]
    if channel != "email":
        return items

    for t in items:
        t["last_thread"] = None
        try:
            domains = [t["company_domain"]] if t.get("company_domain") else []
            t["last_thread"] = gmail.find_latest_thread(t.get("contact_emails"), domains)
        except gmail.GmailSetupError:
            raise
        except Exception as err:  # one bad lookup shouldn't hide the task
            t["last_thread_error"] = f"{type(err).__name__}: {err}"
    return items
