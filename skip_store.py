"""App-side memory of skipped email threads. Never touches Gmail.

Stored in data/skipped_emails.json as {thread_id: latest_message_id}: the id
of the thread's latest message at the moment it was skipped. A thread stays
hidden only while that is still its latest message; a newer message (e.g.
the prospect replied again) makes it resurface.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
SKIPS_FILE = DATA_DIR / "skipped_emails.json"

# Gmail thread/message ids are hex strings.
_ID_RE = re.compile(r"^[0-9a-fA-F]{6,32}$")
_lock = threading.Lock()


def is_valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def load() -> dict[str, str]:
    """Return {thread_id: latest_message_id}; creates the file if missing."""
    with _lock:
        return _read()


def is_skipped(skips: dict[str, str], thread_id: str, latest_message_id: str) -> bool:
    """Hidden only if skipped AND nothing newer has arrived since."""
    return skips.get(thread_id) == latest_message_id


def skip(thread_id: str, latest_message_id: str) -> None:
    """Record (or update) a skip."""
    with _lock:
        skips = _read()
        skips[thread_id] = latest_message_id
        _write(skips)


def _read() -> dict[str, str]:
    if not SKIPS_FILE.exists():
        _write({})
        return {}
    try:
        data = json.loads(SKIPS_FILE.read_text() or "{}")
    except json.JSONDecodeError:
        # Don't crash the app on a hand-edited/corrupt file; keep a copy and start fresh.
        SKIPS_FILE.replace(SKIPS_FILE.with_suffix(".json.corrupt"))
        _write({})
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _write(skips: dict[str, str]) -> None:
    """Atomic write: a crash mid-save can't leave a half-written file."""
    DATA_DIR.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".skipped_emails.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(skips, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, SKIPS_FILE)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
