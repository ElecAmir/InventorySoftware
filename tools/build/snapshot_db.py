#!/usr/bin/env python
"""Write a consistent copy of an SQLite database for the Windows installer.

Why not just copy the file: the app opens inventory.db in WAL mode, so the
most recent commits live in inventory.db-wal and are not yet in the main
file. A plain file copy can therefore ship a database that is missing the
last transactions (or, worse, a main file from one moment and a WAL from
another). The SQLite backup API reads one consistent snapshot through the
live connection -- WAL included -- and never blocks the running server.

Usage:
    python snapshot_db.py <source.db> <dest.db>

Exit codes:
    0  snapshot written
    2  source database missing
    3  backup failed
"""
import json
import os
import sqlite3
import sys


def counts(con):
    try:
        row = con.execute(
            "select version, data from app_state where id=1").fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    version, data = row
    state = json.loads(data or "{}")
    try:
        users = con.execute("select count(*) from users").fetchone()[0]
    except sqlite3.Error:
        users = 0
    return {
        "state_version": version,
        "parts": len(state.get("parts") or []),
        "pallets": len(state.get("pallets") or []),
        "projects": len(state.get("projects") or []),
        "users": users,
    }


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("usage: snapshot_db.py <source.db> <dest.db>\n")
        return 2
    src, dest = argv[1], argv[2]
    if not os.path.isfile(src):
        sys.stderr.write("source database not found: %s\n" % src)
        return 2

    if os.path.exists(dest):
        os.remove(dest)

    src_con = sqlite3.connect("file:%s?mode=ro" % src.replace("\\", "/"),
                              uri=True)
    try:
        summary = counts(src_con)
        dest_con = sqlite3.connect(dest)
        try:
            src_con.backup(dest_con)
        finally:
            dest_con.close()
    except sqlite3.Error as exc:
        sys.stderr.write("backup failed: %s\n" % exc)
        return 3
    finally:
        src_con.close()

    size = os.path.getsize(dest)
    print("snapshot: %s -> %s (%.2f MB)" % (src, dest, size / 1048576.0))
    if summary:
        print("content: %s" % (summary,))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
