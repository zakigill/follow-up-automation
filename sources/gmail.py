"""Gmail source: owed replies, thread lookup, full-thread context, and drafts.

Google sign-in lives in sources/google_auth.py. Reading needs gmail.readonly;
creating drafts needs gmail.compose. The app never sends email.

Run on its own from the project root to print the 10 newest threads you owe a reply on:
    python -m sources.gmail
"""

from __future__ import annotations

import base64
import html
import re
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import getaddresses
from pathlib import Path
from typing import Callable
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# If run as `python sources/gmail.py`, Python puts sources/ first on the import
# path, and sources/calendar.py would shadow the standard-library `calendar`
# module (which the Google libraries import). Point the path at the project
# root instead.
if __name__ == "__main__" and not __package__:
    sys.path[0] = str(PROJECT_ROOT)

from googleapiclient.discovery import build  # noqa: E402

import skip_store  # noqa: E402
from sources import google_auth  # noqa: E402
from sources.google_auth import GMAIL_COMPOSE, GMAIL_READ  # noqa: E402

# Kept for callers that catch gmail.GmailSetupError.
GmailSetupError = google_auth.GoogleSetupError


def _service(required: list[str] | None = None):
    creds = google_auth.get_credentials(required or [GMAIL_READ])
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _header(headers: list[dict], name: str) -> str:
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


# Gmail category labels treated as bulk mail.
BULK_LABELS = {"CATEGORY_PROMOTIONS", "CATEGORY_UPDATES"}

# Upper bound on threads inspected per call. Filtering drops threads after
# they're fetched, so we page until `limit` survive; this cap stops a
# newsletter-heavy inbox from turning one click into hundreds of API calls.
MAX_THREADS_SCANNED = 100


# Consumer mailbox providers: the domain says nothing about the company.
FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.co.uk",
    "live.com", "live.co.uk", "msn.com", "yahoo.com", "yahoo.co.uk", "icloud.com",
    "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com",
    "gmx.de", "web.de", "mail.com", "zoho.com", "btinternet.com", "sky.com",
}
COMPANY_INTERNAL = "Internal"
COMPANY_PERSONAL = "Personal email addresses"

# Second-level labels used under country TLDs (acme.co.uk -> keep 3 labels).
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "ltd", "plc", "me"}


def _base_domain(address: str) -> str:
    """'a@mail.acme.co.uk' -> 'acme.co.uk', 'b@send.calendly.com' -> 'calendly.com'."""
    domain = address.rsplit("@", 1)[-1].strip().lower().rstrip(".>")
    parts = domain.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


_own_address_cache: str | None = None


def _own_address(service) -> str:
    """Address of the signed-in mailbox (looked up once per process)."""
    global _own_address_cache
    if _own_address_cache is None:
        profile = service.users().getProfile(userId="me").execute()
        _own_address_cache = profile.get("emailAddress", "")
    return _own_address_cache


def own_address() -> str:
    """The signed-in mailbox address."""
    return _own_address(_service([GMAIL_READ]))


_first_name_cache: str | None = None


def own_first_name() -> str:
    """First word of the default send-as display name (for sign-offs), or ''."""
    global _first_name_cache
    if _first_name_cache is None:
        _first_name_cache = ""
        try:
            service = _service([GMAIL_READ])
            send_as = service.users().settings().sendAs().list(userId="me").execute().get("sendAs", [])
            default = next((x for x in send_as if x.get("isDefault")), send_as[0] if send_as else {})
            name = default.get("displayName") or ""
            if not name:  # no display name set: use the From name on the latest sent email
                sent = service.users().messages().list(userId="me", q="in:sent", maxResults=1).execute()
                if sent.get("messages"):
                    m = service.users().messages().get(
                        userId="me", id=sent["messages"][0]["id"], format="metadata", metadataHeaders=["From"]
                    ).execute()
                    name = (getaddresses([_header(m.get("payload", {}).get("headers", []), "From")]) or [("", "")])[0][0]
            _first_name_cache = name.strip().split(" ")[0] if name.strip() else ""
        except Exception:
            pass
    return _first_name_cache


def _gmail_url(thread_id: str, own_address: str) -> str:
    """Link to the thread in Gmail on the web.

    authuser picks the right account when several are signed in. Opening the
    thread in Gmail marks it as read there (Gmail's doing, not this app's).
    """
    return f"https://mail.google.com/mail/?authuser={quote(own_address)}#all/{thread_id}"


