"""Follow-up Automation: local Flask server.

Run from the project root:
    python app.py
Then open http://127.0.0.1:5001 (port 5000 is taken by macOS AirPlay Receiver;
override with PORT=...)
"""

import os
import re
from pathlib import Path

from dotenv import load_dotenv

# Settings such as ANTHROPIC_API_KEY and INVITE_MODEL can live in .env (git-ignored).
# Values already in the environment (e.g. the launchd plist) win. Load before the
# app modules, which read their settings at import time. Never print the key.
load_dotenv(Path(__file__).resolve().parent / ".env", override=False)

from flask import Flask, jsonify, render_template, request  # noqa: E402

import chase  # noqa: E402
import composer  # noqa: E402
import invite_assistant  # noqa: E402
import skip_store  # noqa: E402
import task_store  # noqa: E402
from sources import calendar as gcal  # noqa: E402
from sources import gmail  # noqa: E402

app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/emails")
def api_emails():
    """Owe a reply: inbox threads where the other party sent the latest message."""
    try:
        return jsonify(gmail.get_owed_replies())
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 500
    except Exception as err:  # surface auth/API errors in the page while developing
        app.logger.exception("Failed to fetch owed replies")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/chase")
def api_chase():
    """Chase: Scout follow-up tasks for ?channel=email|linkedin (sample data for now)."""
    channel = request.args.get("channel", "email")
    if channel not in chase.CHANNELS:
        return jsonify({"error": f"channel must be one of {', '.join(chase.CHANNELS)}"}), 400
    try:
        return jsonify(chase.get_chase_items(channel))
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 500
    except Exception as err:
        app.logger.exception("Failed to build chase list")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/chase/tasks", methods=["POST"])
def api_chase_add_task():
    """Add a Chase task, saved in the app (data/chase_tasks.json), not in Scout.

    Body: {"text", "card_name", "channel": "email"|"linkedin", "card_type"?: "org"|"person",
           "due_date"?: "YYYY-MM-DD", "contact_emails"?: [..], "company_domain"?, "notes"?}
    """
    body = _json_body()
    if body is None:
        return jsonify({"error": "Expected a JSON body."}), 415
    try:
        return jsonify({"ok": True, "task": task_store.add_task(body)})
    except task_store.TaskError as err:
        return jsonify({"error": str(err)}), 400


@app.route("/api/chase/tasks/done", methods=["POST"])
def api_chase_task_done():
    """Mark an app-added task done (removes it). Scout tasks can't be changed yet.

    Body: {"task_id": "app-..."}
    """
    body = _json_body()
    if body is None:
        return jsonify({"error": "Expected a JSON body."}), 415
    task_id = body.get("task_id")
    if not task_store.is_app_task_id(task_id):
        return jsonify({"error": "Only tasks added in this app can be marked done here."}), 400
    if not task_store.complete_task(task_id):
        return jsonify({"error": "That task wasn't found. Refresh and try again."}), 404
    return jsonify({"ok": True, "task_id": task_id})


def _json_body():
    """JSON request body, or None. Requiring JSON means other websites can't
    trigger these routes with a plain cross-site form post."""
    return request.get_json(silent=True) if request.is_json else None


def _clean_addresses(value) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(a, str) for a in value):
        return None
    out = [a.strip() for a in value if a.strip()]
    return out if all(composer._EMAIL_RE.fullmatch(a) for a in out) else None


@app.route("/api/compose", methods=["POST"])
def api_compose():
    """Draft an email with Claude from a typed/dictated instruction. Nothing is sent.

    Body: {"instruction": str, "thread_id"?: str, "task_id"?: str}
    """
    body = _json_body()
    if body is None:
        return jsonify({"error": "Expected a JSON body."}), 415
    thread_id = body.get("thread_id") or None
    if thread_id is not None and not skip_store.is_valid_id(thread_id):
        return jsonify({"error": "Invalid thread_id."}), 400
    task_id = body.get("task_id") or None
    if task_id is not None and not (isinstance(task_id, str) and len(task_id) <= 100):
        return jsonify({"error": "Invalid task_id."}), 400
    instruction = body.get("instruction")
    if not isinstance(instruction, str) or len(instruction) > 5000:
        return jsonify({"error": "instruction must be text (max 5000 characters)."}), 400
    try:
        return jsonify(composer.compose(instruction, thread_id=thread_id, task_id=task_id))
    except (composer.ComposeError, gmail.GmailSetupError) as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Compose failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/drafts", methods=["POST"])
