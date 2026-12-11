# Follow-up Automation

A local, single-user Flask web app. On demand, it shows the emails, LinkedIn
messages and pipeline items the user owes a reply or follow-up on, and lets
them act on those items.

## Product direction (agreed 2026-12-09)

Each view (Email, LinkedIn) shows two kinds of item:

| | **Owe a reply** | **Chase** |
|---|---|---|
| Source | Gmail: the other party sent the latest message in an inbox thread, read or not | Scout: open tasks assigned to the user, due or overdue |
| Typical case | Prospect asked something | You sent the demo follow-up, no reply, a Scout task says send a reminder |
| Shows | The thread, grouped by company | Task, due date, card (company/person, board › column), notes, plus the latest email thread with that contact |
| Actions | Open in Gmail, Skip | Open thread, Draft reminder (planned), mark task done in Scout (planned) |

- **Scout is the CRM and the source of truth for follow-ups.** Tasks
  attach to a company or person card, not to an email thread. The app finds
  the thread by matching the card's contact addresses or company domain in
  Gmail.
- **Channel:** Scout tasks have no channel field. Until they do, a task
  whose text mentions "LI" or "LinkedIn" goes to the LinkedIn view, and
  everything else goes to Email (`sources/scout.infer_channel`).
- **Real Scout task shape** (from the Scout MCP `scout_list_card_tasks`):
  task id, text, due date, days overdue, assignee, card name and type
  (org/person), board › column, and optional notes. The stub mirrors this.
- **Planned, not built:**
  - *(Built 2026-12-09)* **Respond** on each Owe a reply / email Chase card:
    type or dictate an instruction; Claude drafts; the user edits, then saves a
    Gmail draft and/or creates a calendar invite.
  - *Mark done in Scout* needs Scout write access.
  - Never send email or change Scout without the user confirming in the UI.
- **Scout access (pending, via Francesca):** read tasks; get each card's
  contact addresses and domain; update or complete tasks; ideally a channel
  field on tasks.

**Current state:** Gmail is real (read-only). Owe a reply and the Gmail
thread lookup for Chase work against the live mailbox. Scout tasks are
sample data from the stub. Calendar is a placeholder. LinkedIn messages
aren't connected; the LinkedIn view shows only LinkedIn-channel Chase tasks.

## Folder structure