def _company_for(messages: list[dict], own_domain: str) -> str:
    """Best guess at which company a thread is about, from its participants.

    Looks at From, then To/Cc, newest message first, ignoring the user's own
    domain. The first company (non-freemail) domain wins. Threads with only
    personal addresses -> COMPANY_PERSONAL; only colleagues -> COMPANY_INTERNAL.

    TODO: once Scout is connected, map the domain/contact to the Scout
    company and its pipeline opportunity instead.
    """
    saw_personal = False
    for message in reversed(messages):
        headers = message.get("payload", {}).get("headers", [])
        for field in ("From", "To", "Cc"):
            for _name, addr in getaddresses([_header(headers, field)]):
                if "@" not in addr:
                    continue
                domain = _base_domain(addr)
                if domain == own_domain:
                    continue
                if domain in FREEMAIL_DOMAINS:
                    saw_personal = True
                    continue
                return domain
    return COMPANY_PERSONAL if saw_personal else COMPANY_INTERNAL


def _is_bulk(message: dict) -> bool:
    """True for newsletters/notifications: List-Unsubscribe header or a bulk category."""
    if BULK_LABELS.intersection(message.get("labelIds", [])):
        return True
    headers = message.get("payload", {}).get("headers", [])
    return bool(_header(headers, "List-Unsubscribe"))


def _is_from_me(message: dict) -> bool:
    """Gmail labels everything the user sent (from any alias) SENT."""
    return "SENT" in message.get("labelIds", [])


_ADDR_SAFE = re.compile(r"^[A-Za-z0-9._%+\-@]+$")


def _get_threads(service, thread_ids: list[str]) -> dict[str, dict]:
    """Fetch several threads' metadata in one batched HTTP request."""
    results: dict[str, dict] = {}
    errors: list[Exception] = []

    def on_done(request_id, response, exception):
        if exception is not None:
            errors.append(exception)
        else:
            results[request_id] = response

    batch = service.new_batch_http_request(callback=on_done)
    for tid in thread_ids:
        batch.add(
            service.users().threads().get(
                userId="me",
                id=tid,
                format="metadata",
                metadataHeaders=["From", "To", "Cc", "Subject", "Date", "List-Unsubscribe"],
            ),
            request_id=tid,
        )
    batch.execute()
    if errors and not results:
        raise errors[0]
    return results


def _summarize(thread_id: str, all_messages: list[dict], own_address: str) -> dict | None:
    """Card fields for a thread, from its latest non-bulk message. None if all bulk.

    {thread_id, latest_message_id, company, gmail_url, sender, subject, snippet,
     date, unread, last_from_me, days_since_last}
    latest_message_id is the thread's latest message of any kind (what Skip stores).
    """
    messages = [m for m in all_messages if not _is_bulk(m)]
    if not messages:
        return None
    latest = messages[-1]
    headers = latest.get("payload", {}).get("headers", [])
    sent_ms = int(latest.get("internalDate", "0") or 0)
    days_since = (
        (datetime.now(timezone.utc) - datetime.fromtimestamp(sent_ms / 1000, timezone.utc)).days
        if sent_ms else None
    )
    return {
        "thread_id": thread_id,
        "latest_message_id": all_messages[-1]["id"],
        "company": _company_for(messages, _base_domain(own_address)),
        "gmail_url": _gmail_url(thread_id, own_address),
        "sender": _header(headers, "From"),
        "subject": _header(headers, "Subject") or "(no subject)",
        # Gmail returns snippets HTML-escaped (&lt;, &#39;); decode to plain text.
        "snippet": html.unescape(latest.get("snippet", "")),
        "date": _header(headers, "Date"),
        "unread": "UNREAD" in latest.get("labelIds", []),
        "last_from_me": _is_from_me(latest),
        "days_since_last": days_since,
    }


def _scan(query: str, limit: int, keep: Callable[[dict], bool], apply_skips: bool = True) -> list[dict]:
    """Page through threads matching `query`, newest first, until `limit` are kept.

    Bulk-only threads are dropped; skipped threads too (unless apply_skips is
    False). `keep` gets the summary dict and decides the rest.
    """
    service = _service()
    own_address = _own_address(service)
    skips = skip_store.load() if apply_skips else {}
    results: list[dict] = []
    scanned = 0
    page_token = None

    while len(results) < limit and scanned < MAX_THREADS_SCANNED:
        listing = (
            service.users()
            .threads()
            .list(
                userId="me",
                q=query,
                maxResults=min(max(limit, 10), MAX_THREADS_SCANNED - scanned),
                pageToken=page_token,
            )
            .execute()
        )
        page = listing.get("threads", [])
        fetched = _get_threads(service, [item["id"] for item in page]) if page else {}
        for item in page:
            scanned += 1
            all_messages = fetched.get(item["id"], {}).get("messages", [])
            if not all_messages:
                continue
            # Any new message (theirs, yours, even bulk) counts as new activity.
            if skip_store.is_skipped(skips, item["id"], all_messages[-1]["id"]):
                continue
            summary = _summarize(item["id"], all_messages, own_address)
            if summary and keep(summary):
                results.append(summary)
                if len(results) >= limit:
                    break

        page_token = listing.get("nextPageToken")
        if not page_token:
            break

    return results


