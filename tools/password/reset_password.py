# -*- coding: utf-8 -*-
"""
رمز عبور ادمین را بدون نیاز به لاگین بازنشانی می‌کند.
کاربرد:
    python reset_password.py
"""

import os
import sys
import sqlite3
from datetime import datetime, timedelta, timezone
from getpass import getpass

import bcrypt

DB_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "app", "inventory.db"))


def _read_password(prompt):
    """getpass() when a console is attached, stdin when input is piped.

    3.5.3: getpass on Windows reads the console directly, so the Control
    Panel's subprocess (which pipes the new password on stdin) hung forever.
    Piped input is honoured first; a real console still gets no-echo input.
    """
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except Exception:
        interactive = False
    if not interactive:
        line = sys.stdin.readline() if sys.stdin is not None else ""
        if line:
            print(prompt + "(from stdin)")
            return line.rstrip("\r\n")
    return getpass(prompt)


def _log_password_change(con):
    """Leave a row in the user-activity trail: this menu has no login."""
    try:
        row = con.execute("SELECT offset_seconds FROM server_time WHERE id = 1").fetchone()
        offset = float(row[0]) if row and row[0] is not None else 0.0
    except sqlite3.Error:
        offset = 0.0
    moment = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=offset)
    con.execute(
        "INSERT INTO history (timestamp, user, action_type, item_id, details) "
        "VALUES (?, 'server', 'password_change', NULL, ?)",
        (moment.strftime("%Y-%m-%d %H:%M:%S.%f"),
         "رمز عبور حساب ادمین از منوی سرور (server.bat) تغییر کرد"),
    )

def main():
    if not os.path.exists(DB_PATH):
        print(f"Error: Database file not found: {DB_PATH}")
        sys.exit(1)

    print("Resetting admin password...")
    print("=" * 50)

    new_pass = _read_password("Enter new password: ")
    if not new_pass:
        print("Password cannot be empty.")
        sys.exit(1)

    confirm_pass = _read_password("Confirm new password: ")
    if new_pass != confirm_pass:
        print("Passwords do not match.")
        sys.exit(1)

    if len(new_pass) < 4:
        print("Password must be at least 4 characters.")
        sys.exit(1)

    hashed = bcrypt.hashpw(new_pass.encode("utf-8"), bcrypt.gensalt())

    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute(
        "UPDATE users SET hashed_password = ? WHERE username = ?",
        (hashed.decode("utf-8"), "admin"),
    )
    # v88 (D-minor-5): the old code printed success even when no admin
    # row existed -- an UPDATE affecting 0 rows still "succeeded".
    if cur.rowcount != 1:
        con.rollback()
        con.close()
        print("Error: admin user not found in the database; "
              "password was NOT reset.")
        sys.exit(1)
    _log_password_change(con)
    con.commit()
    con.close()

    print("Successfully reset admin password.")

if __name__ == "__main__":
    main()
