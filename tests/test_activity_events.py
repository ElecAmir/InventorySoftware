"""What the «فعالیت‌های کاربران» tab must record.

Each test pins one of the four requested families: sign-ins, entering/leaving
edit mode, admin changes (users, clock, backups) and server lifecycle events.
The wording is part of the contract: these rows are read by a person, so a
developer-style detail ("can_edit=True") is a failure, not a cosmetic issue.
"""

import base64
import importlib.util
import os
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

import main

ADMIN_PASS = "admin123"


def auth(username="admin", password=ADMIN_PASS):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def drop_sessions(username="admin"):
    """A leftover session makes the next sign-in a 409 on purpose."""
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=username).delete()
        db.query(main.Lock).filter_by(user=username).delete()
        db.commit()


def login(client, username="admin", password=ADMIN_PASS):
    drop_sessions(username)
    response = client.post("/api/login", headers=auth(username, password))
    assert response.status_code == 200, response.text
    return {**auth(username, password), "X-Session-Id": response.json()["session_id"]}


def newest(action_type, user=None):
    """Newest row of one action_type (optionally for one user)."""
    with main.SessionLocal() as db:
        query = db.query(main.Log).filter(main.Log.action_type == action_type)
        if user is not None:
            query = query.filter(main.Log.user == user)
        row = query.order_by(main.Log.id.desc()).first()
        return (row.user, row.action_type, row.details, row.timestamp) if row else None


def test_sign_in_is_recorded_with_time_and_persian_detail():
    with TestClient(main.app) as client:
        login(client)
        row = newest("login", "admin")
        assert row is not None
        _user, _action, detail, stamp = row
        assert detail == "ورود به حساب کاربری"
        assert stamp is not None  # the time the tab shows


def test_silent_relogin_is_not_mistaken_for_a_new_sign_in():
    with TestClient(main.app) as client:
        login(client)
        drop_sessions("admin")  # the tab was closed, the session row expired
        headers = {**auth(), "X-Silent-Relogin": "true"}
        assert client.post("/api/login", headers=headers).status_code == 200
        assert "خودکار" in newest("login", "admin")[2]


def test_entering_and_leaving_edit_mode_is_recorded():
    with TestClient(main.app) as client:
        session = login(client)
        acquired = client.post("/api/lock/edit", headers=session)
        assert acquired.status_code == 200
        assert "حالت ویرایش" in newest("lock_acquire", "admin")[2]
        # Releasing needs the token handed out by the acquire call.
        release = {**session, "X-Edit-Token": acquired.json()["token"]}
        assert client.delete("/api/lock/edit", headers=release).status_code == 200
        assert "پیش‌نمایش" in newest("lock_release", "admin")[2]


def test_admin_user_management_events_are_recorded():
    name = "u_" + uuid.uuid4().hex[:8]
    with TestClient(main.app) as client:
        admin = login(client)

        assert client.post("/api/users", json={"username": name, "password": "pw123456"},
                           headers=admin).status_code == 200
        assert newest("user_create", "admin")[2] == (
            f"حساب «{name}» ساخته شد — اجازهٔ ویرایش: ندارد")

        assert client.patch(f"/api/users/{name}", json={"can_edit": True},
                            headers=admin).status_code == 200
        assert newest("user_permission", "admin")[2] == f"اجازهٔ ویرایش برای «{name}» فعال شد"

        assert client.patch(f"/api/users/{name}", json={"can_edit": False},
                            headers=admin).status_code == 200
        assert newest("user_permission", "admin")[2] == f"اجازهٔ ویرایش برای «{name}» گرفته شد"

        assert client.patch(f"/api/users/{name}", json={"password": "newpw123"},
                            headers=admin).status_code == 200
        assert newest("user_password", "admin")[2] == f"رمز عبور «{name}» توسط ادمین تغییر کرد"

        assert client.delete(f"/api/users/{name}", headers=admin).status_code == 200
        assert newest("user_delete", "admin")[2] == f"حساب «{name}» حذف شد"


