# Follow-up Automation

A local, single-user web app that shows, on demand, the emails, LinkedIn
messages and pipeline items you owe a reply or follow-up on, and lets you
act on them.

**Status:** Gmail is live (read-only). Each view has two sections:

- **Owe a reply:** inbox threads where the other person sent the last
  message, read or not, grouped by company. These come from Gmail and work
  now.
- **Chase:** Scout follow-up tasks that are due, each with the last email to
  that contact. The tasks are **sample data** until Scout access is set up.
  The Gmail lookup is real.

LinkedIn messages aren't connected yet. Calendar is a placeholder. See
CLAUDE.md for the plan.

## Setup

Requires Python 3.10 or newer (the venv here uses Homebrew's Python 3.12).
On this Mac `python3` is still the system 3.9, so when recreating the venv
use `python3.12 -m venv venv` instead of `python3` in the first command below.

```bash
cd ~/Developer/follow-up-automation
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Google OAuth credentials (one time)

1. In the [Google Cloud console](https://console.cloud.google.com), create
   a project (or pick an existing one) and enable the **Gmail API**
   (APIs & Services → Library).
2. Configure the consent screen under **Google Auth Platform**:
   - Google Workspace account: set **Audience** to **Internal**.
   - Personal Gmail account: choose **External**, leave it in **Testing**,
     and add yourself as a test user. In Testing mode, sign-ins expire after
     7 days. When that happens, delete `credentials/token.json` and sign in
     again.
3. Under **Clients**, create an OAuth client of type **Desktop app**, then
   download its JSON.
4. Put the file in `credentials/`. Its downloaded name
   (`client_secret_….json`) works as is, or you can rename it to
   `google_oauth_credentials.json`.

`credentials/` is git-ignored. Never commit anything in it.

## Run

Test Gmail on its own (prints the 10 newest threads you owe a reply on):

```bash
python -m sources.gmail
```

The first run opens a browser tab for Google sign-in (read-only Gmail
access). The token is saved to `credentials/token.json` and reused after
that.

Start the web app:

```bash
python app.py
```

Open http://127.0.0.1:5001. Switch between the **Email** and **LinkedIn**
views with the tabs at the top (or go straight to
http://127.0.0.1:5001/#email or http://127.0.0.1:5001/#linkedin).

## Respond: drafting with Claude

Each **Owe a reply** card and each email **Chase** card has a **Respond**
button. Type, or click **🎤 Dictate** (or use Mac dictation with Fn Fn),
what you want to say, e.g. *"thank her, offer my availability next week for
a 30 min call"*, then click **Write draft**.

The app sends Claude Sonnet 5.5 your instruction, the email thread, the
Scout task (for Chase) and your free slots. It follows your
`zaki-availability` rules: UK time, weekdays 9 to 6, 30 minute calls, 15
minute buffer, never today. You get an editable draft (To, Cc, Subject,
Message) and, if you asked to book a time, a proposed invite.

- **Save as Gmail draft** saves it to your Drafts, threaded as a reply when
  there's a thread, with your Gmail signature. **Nothing is ever sent**: you
  send from Gmail.
- **Create invite** (after a confirmation) creates the event with a Google
  Meet link and emails the invite to the attendees.
- Claude may only address people who appear in the thread, the task, or
  your instruction. Anything else is removed and flagged.
- Each draft is one Claude API call (roughly 2 to 5 cents).

### One-time setup for Respond

1. **Google Calendar API:** in the Google Cloud console, open APIs & Services
   → Library and enable it for the same project as Gmail.
2. **Google permissions:** run `python -m sources.google_auth` and approve.
   This adds draft-creation and calendar access to the existing read-only
   Gmail access.
3. **Claude API:** run `brew install anthropics/tap/ant`, then
   `ant auth login` (or set `ANTHROPIC_API_KEY`). This is billed to a Claude
   Console organization, separately from claude.ai. Then restart the app:
   `launchctl kickstart -k gui/$(id -u)/com.followup-automation.app`.

## Company grouping

The Email view groups threads by company, using the other party's email
domain (e.g. `eqnx.vc`). Your own domain is ignored, so a thread where you
sent the last message is grouped under the company you wrote to. Threads
with only colleagues go under **Internal**. Gmail, Outlook and similar
addresses go under **Personal email addresses**. Once Scout is connected,
domains will map to the real company and its pipeline opportunity.

## Opening a thread

Click a card's subject or **Open in Gmail** to open the full thread in Gmail
in a new tab. Gmail marks the thread as read when you open it. That doesn't affect
**Owe a reply**: a thread stays listed until you reply, archive it, or
Skip it.

## Skipping emails

Each email card has a **Skip** button for threads that don't need anything
from you. Skips are stored only in `data/skipped_emails.json`
(git-ignored); Gmail is never changed. A skipped thread stays hidden until
a new message arrives in it, then it comes back. To un-skip everything,
replace that file's contents with `{}`.

## Run at all times (macOS launchd)

A launchd agent keeps the app running at http://127.0.0.1:5001. It starts
when you log in and restarts within about 10 seconds if the app crashes. It
runs with debug mode off.

- Config: `launchd/com.followup-automation.app.plist`. The installed copy is
  in `~/Library/LaunchAgents/`.
- Log: `~/Library/Logs/follow-up-automation.log`

```bash
# status
launchctl print gui/$(id -u)/com.followup-automation.app | grep -E "state|pid"
# restart (after code changes; it doesn't auto-reload)
launchctl kickstart -k gui/$(id -u)/com.followup-automation.app
# stop and remove from login
launchctl bootout gui/$(id -u)/com.followup-automation.app
rm ~/Library/LaunchAgents/com.followup-automation.app.plist
# install again (after editing the plist)
cp launchd/com.followup-automation.app.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.followup-automation.app.plist
```

To work on the code with auto-reload, stop the service first (`bootout`),
then run `python app.py` yourself. Otherwise both try to use port 5001.

## API

| Route               | Returns |
|---------------------|---------|
| `GET /`             | The UI |
| `GET /api/emails`   | Owe a reply: `[{thread_id, latest_message_id, company, gmail_url, sender, subject, snippet, date, unread, last_from_me, days_since_last}]`, or `{"error": …}`. Excludes bulk mail and skipped threads |
| `GET /api/chase?channel=email\|linkedin` | Chase: Scout tasks for that channel (sample data). Email tasks include `last_thread` (same fields as above) or `null` |
| `POST /api/emails/skip` | Body `{thread_id, latest_message_id}` (JSON). Stores the skip in `data/skipped_emails.json`; returns `{"ok": true, …}` |

## Layout

See [CLAUDE.md](CLAUDE.md) for the folder structure and project rules.