def get_owed_replies(limit: int = 20) -> list[dict]:
    """Inbox threads where the other party sent the latest message: you owe a reply.

    Read or unread doesn't matter, so opening a thread in Gmail doesn't make
    it disappear; replying (or archiving it, or Skip in the app) does.
    Bulk mail (List-Unsubscribe, CATEGORY_PROMOTIONS / CATEGORY_UPDATES) and
    threads skipped in the app are excluded. Gmail is never modified.

    Item fields: see _summarize.

    TODO: a future version will further filter to senders that match Scout
    pipeline contacts (see sources/scout.py), so only follow-ups that matter
    to the pipeline are shown.
    """
    return _scan("in:inbox", limit, keep=lambda t: not t["last_from_me"])


def get_unread_threads(limit: int = 10) -> list[dict]:
    """Unread inbox threads (the original first-pass view), same filters and fields."""
    return _scan("is:unread in:inbox", limit, keep=lambda t: True)


def find_latest_thread(addresses: list[str] | None = None, domains: list[str] | None = None) -> dict | None:
    """Latest non-bulk thread (any folder) with any of these addresses or domains.

    Used by Chase to show the last email with a Scout card's contacts. Skips
    are ignored here: a skipped thread is still the conversation history.
    """
    terms = [t for t in (addresses or []) + (domains or []) if t and _ADDR_SAFE.match(t)]
    if not terms:
        return None
    query = "{" + " ".join(f"from:{t} to:{t} cc:{t}" for t in terms) + "}"
    found = _scan(query, limit=1, keep=lambda t: True, apply_skips=False)
    return found[0] if found else None


# ---------------------------------------------------------------------------
# Full thread context (for drafting) and drafts
# ---------------------------------------------------------------------------

MAX_CONTEXT_MESSAGES = 8          # newest messages kept per thread
MAX_BODY_CHARS = 8000             # per message, after quoted history is removed

_QUOTE_STARTS = [
    re.compile(r"\n\s*On [^\n]{0,200}(\n[^\n]{0,200})?wrote:\s*\n", re.S),   # Gmail/Apple
    re.compile(r"\n\s*-{2,}\s*Original Message\s*-{2,}", re.I),             # Outlook
    re.compile(r"\n\s*From:\s[^\n]+\n\s*(Sent|Date):\s", re.I),             # Outlook headers
    re.compile(r"\n\s*Il giorno [^\n]{0,200}ha scritto:", re.I),            # Italian Gmail
    re.compile(r"\n\s*Le [^\n]{0,200}a écrit\s*:", re.I),                   # French Gmail
]