def test_own_password_change_is_recorded():
    with TestClient(main.app) as client:
        session = login(client)
        same = client.put("/api/password",
                          json={"old_password": ADMIN_PASS, "new_password": ADMIN_PASS},
                          headers=session)
        assert same.status_code == 200, same.text
        assert newest("password_change", "admin")[2] == "رمز عبور حساب کاربری خود تغییر کرد"


def test_clock_change_is_recorded(monkeypatch):
    # The clock logic has its own tests; here only the audit row matters.
    monkeypatch.setattr(main, "set_manual_time", lambda db, value: (True, "ok"))
    with TestClient(main.app) as client:
        admin = login(client)
        response = client.post("/api/time", json={"action": "manual", "tehran": "2026-11-06T10:00"},
                               headers=admin)
        assert response.status_code == 200, response.text
        assert newest("server_time", "admin")[2] == "تاریخ و ساعت سرور به صورت دستی تنظیم شد"


def test_failed_clock_sync_leaves_no_row(monkeypatch):
    monkeypatch.setattr(main, "sync_time_from_internet",
                        lambda db, prefer=None: (False, "offline"))
    with main.SessionLocal() as db:
        before = db.query(main.Log).filter(main.Log.action_type == "server_time").count()
    with TestClient(main.app) as client:
        admin = login(client)
        assert client.post("/api/time", json={"action": "sync"},
                           headers=admin).status_code == 200
    with main.SessionLocal() as db:
        after = db.query(main.Log).filter(main.Log.action_type == "server_time").count()
    assert after == before  # a failed sync changed nothing, so it logs nothing


def test_backup_download_and_restore_are_recorded():
    with TestClient(main.app) as client:
        admin = login(client)
        payload = {"action": "download", "counts": {"parts": 12, "pallets": 3}}
        assert client.post("/api/audit/backup", json=payload, headers=admin).status_code == 200
        assert newest("backup_download", "admin")[2] == "فایل پشتیبان دانلود شد — 12 قطعه، 3 پالت"

        payload = {"action": "restore", "counts": {"parts": 5}}
        assert client.post("/api/audit/backup", json=payload, headers=admin).status_code == 200
        assert newest("backup_restore", "admin")[2] == "پشتیبان بازیابی شد — 5 قطعه"


def test_backup_restore_is_admin_only_and_unknown_action_is_rejected():
    name = "u_" + uuid.uuid4().hex[:8]
    with TestClient(main.app) as client:
        admin = login(client)
        assert client.post("/api/users", json={"username": name, "password": "pw123456",
                                               "can_edit": True}, headers=admin).status_code == 200
        try:
            plain = login(client, name, "pw123456")
            response = client.post("/api/audit/backup", json={"action": "restore"}, headers=plain)
            assert response.status_code == 403
            assert newest("backup_restore", name) is None

            bad = client.post("/api/audit/backup", json={"action": "wipe"}, headers=admin)
            assert bad.status_code == 400
        finally:
            client.delete(f"/api/users/{name}", headers=admin)


def test_group_filter_scopes_rows_and_totals():
    with TestClient(main.app) as client:
        admin = login(client)
        for group in ("session", "admin", "server"):
            envelope = client.get(f"/api/history?page=1&per_page=0&group={group}",
                                  headers=admin).json()
            assert envelope["total"] == len(envelope["rows"])
            types = {row["action_type"] for row in envelope["rows"]}
            assert types <= set(main.HISTORY_GROUPS[group])
        everything = client.get("/api/history?page=1&per_page=0", headers=admin).json()
        assert everything["total"] >= 1
        assert {r["action_type"] for r in everything["rows"]} <= set(main.ACTIVITY_TYPES)