def api_drafts():
    """Save a Gmail draft. Never sends.

    Body: {"to": [..], "cc": [..], "subject": str, "body": str, "thread_id"?: str}
    """
    body = _json_body()
    if body is None:
        return jsonify({"error": "Expected a JSON body."}), 415
    to, cc = _clean_addresses(body.get("to", [])), _clean_addresses(body.get("cc", []))
    if to is None or cc is None:
        return jsonify({"error": "to and cc must be lists of email addresses."}), 400
    if not to:
        return jsonify({"error": "Add at least one recipient."}), 400
    subject, text = body.get("subject", ""), body.get("body", "")
    if not isinstance(subject, str) or not isinstance(text, str) or not text.strip():
        return jsonify({"error": "The email body is empty."}), 400
    thread_id = body.get("thread_id") or None
    if thread_id is not None and not skip_store.is_valid_id(thread_id):
        return jsonify({"error": "Invalid thread_id."}), 400
    try:
        return jsonify({"ok": True, **gmail.create_draft(to, cc, subject, text, thread_id=thread_id)})
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Draft creation failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/calendar/free-slots")
def api_calendar_free_slots():
    """Free call slots (zaki-availability rules), tomorrow to end of next week by default.

    Optional ?start=YYYY-MM-DD&end=YYYY-MM-DD (at most 31 days).
    """
    from datetime import date as _date
    try:
        start = _date.fromisoformat(request.args["start"]) if request.args.get("start") else None
        end = _date.fromisoformat(request.args["end"]) if request.args.get("end") else None
    except ValueError:
        return jsonify({"error": "start and end must be dates (YYYY-MM-DD)."}), 400
    if (start is None) != (end is None):
        return jsonify({"error": "Give both start and end, or neither."}), 400
    if start and (end < start or (end - start).days > 31):
        return jsonify({"error": "end must be on or after start, within 31 days."}), 400
    try:
        return jsonify(gcal.get_free_slots(start, end))
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Free slots failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/calendar/invite-context")
def api_calendar_invite_context():
    """Suggested attendees and title for an invite about a thread or a Chase task.

    ?thread_id=... and/or ?task_id=...  ->  {title, attendees: [..], description}
    """
    thread_id = request.args.get("thread_id") or None
    task_id = request.args.get("task_id") or None
    if thread_id is not None and not skip_store.is_valid_id(thread_id):
        return jsonify({"error": "Invalid thread_id."}), 400
    if task_id is not None and len(task_id) > 100:
        return jsonify({"error": "Invalid task_id."}), 400
    try:
        return jsonify(composer.invite_context(thread_id=thread_id, task_id=task_id))
    except (composer.ComposeError, gmail.GmailSetupError) as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Invite context failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/invite/chat", methods=["POST"])
