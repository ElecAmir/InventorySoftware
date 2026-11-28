import base64

from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def login_headers(client, username="admin", password="admin123"):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=username).delete()
        db.commit()
    r = client.post("/api/login", headers=auth(username, password))
    assert r.status_code == 200, r.text
    return {**auth(username, password), "X-Session-Id": r.json()["session_id"]}


def snapshot_history():
    with main.SessionLocal() as db:
        rows = db.query(main.Log).order_by(main.Log.id).all()
        return [{"id": l.id, "timestamp": l.timestamp, "user": l.user,
                 "action_type": l.action_type, "item_id": l.item_id,
                 "details": l.details} for l in rows]


def restore_history(snap):
    with main.SessionLocal() as db:
        db.query(main.Log).delete()
        for r in snap:
            db.add(main.Log(id=r["id"], timestamp=r["timestamp"], user=r["user"],
                            action_type=r["action_type"], item_id=r["item_id"],
                            details=r["details"]))
        db.commit()


_snap = None


def setup_function():
    global _snap
    _snap = snapshot_history()


def teardown_function():
    restore_history(_snap)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.UserSession).filter_by(username="tmpeditor3").delete()
        db.query(main.User).filter_by(username="tmpeditor3").delete()
        db.commit()


def sample_rows(tag="rt"):
    return [
        {"timestamp": "2026-10-01T10:00:00", "user": "admin",
         "action_type": f"login_{tag}", "item_id": None, "details": "d1"},
        {"timestamp": "2026-10-02T11:30:00", "user": "amir",
         "action_type": f"state_update_{tag}", "item_id": 7, "details": "d2"},
        {"timestamp": "2026-10-03T12:00:00", "user": None,
         "action_type": f"lock_expired_{tag}", "item_id": None, "details": ""},
    ]


def test_admin_round_trip_preserves_rows():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        rows = sample_rows()
        r = client.put("/api/history", json={"rows": rows}, headers=admin)
        assert r.status_code == 200, r.text
        assert r.json()["rows"] == 3
        got = client.get("/api/history?limit=2000", headers=admin).json()
        by_action = {g["action_type"]: g for g in got}
        for row in rows:
            g = by_action[row["action_type"]]
            assert g["timestamp"] == row["timestamp"]
            assert g["user"] == row["user"]
            assert g["item_id"] == row["item_id"]
            assert g["details"] == row["details"]
        assert "backup_restore" in by_action  # the restore itself is recorded


def test_restore_forbidden_for_non_admin_and_anonymous():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        with main.SessionLocal() as db:
            from main import pwd_context
            db.query(main.User).filter_by(username="tmpeditor3").delete()
            db.add(main.User(username="tmpeditor3",
                             hashed_password=pwd_context.hash("x1y2z3"),
                             can_edit=True))
            db.commit()
        editor = login_headers(client, "tmpeditor3", "x1y2z3")
        assert client.put("/api/history", json={"rows": []},
                          headers=editor).status_code == 403
        assert client.put("/api/history", json={"rows": []}).status_code in (401, 403)


def test_restore_rejects_bad_payloads_without_writing():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        before = len(client.get("/api/history?limit=2000", headers=admin).json())
        bad = [
            {},
            {"rows": "nope"},
            {"rows": [{"timestamp": "not-a-date", "user": "a", "action_type": "x"}]},
            {"rows": [{"timestamp": "2026-10-01T10:00:00", "user": "a", "action_type": 5}]},
            {"rows": [{"timestamp": "2026-10-01T10:00:00", "user": "a",
                       "action_type": "x", "item_id": "7"}]},
            {"rows": ["justastring"]},
        ]
        for payload in bad:
            assert client.put("/api/history", json=payload,
                              headers=admin).status_code == 400, payload
        after = len(client.get("/api/history?limit=2000", headers=admin).json())
        assert after == before


def test_restore_enforces_keep_cap():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        rows = [{"timestamp": "2026-09-%02dT08:00:00" % ((i % 28) + 1),
                 "user": "admin", "action_type": f"bulk_{i}",
                 "item_id": None, "details": ""} for i in range(main.HISTORY_KEEP + 5)]
        r = client.put("/api/history", json={"rows": rows}, headers=admin)
        assert r.status_code == 200, r.text
        assert r.json()["rows"] == main.HISTORY_KEEP
        with main.SessionLocal() as db:
            assert db.query(main.Log).count() == main.HISTORY_KEEP


def test_restore_blocked_until_clock_confirmed():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        with main.SessionLocal() as db:
            row = db.query(main.ServerTime).filter_by(id=1).first()
            row.clock_ok = False
            db.commit()
        try:
            r = client.put("/api/history", json={"rows": []}, headers=admin)
            assert r.status_code == 423
            assert "ساعت" in r.json()["detail"]
        finally:
            with main.SessionLocal() as db:
                db.query(main.ServerTime).filter_by(id=1).first().clock_ok = True
                db.commit()
        assert client.put("/api/history", json={"rows": []},
                          headers=admin).status_code == 200


def test_history_limit_param_clamped():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        assert len(client.get("/api/history?limit=2", headers=admin).json()) == 2
        r = client.get("/api/history?limit=999999", headers=admin)
        assert r.status_code == 200
        assert len(r.json()) <= main.HISTORY_KEEP


def test_restore_keeps_newest_rows_and_orders_ids_by_time(monkeypatch):
    """A backup file is newest-first: the cap must drop the oldest rows, and
    the inserted ids must grow with time so prune_history() keeps the newest."""
    monkeypatch.setattr(main, "HISTORY_KEEP", 5)
    with TestClient(main.app) as client:
        admin = login_headers(client)
        rows = [{"timestamp": "2026-10-0%dT10:00:00" % day,
                 "user": "admin", "action_type": "d%d" % day,
                 "item_id": None, "details": ""} for day in range(7, 0, -1)]
        r = client.put("/api/history", json={"rows": rows}, headers=admin)
        assert r.status_code == 200, r.text
        assert r.json()["rows"] == 5
        with main.SessionLocal() as db:
            got = db.query(main.Log).order_by(main.Log.id).all()
        # The five newest rows (d3..d7) survive, ids ascend with time, and the
        # restore marker is the newest entry of all.
        assert [l.action_type for l in got] == [
            "d3", "d4", "d5", "d6", "d7", "backup_restore"]