def test_hidden_navigation_group_does_not_break_unknown_values():
    with TestClient(main.app) as client:
        admin = login(client)
        # An unknown/legacy group is treated as "all", never as an empty list —
        # and never as a window into warehouse rows (the old "data" tab).
        response = client.get("/api/history?page=1&per_page=0&group=data", headers=admin)
        assert response.status_code == 200
        body = response.json()
        assert body["total"] >= 1
        assert {r["action_type"] for r in body["rows"]} <= set(main.ACTIVITY_TYPES)


def test_warehouse_save_stays_out_of_the_activity_trail():
    """A data change belongs to «رویدادهای انبار»; it must not add a row here."""
    with TestClient(main.app) as client:
        session = login(client)
        state = client.get("/api/state", headers=session)
        lock = client.post("/api/lock/edit", headers=session)
        assert lock.status_code == 200, lock.text
        headers = {**session, "X-State-Version": state.headers["X-State-Version"],
                   "X-Edit-Token": lock.json()["token"]}
        payload = state.json()
        payload["parts"] = list(payload.get("parts") or []) + [{
            "id": "test-part-activity", "name": "قطعهٔ آزمایشی",
            "stockCode": "T-ACT-1", "qty": 3}]

        with main.SessionLocal() as db:
            before = db.query(main.Log).count()
        saved = client.put("/api/state", json=payload, headers=headers)
        assert saved.status_code == 200, saved.text
        with main.SessionLocal() as db:
            after = db.query(main.Log).count()
        assert after == before

        # ... while the warehouse list did record the same change.
        rows = client.get("/api/logs?per_page=5", headers=session).json()["rows"]
        assert any(row.get("action") in ("add", "in") for row in rows)
        client.delete("/api/lock/edit", headers=headers)


def test_legacy_warehouse_rows_are_hidden_and_purgeable():
    with main.SessionLocal() as db:
        db.add(main.Log(user="admin", action_type="part_edit",
                        details="ویرایش قطعه — ردیف قدیمی"))
        db.commit()
    try:
        with TestClient(main.app) as client:
            admin = login(client)
            body = client.get("/api/history?page=1&per_page=0", headers=admin).json()
            actions = {r["action_type"] for r in body["rows"]}
            assert "part_edit" not in actions
            assert actions <= set(main.ACTIVITY_TYPES)
    finally:
        with main.SessionLocal() as db:
            db.query(main.Log).filter_by(action_type="part_edit").delete()
            db.commit()


def test_server_event_tool_writes_persian_row(tmp_path, monkeypatch):
    source = os.path.join(os.path.dirname(__file__), "..", "tools", "server_events", "log_event.py")
    spec = importlib.util.spec_from_file_location("log_event_tool", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    db_file = str(tmp_path / "history.db")
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp DATETIME, "
                "user VARCHAR, action_type VARCHAR, item_id INTEGER, details TEXT)")
    con.execute("CREATE TABLE server_time (id INTEGER PRIMARY KEY, offset_seconds FLOAT)")
    con.commit()
    con.close()

    monkeypatch.setattr(module, "DB_PATH", db_file)
    assert module.main(["log_event.py", "port", "8000", "8001"]) == 0
    assert module.main(["log_event.py", "stop", "8001"]) == 0

    rows = sqlite3.connect(db_file).execute(
        "SELECT user, action_type, details FROM history ORDER BY id").fetchall()
    assert [r[1] for r in rows] == ["server_port", "server_stop"]
    assert all(r[0] == "server" for r in rows)
    assert rows[0][2] == "پورت سرور از 8000 به 8001 تغییر کرد"
    assert rows[1][2] == "سرور خاموش شد — پورت 8001"
    # A missing database or an unknown verb must stay silent, not crash the menu.
    monkeypatch.setattr(module, "DB_PATH", str(tmp_path / "missing.db"))
    assert module.main(["log_event.py", "stop", "8001"]) == 0
    assert module.main(["log_event.py"]) == 0