def api_invite_chat():
    """One message in the invite chat. Claude asks questions or proposes an invite.

    Body: {"message": str, "conversation_id"?: str, "thread_id"?: str, "task_id"?: str}
    -> {conversation_id, reply, proposal|null}. Creates nothing.
    """
    body = _json_body()
    if body is None:
        return jsonify({"error": "Expected a JSON body."}), 415
    message = body.get("message")
    if not isinstance(message, str):
        return jsonify({"error": "message must be a string."}), 400
    conversation_id = body.get("conversation_id") or None
    if conversation_id is not None and not (isinstance(conversation_id, str) and re.fullmatch(r"[0-9a-f]{32}", conversation_id)):
        return jsonify({"error": "Invalid conversation_id."}), 400
    thread_id = body.get("thread_id") or None
    if thread_id is not None and not skip_store.is_valid_id(thread_id):
        return jsonify({"error": "Invalid thread_id."}), 400
    task_id = body.get("task_id") or None
    if task_id is not None and not (isinstance(task_id, str) and len(task_id) <= 100):
        return jsonify({"error": "Invalid task_id."}), 400
    try:
        return jsonify(invite_assistant.chat(message, conversation_id, thread_id=thread_id, task_id=task_id))
    except invite_assistant.InviteChatError as err:
        return jsonify({"error": str(err)}), 400
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Invite chat failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/invite/chat/send", methods=["POST"])
def api_invite_chat_send():
    """Create the invite agreed in the chat. Only the page's Send button calls this.

    Body: {"conversation_id": str} -> {ok, event_id, html_link, meet_link}
    """
    body = _json_body()
    if body is None:
        return jsonify({"error": "Expected a JSON body."}), 415
    conversation_id = body.get("conversation_id")
    if not (isinstance(conversation_id, str) and re.fullmatch(r"[0-9a-f]{32}", conversation_id)):
        return jsonify({"error": "Invalid conversation_id."}), 400
    try:
        return jsonify(invite_assistant.send(conversation_id))
    except invite_assistant.InviteChatError as err:
        return jsonify({"error": str(err)}), 400
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Invite send failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/calendar/clashes")
def api_calendar_clashes():
    """Events overlapping ?start=YYYY-MM-DDTHH:MM&end=... (UK time) -> {clashes: [...]}"""
    from datetime import datetime as _dt
    start, end = request.args.get("start", ""), request.args.get("end", "")
    try:
        s, e = _dt.strptime(start, "%Y-%m-%dT%H:%M"), _dt.strptime(end, "%Y-%m-%dT%H:%M")
    except ValueError:
        return jsonify({"error": "start and end must look like 2026-12-15T14:30."}), 400
    if not s < e or (e - s).days > 1:
        return jsonify({"error": "end must be after start, within a day."}), 400
    try:
        return jsonify({"clashes": gcal.find_clashes(start, end)})
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Clash check failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/calendar/events", methods=["POST"])
def api_calendar_events():
    """Create a calendar invite (with Google Meet) and email it to attendees.

    Body: {"title": str, "start_local": "YYYY-MM-DDTHH:MM" (UK), "duration_minutes": int,
           "attendees": [..], "description"?: str}
    """
    body = _json_body()
    if body is None:
        return jsonify({"error": "Expected a JSON body."}), 415
    attendees = _clean_addresses(body.get("attendees", []))
    title, start = body.get("title"), body.get("start_local")
    duration = body.get("duration_minutes")
    if attendees is None or not attendees:
        return jsonify({"error": "Add at least one attendee email address."}), 400
    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "The invite needs a title."}), 400
    try:
        from datetime import datetime as _dt
        _dt.strptime(start, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return jsonify({"error": "start_local must look like 2026-12-15T14:30."}), 400
    if not isinstance(duration, int) or not 5 <= duration <= 480:
        return jsonify({"error": "duration_minutes must be between 5 and 480."}), 400
    description = body.get("description", "")
    try:
        return jsonify({"ok": True, **gcal.create_event(title.strip(), start, duration, attendees,
                                                        description if isinstance(description, str) else "")})
    except gmail.GmailSetupError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        app.logger.exception("Event creation failed")
        return jsonify({"error": f"{type(err).__name__}: {err}"}), 502


@app.route("/api/emails/skip", methods=["POST"])
def api_emails_skip():
    """Remember a skipped thread in data/skipped_emails.json. Gmail is untouched.

    Body (JSON): {"thread_id": "...", "latest_message_id": "..."}
    Requiring a JSON body also means other websites can't trigger this with a
    plain cross-site form post.
    """
    if not request.is_json:
        return jsonify({"ok": False, "error": "Expected a JSON body."}), 415
    body = request.get_json(silent=True) or {}
    thread_id = body.get("thread_id")
    latest_message_id = body.get("latest_message_id")
    if not (skip_store.is_valid_id(thread_id) and skip_store.is_valid_id(latest_message_id)):
        return jsonify({"ok": False, "error": "thread_id and latest_message_id are required."}), 400

    skip_store.skip(thread_id, latest_message_id)
    return jsonify({"ok": True, "thread_id": thread_id, "latest_message_id": latest_message_id})


if __name__ == "__main__":
    # Localhost only: this app reads your mailbox.
    # Debug (auto-reload + in-browser debugger) is on for manual runs; the
    # always-on launchd service sets FLASK_DEBUG=0.
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", 5001)),
        debug=os.environ.get("FLASK_DEBUG", "1") == "1",
    )
