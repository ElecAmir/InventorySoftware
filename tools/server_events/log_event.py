# -*- coding: utf-8 -*-
"""Record one server-lifecycle event in the user-activity trail.

server.bat calls this after a stop and after a port change. It writes straight
to SQLite instead of going through HTTP on purpose: a stop has to be recorded
while the server is already down, so no request could carry it.

A boot is NOT recorded here: the application writes its own "server_start" row
on startup, which also covers the auto-start task and a manual uvicorn call.
Writing it twice would put two rows in the trail for one start.

Usage:
    python log_event.py stop 8000
    python log_event.py port 8000 8001

Exit code is always 0: a failed audit line must never block the control menu.
"""

import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

DB_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "app", "inventory.db"))
HISTORY_KEEP = 50000
ACTOR = "server"
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _fa(value):
    """Western digits to Persian digits, matching the rest of the audit tab."""
    return str(value).translate(_FA_DIGITS)


def _port(text):
    try:
        value = int(str(text).strip())
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= 65535 else None


def _server_now(con):
    """Server time = UTC + the offset the app stores, kept naive like every row."""
    offset = 0.0
    try:
        row = con.execute("SELECT offset_seconds FROM server_time WHERE id = 1").fetchone()
        if row and row[0] is not None:
            offset = float(row[0])
    except sqlite3.Error:
        pass
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=offset)


def build(argv):
    """(action_type, details) for one command line, or None to stay silent."""
    if len(argv) < 2:
        return None
    kind = argv[1].strip().lower()
    if kind == "stop":
        port = _port(argv[2]) if len(argv) > 2 else None
        detail = "سرور خاموش شد" + (f" — پورت {_fa(port)}" if port else "")
        return "server_stop", detail
    if kind == "port":
        old = _port(argv[2]) if len(argv) > 2 else None
        new = _port(argv[3]) if len(argv) > 3 else None
        if not old or not new or old == new:
            return None
        return "server_port", f"پورت سرور از {_fa(old)} به {_fa(new)} تغییر کرد"
    return None


def _write(db_path, action_type, details):
    """One insert, retried: the server was just killed, so its WAL may still
    be recovering and the first connect can bounce."""
    last = None
    for attempt in range(3):
        try:
            con = sqlite3.connect(db_path, timeout=10)
            try:
                con.execute("PRAGMA busy_timeout=10000")
                con.execute(
                    "INSERT INTO history (timestamp, user, action_type, item_id, details) "
                    "VALUES (?, ?, ?, NULL, ?)",
                    (_server_now(con).strftime("%Y-%m-%d %H:%M:%S.%f"), ACTOR, action_type, details))
                cutoff = con.execute(
                    "SELECT id FROM history ORDER BY id DESC LIMIT 1 OFFSET ?",
                    (HISTORY_KEEP - 1,)).fetchone()
                if cutoff:
                    con.execute("DELETE FROM history WHERE id < ?", (cutoff[0],))
                con.commit()
            finally:
                con.close()
            return
        except sqlite3.Error as exc:
            last = exc
            time.sleep(2)
    raise last


def main(argv):
    action = build(argv)
    if not action or not os.path.exists(DB_PATH):
        return 0
    action_type, details = action
    try:
        _write(DB_PATH, action_type, details)
    except sqlite3.Error as exc:
        print(f"[Inventory] audit log skipped: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
