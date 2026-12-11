"""Chase items: Scout follow-up tasks, joined with the latest Gmail thread.

A Scout task is attached to a company or person card, not to an email thread,
so for email-channel tasks we look up the latest thread with the card's
contact addresses or company domain.
"""

from __future__ import annotations

from sources import gmail, scout

CHANNELS = ("email", "linkedin")


def get_chase_items(channel: str) -> list[dict]:
    """Open Scout tasks for one channel. Email tasks gain `last_thread`.

    last_thread: the gmail.find_latest_thread summary (with last_from_me,
    days_since_last, gmail_url), or None if there's no email history with
    that contact. If the lookup fails, `last_thread_error` says why.
    """
    items = [t for t in scout.get_followup_tasks() if t["channel"] == channel]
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
