"""Google OAuth shared by Gmail and Calendar.

The web app never opens a sign-in window itself. If the saved token is
missing, or lacks a permission a feature needs, it raises an error that tells
the user to run, from the project root:

    python -m sources.google_auth

That opens Google sign-in in the browser once, asks for every permission
below, and saves credentials/token.json (owner-only).
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Run as a script: keep sources/ off the front of the import path, or
# sources/calendar.py would shadow the standard-library `calendar` module.
if __name__ == "__main__" and not __package__:
    sys.path[0] = str(PROJECT_ROOT)

from google.auth.transport.requests import Request  # noqa: E402
from google.oauth2.credentials import Credentials  # noqa: E402
from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402

CREDENTIALS_DIR = PROJECT_ROOT / "credentials"
TOKEN_FILE = CREDENTIALS_DIR / "token.json"

GMAIL_READ = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"    # create drafts (the app never sends)
CALENDAR_EVENTS = "https://www.googleapis.com/auth/calendar.events"  # read events for availability; create invites

SCOPES = [GMAIL_READ, GMAIL_COMPOSE, CALENDAR_EVENTS]

REAUTH_HINT = "Run `python -m sources.google_auth` in the project folder to sign in to Google again."


class GoogleSetupError(RuntimeError):
    """OAuth client file missing, or Google sign-in needed / missing a permission."""


def find_client_secrets() -> Path:
    """The OAuth client JSON: client_secret*.json, else google_oauth_credentials.json."""
    matches = sorted(CREDENTIALS_DIR.glob("client_secret*.json"))
    if matches:
        return matches[0]
    fallback = CREDENTIALS_DIR / "google_oauth_credentials.json"
    if fallback.exists():
        return fallback
    raise GoogleSetupError(
        f"No OAuth client file in {CREDENTIALS_DIR}. Download the Desktop-app OAuth "
        "client JSON from Google Cloud and put it there (client_secret*.json or "
        "google_oauth_credentials.json). See README.md."
    )


def _save(creds: Credentials) -> None:
    TOKEN_FILE.write_text(creds.to_json())
    TOKEN_FILE.chmod(0o600)  # owner-only: this token grants mailbox and calendar access


def get_credentials(required: list[str]) -> Credentials:
    """Saved credentials that include every scope in `required`. Never prompts."""
    if not TOKEN_FILE.exists():
        find_client_secrets()  # clearer error if the client file is missing too
        raise GoogleSetupError("Not signed in to Google yet. " + REAUTH_HINT)

    # Load with the scopes actually granted (stored in the file), not SCOPES,
    # so features already granted keep working before a re-sign-in.
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        _save(creds)
    if not creds.valid:
        raise GoogleSetupError("Google sign-in has expired. " + REAUTH_HINT)

    missing = [s for s in required if s not in (creds.scopes or [])]
    if missing:
        names = ", ".join(s.rsplit("/", 1)[-1] for s in missing)
        raise GoogleSetupError(f"Google sign-in is missing permission: {names}. " + REAUTH_HINT)
    return creds


def sign_in() -> Credentials:
    """Interactive: open the browser and ask for every scope in SCOPES."""
    flow = InstalledAppFlow.from_client_secrets_file(str(find_client_secrets()), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    _save(creds)
    return creds


if __name__ == "__main__":
    creds = sign_in()
    granted = sorted(s.rsplit("/", 1)[-1] for s in (creds.scopes or []))
    print("Signed in. Permissions granted:", ", ".join(granted))
    missing = [s.rsplit("/", 1)[-1] for s in SCOPES if s not in (creds.scopes or [])]
    if missing:
        print("Not granted (tick them on Google's consent screen):", ", ".join(missing))
