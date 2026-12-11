"""Scout source: follow-up tasks from the Scout CRM (STUB: sample data).

Scout is the CRM and the source of truth for follow-ups. This will later be
backed by the Scout API or the Scout MCP server. Until then it returns
made-up tasks in the same shape Scout's tasks have (as seen through the Scout
MCP `scout_list_card_tasks`), plus the two contact fields the app will need
from Scout to find the email thread: contact_emails and company_domain.

All names and domains below are fictional (example.* domains are reserved
and never match a real mailbox).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

_LINKEDIN_RE = re.compile(r"\bLI\b|linked\s*in", re.IGNORECASE)


def infer_channel(text: str) -> str:
    """'linkedin' if the task text mentions LI/LinkedIn, else 'email'.

    Stopgap: Scout tasks have no channel field yet. Matches the team's
    shorthand, e.g. "LI 2", "T3 LI", "LI FU to re-engage", "LinkedIn check-in".
    """
    return "linkedin" if _LINKEDIN_RE.search(text or "") else "email"


def _task(task_id, text, due_in_days, card_name, card_type, board, column,
          notes="", contact_emails=(), company_domain=""):
    due = date.today() + timedelta(days=due_in_days) if due_in_days is not None else None
    return {
        "task_id": task_id,
        "text": text,
        "due_date": due.isoformat() if due else None,
        "days_overdue": max(0, -due_in_days) if due_in_days is not None else 0,
        "assignee": "me",
        "card_name": card_name,
        "card_type": card_type,          # "org" or "person"
        "board": board,
        "column": column,
        "notes": notes,
        "contact_emails": list(contact_emails),
        "company_domain": company_domain,
        "channel": infer_channel(text),
    }


def get_followup_tasks() -> list[dict]:
    """Open follow-up tasks assigned to the user (SAMPLE DATA).

    Each item: {task_id, text, due_date, days_overdue, assignee, card_name,
    card_type, board, column, notes, contact_emails, company_domain, channel}
    Sorted like Scout: dated tasks by due date (most overdue first), then undated.
    """
    tasks = [
        _task("sample-1", "Second reminder after demo: no reply to recap email", -2,
              "Example Ventures", "org", "PROSPECTIVE_CUSTOMERS", "Next Steps",
              notes="Demo last week. Sent recap, pricing and 2-pager. Decision maker: Alex.",
              contact_emails=["alex@example-ventures.example"],
              company_domain="example-ventures.example"),
        _task("sample-2", "Follow up on pricing questions", 0,
              "Sample Capital", "org", "PROSPECTIVE_CUSTOMERS", "Priority",
              contact_emails=["sam@samplecapital.example"],
              company_domain="samplecapital.example"),
        _task("sample-3", "Check in: said to re-engage this month", 3,
              "Placeholder Partners", "org", "PROSPECTIVE_CUSTOMERS", "Timing",
              company_domain="placeholder-partners.example"),
        _task("sample-4", "LI 2", -5,
              "Jordan Example", "person", "ANGEL_INVESTOR", "Outreached"),
        _task("sample-5", "LinkedIn check-in: did the materials reach the partner?", 1,
              "Demo Fund", "org", "PROSPECTIVE_CUSTOMERS", "Timing",
              contact_emails=["casey@demofund.example"],
              company_domain="demofund.example"),
        _task("sample-6", "Send value-add intro", None,
              "Test Capital", "org", "PROSPECTIVE_CUSTOMERS", "Next Steps",
              company_domain="testcapital.example"),
    ]
    return sorted(tasks, key=lambda t: (t["due_date"] is None, t["due_date"] or ""))