def _b64decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _body_text(payload: dict) -> str:
    """text/plain body if there is one, else text/html with tags stripped."""
    plain, rich = [], []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data and mime == "text/plain":
            plain.append(_b64decode(data))
        elif data and mime == "text/html":
            rich.append(_b64decode(data))
        for child in part.get("parts", []) or []:
            walk(child)

    walk(payload)
    if plain:
        return "\n".join(plain)
    text = "\n".join(rich)
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", text)
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _strip_quoted(text: str) -> str:
    """Drop the quoted earlier messages most clients append under a reply."""
    text = "\n" + text.replace("\r\n", "\n")
    cut = min((m.start() for rx in _QUOTE_STARTS if (m := rx.search(text))), default=len(text))
    lines = [ln for ln in text[:cut].split("\n") if not ln.lstrip().startswith(">")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def get_thread_context(thread_id: str) -> dict:
    """The thread as plain text for drafting: subject, participants, newest messages.

    {thread_id, subject, participants: [{name, email}], omitted_messages,
     messages: [{from, to, cc, date, from_me, body}]}
    Quoted history is removed from each message; very long messages are cut
    with an explicit "[shortened]" marker, never silently.
    """
    service = _service([GMAIL_READ])
    own_address = _own_address(service).lower()
    thread = service.users().threads().get(userId="me", id=thread_id, format="full").execute()
    messages = [m for m in thread.get("messages", []) if not _is_bulk(m)]
    omitted = max(0, len(messages) - MAX_CONTEXT_MESSAGES)

    participants: dict[str, str] = {}
    out = []
    for m in messages[-MAX_CONTEXT_MESSAGES:]:
        headers = m.get("payload", {}).get("headers", [])
        for field in ("From", "To", "Cc"):
            for name, addr in getaddresses([_header(headers, field)]):
                if "@" in addr and addr.lower() != own_address:
                    participants.setdefault(addr.lower(), name)
        body = _strip_quoted(_body_text(m.get("payload", {})))
        if len(body) > MAX_BODY_CHARS:
            body = body[:MAX_BODY_CHARS] + "\n[shortened: message continues]"
        out.append({
            "from": _header(headers, "From"),
            "to": _header(headers, "To"),
            "cc": _header(headers, "Cc"),
            "date": _header(headers, "Date"),
            "from_me": _is_from_me(m),
            "body": body,
        })

    first_headers = (messages[0] if messages else {}).get("payload", {}).get("headers", [])
    return {
        "thread_id": thread_id,
        "subject": _header(first_headers, "Subject"),
        "participants": [{"name": n, "email": e} for e, n in participants.items()],
        "omitted_messages": omitted,
        "messages": out,
    }


def _signature_html(service) -> str:
    """The default Gmail signature (HTML), or '' if none / not readable."""
    try:
        send_as = service.users().settings().sendAs().list(userId="me").execute().get("sendAs", [])
    except Exception:
        return ""
    default = next((s for s in send_as if s.get("isDefault")), send_as[0] if send_as else {})
    return default.get("signature", "") or ""


def _html_to_text(fragment: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", fragment)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def create_draft(to: list[str], cc: list[str], subject: str, body: str,
                 thread_id: str | None = None) -> dict:
    """Save a Gmail draft (never sends). Replies are threaded under `thread_id`.

    Adds the default Gmail signature, as Gmail would. Returns
    {draft_id, message_id, thread_id, gmail_url}.
    """
    service = _service([GMAIL_READ, GMAIL_COMPOSE])
    own_address = _own_address(service)

    msg = EmailMessage()
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)

    if thread_id:
        meta = (
            service.users().threads()
            .get(userId="me", id=thread_id, format="metadata",
                 metadataHeaders=["Message-ID", "References", "Subject"])
            .execute()
        )
        last_headers = (meta.get("messages") or [{}])[-1].get("payload", {}).get("headers", [])
        parent_id = _header(last_headers, "Message-ID")
        if parent_id:
            msg["In-Reply-To"] = parent_id
            refs = _header(last_headers, "References")
            msg["References"] = f"{refs} {parent_id}".strip()
        if not subject:
            subject = _header(last_headers, "Subject")
        if subject and not re.match(r"(?i)^(re|aw|r|sv):", subject):
            subject = "Re: " + subject
    msg["Subject"] = subject or "(no subject)"

    signature = _signature_html(service)
    plain = body + (f"\n\n{_html_to_text(signature)}" if signature else "")
    msg.set_content(plain)
    body_html = html.escape(body).replace("\n", "<br>")
    msg.add_alternative(
        f'<div dir="ltr">{body_html}</div>'
        + (f'<br><div class="gmail_signature">{signature}</div>' if signature else ""),
        subtype="html",
    )

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    payload = {"message": {"raw": raw}}
    if thread_id:
        payload["message"]["threadId"] = thread_id
    draft = service.users().drafts().create(userId="me", body=payload).execute()
    message = draft.get("message", {})
    tid = message.get("threadId") or thread_id
    return {
        "draft_id": draft.get("id"),
        "message_id": message.get("id"),
        "thread_id": tid,
        # A reply draft shows inside its thread; a new email sits in Drafts.
        "gmail_url": _gmail_url(tid, own_address) if thread_id else
                     f"https://mail.google.com/mail/?authuser={quote(own_address)}#drafts",
    }


if __name__ == "__main__":
    threads = get_owed_replies(limit=10)
    if not threads:
        print("Nothing in your inbox is waiting on a reply from you.")
    for i, t in enumerate(threads, 1):
        flag = "unread" if t["unread"] else "read"
        print(f"{i}. [{t['company']}] {t['subject']}  ({flag}, {t['days_since_last']}d ago)")
        print(f"   From:    {t['sender']}")
        print(f"   Thread:  {t['thread_id']}")
        print(f"   Snippet: {t['snippet']}")
        print()