```
app.py                Flask server: "/" serves templates/index.html; JSON under /api/*
  GET  /api/emails              -> gmail.get_owed_replies()      (Owe a reply)
  GET  /api/chase?channel=email|linkedin -> chase.get_chase_items() (Chase)
  POST /api/emails/skip  {thread_id, latest_message_id} -> skip_store.skip()
  POST /api/chase/tasks  {text, card_name, channel, card_type?, due_date?, contact_emails?,
                          company_domain?, notes?} -> task_store.add_task()  (app only, not Scout)
  POST /api/chase/tasks/done {task_id: "app-..."} -> task_store.complete_task()  (UI confirms first)
  POST /api/compose      {instruction, thread_id?, task_id?} -> composer.compose()  (Claude draft; sends nothing)
  POST /api/drafts       {to, cc, subject, body, thread_id?} -> gmail.create_draft()  (never sends)
  POST /api/invite/chat {message, conversation_id?, thread_id?, task_id?}
                         -> invite_assistant.chat()  {conversation_id, reply, proposal|null}
  POST /api/invite/chat/send {conversation_id} -> invite_assistant.send()
                         (creates the stored, agreed proposal; only the Send invite button calls it)
  GET  /api/calendar/clashes?start&end -> calendar.find_clashes()  (live warning on the form)
  GET  /api/calendar/free-slots[?start&end] -> calendar.get_free_slots()  (days[].starts for pickers)
  GET  /api/calendar/invite-context?thread_id|task_id -> composer.invite_context()
                         (suggested title + attendees; no Claude call)
  POST /api/calendar/events {title, start_local, duration_minutes, attendees, description?}
                         -> calendar.create_event()  (Meet link; emails invites; UI confirms first)
composer.py           Claude Sonnet 5.5 (claude-sonnet-5-5, effort medium, structured JSON output,
                      server-side fallbacks "default"). Context: thread text, Scout task, free slots.
                      Style rules mirror the user's `scout-follow-up-email` / `zaki-availability` skills.
                      Recipients are filtered server-side to addresses in the thread/task/instruction.
invite_assistant.py   Invite chat. Manual tool loop on INVITE_MODEL (env/.env, default
                      claude-haiku-5-5; sonnet-5-5 adds server-side fallbacks), effort low.
                      Tools: find_people (gmail.search_people: all mail, any date, includes
                      you), check_time (calendar.find_clashes), and the turn-ending ask_user /
                      propose_invite. Proposals are validated server-side (times, <= 8 h, not
                      past, attendees only from find_people / the user's own messages / the
                      thread or task) and stored; Claude never creates events. Context: today,
                      21-day date list, free slots (get_availability(working_days=10)), thread/
                      task people. Conversations in memory, 2 h TTL.
chase.py              all_tasks() = Scout tasks (source="scout") + app-added tasks (source="app").
                      Joins them with Gmail: email-channel tasks get `last_thread`
                      (gmail.find_latest_thread on the card's contact_emails/company_domain).
skip_store.py         App-side skip memory: data/skipped_emails.json = {thread_id: latest_message_id}.
                      A thread stays hidden only while that is still its latest message.
task_store.py         Chase tasks added in the app (Scout can't be written to yet):
                      data/chase_tasks.json, Scout task shape + source="app", ids "app-<12 hex>".
                      Done = deleted from the file. Composer finds them via chase.all_tasks().
sources/
  google_auth.py      Shared Google OAuth. SCOPES = gmail.readonly, gmail.compose, calendar.events.
                      get_credentials(required) never prompts; missing scopes -> GoogleSetupError
                      telling the user to run `python -m sources.google_auth` (interactive sign-in).
  gmail.py            Gmail. Shared scanner (_scan) with batched thread fetches: in-memory cache
                      keyed by threads.list historyId (only changed threads are re-read),
                      batches of 25 with a 1 s pause and backoff, because Gmail rate-limits
                      per mailbox. The first load after a restart reads the whole inbox.
                      get_owed_replies(limit=None, days=None): inbox threads whose latest
                        non-bulk message isn't from you (SENT label or From = profile address),
                        read or unread. Threads whose latest message is calendar mail
                        (_is_calendar: Google Calendar sender, Outlook Accepted:/Declined:...
                        subjects, text/calendar) are left out. No age limit (the user wants old ones kept; `days`
                        is optional). Scans up to OWED_MAX_SCANNED (500) inbox threads and returns
                        every match, sorted by days waiting, oldest first.
                      find_latest_thread(addresses, domains): latest non-bulk thread, any folder.
                      get_unread_threads(limit=10): original unread view (unused by UI).
                      get_thread_context(thread_id): plain-text thread for drafting (quoted
                        history stripped, long messages explicitly marked shortened).
                      create_draft(to, cc, subject, body, thread_id?): threaded reply draft with
                        the default Gmail signature. Never sends.
                      Thread item: {thread_id, latest_message_id, company, gmail_url, sender,
                        subject, snippet, date, unread, last_from_me, days_since_last,
                        days_waiting}  (days_waiting is None when you wrote last)
                      company = other party's email domain (own domain ignored), else
                        "Internal" / "Personal email addresses". UI groups by it.
                      Drops bulk mail (List-Unsubscribe, CATEGORY_PROMOTIONS/UPDATES)
                      and threads skipped in the app.
  scout.py            STUB (fictional sample data): get_followup_tasks() ->
                        [{task_id, text, due_date, days_overdue, assignee, card_name,
                          card_type, board, column, notes, contact_emails,
                          company_domain, channel}]
                      infer_channel(text): "linkedin" if text mentions LI/LinkedIn, else "email".
  calendar.py         get_free_slots(start?, end?): availability per the zaki-availability rules
                        (UK, weekdays 9-6, 30 min, 15 min buffer, absences/OOO busy, never today).
                      create_event(...): event with Google Meet, sendUpdates="all".
templates/
  index.html          Pages #<channel>/<mode>: channel tabs Email | LinkedIn, then two buttons
                      Owe a reply | Chase. Each page has its own Refresh and loads the first
                      time it's opened. Email › Owe a reply: grouped by company (Open in Gmail,
                      Skip, Respond). Chase pages: task cards (+ last email for Email), "+ Add
                      task" form, Done on app-added tasks. LinkedIn › Owe a reply: placeholder.
                      #invite: Calendar invite creator. inviteChat ("Describe the invite": chat
                      with Claude, 🎤 webkitSpeechRecognition en-GB hidden if unsupported; the
                      agreed invite appears as a card with "Send invite"). Below it, separate
                      and not filled by the chat: the manual inviteForm (title, date, start,
                      end, attendees, description, free-slot buttons, live clash warning;
                      confirm() before creating). Both are also behind "📅 Calendar invite" in
                      Respond (chat knows the thread/task; form prefilled from invite-context).
                      The form is also used for Claude's proposed invite in drafts.
                      LinkedIn has only Chase (#linkedin/chase); Email has Owe a reply + Chase.
launchd/              launchd agent plist (always-on service)
credentials/          OAuth client JSON + token.json (git-ignored, local only)
data/                 App state: skipped_emails.json, chase_tasks.json (git-ignored)
requirements.txt      flask, google-auth, google-auth-oauthlib, google-api-python-client,
                      anthropic, python-dotenv
```

## Rules

- **Never commit credentials.** Nothing in `credentials/` (OAuth client
  `client_secret*.json` / `google_oauth_credentials.json`, `token.json`) is
  ever committed, printed, logged or pasted. `.gitignore` covers it. Check
  `git status` before any commit.
- Each data source lives in `sources/<name>.py` and returns plain lists of
  dicts. `app.py` only routes; API logic stays in `sources/`.
- Keep the dict shapes above stable. The UI depends on them.
- Google scopes live in `sources/google_auth.SCOPES`. Adding one means the
  user must run `python -m sources.google_auth` again. Say so when you add
  one. There is deliberately no `gmail.send` scope: the app only makes drafts.
- Claude credentials: ANTHROPIC_API_KEY (currently set in the installed launchd
  plist; app.py also loads a git-ignored .env, which never overrides the
  environment), else the `ant auth login` profile. Never print or log the key.
- Anything that sends email or changes the calendar or CRM must be confirmed
  by the user in the UI before it happens.
- Skips are app-side state only. Never modify Gmail to implement skip/dismiss.
- Render email and CRM text with `textContent`, never `innerHTML`.
- The server binds to `127.0.0.1` only.

## Running

```bash
source venv/bin/activate
python app.py               # http://127.0.0.1:5001
python -m sources.gmail     # prints 10 newest threads you owe a reply on
```

The app normally runs always-on as the launchd agent
`com.followup-automation.app` (plist in `launchd/`, log at
`~/Library/Logs/follow-up-automation.log`). After code changes, restart it
with `launchctl kickstart -k gui/$(id -u)/com.followup-automation.app`. It
holds port 5001, so `bootout` it before running `python app.py` manually.

Always run from the project root. `sources/calendar.py` has the same name as
Python's standard `calendar` module, so `sources/` must never come first on
the import path. `sources/gmail.py` guards against this when run directly.
