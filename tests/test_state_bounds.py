"""Regression tests: push-only lists must stay bounded so the app does not
get slower as the database grows (state JSON travels on every poll/save)."""
import base64

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import main


def auth(username="admin", password="admin123", session_id=None):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}"}
    if session_id is not None:
        headers["X-Session-Id"] = session_id
    return headers


@pytest.fixture()
def clean_admin():
    # Snapshot the real rows: these tests share the configured database,
    # so every side effect (including history pruning) must be undone.
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        db.commit()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        saved = (row.data, row.version)
        saved_hist = [(l.user, l.action_type, l.item_id, l.details, l.timestamp)
                      for l in db.query(main.Log).order_by(main.Log.id).all()]
    yield
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        row.data, row.version = saved
        db.query(main.Log).delete(synchronize_session=False)
        db.add_all([main.Log(user=u, action_type=a, item_id=i, details=d, timestamp=t)
                    for (u, a, i, d, t) in saved_hist])
        db.commit()


def _login(client):
    response = client.post("/api/login", headers=auth())
    assert response.status_code == 200, response.text
    headers = {**auth(), "X-Session-Id": response.json()["session_id"]}
    return headers


def _edit_headers(client, headers):
    state = client.get("/api/state", headers=headers)
    assert state.status_code == 200, state.text
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    return edit


def test_trim_state_payload_unit():
    # v3.7.0: warehouse logs are unlimited (own table); only the
    # per-batch embedded trail stays capped.
    payload = {"logs": list(range(51500)),
               "batches": [{"logs": list(range(main.BATCH_LOGS_CAP + 500))},
                           {"id": "x"}, "oops"]}
    main.trim_state_payload(payload)
    assert payload["logs"] == list(range(51500))
    assert payload["batches"][0]["logs"] == list(range(500, main.BATCH_LOGS_CAP + 500))
    assert payload["batches"][1] == {"id": "x"}
    assert main.trim_state_payload(None) is None


def test_put_keeps_unbounded_logs(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        # The log no longer travels with /api/state (it has its own paged API),
        # but a full list sent by an older client must still be bounded.
        base["logs"] = [{"id": f"l{i}", "ts": "2026-01-01T00:00:00", "action": "in"}
                        for i in range(51500)]
        # Prepend the oversized batch instead of replacing the stored ones:
        # dropping real project orders would make the server audit real
        # deletions and append its own rows, which are not under test here.
        # The fake batch carries no prjId, so the project audit ignores it.
        base["projects"] = list(base.get("projects") or []) + [
            {"id": "bounds-prj", "name": "پروژه تست"}]
        base["batches"] = [{"id": "b1", "code": "c1", "prjId": "bounds-prj",
                             "status": "wait", "qty": 1,
                             "logs": [{"id": f"b{i}", "ts": "2026-01-01T00:00:00",
                                       "text": f"t{i}"} for i in range(main.BATCH_LOGS_CAP + 500)]
                             }] + list(base.get("batches") or [])
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 200, response.text

        stored = client.get("/api/state", headers=headers).json()
        assert "logs" not in stored  # served by /api/logs instead
        assert len(stored["batches"][0]["logs"]) == main.BATCH_LOGS_CAP
        assert stored["batches"][0]["logs"][0]["id"] == "b500"

        page = client.get("/api/logs?per_page=0&export=1", headers=headers).json()
        # One save appends at most 5000 rows (anti-abuse); history itself
        # has no cap — see test_longterm_storage for >50k rows.
        assert page["total"] >= 5000
        assert "l4999" in [r["id"] for r in page["rows"][:5]]


def test_history_table_is_never_pruned(clean_admin):
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.add_all([main.Log(user="seed", action_type="seed", details=str(i))
                        for i in range(50)])
            db.commit()
            before = db.query(main.Log).count()

        _login(client)  # writes one row; v3.7.0 never prunes history

        with main.SessionLocal() as db:
            assert db.query(main.Log).count() == before + 1
            newest = db.query(main.Log).order_by(main.Log.id.desc()).first()
            assert newest.action_type == "login" and newest.user == "admin"


def test_oversize_state_rejected(clean_admin, monkeypatch):
    monkeypatch.setattr(main, "MAX_STATE_BYTES", 1000)
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        base["parts"] = [{"id": f"p{i}", "name": "x" * 50} for i in range(100)]
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 413, response.text


def test_log_cache_follows_state_version(clean_admin):
    """The parsed-log cache must be dropped when app_state.version changes."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        before = client.get("/api/logs?per_page=1", headers=headers).json()
        base = client.get("/api/state", headers=headers).json()
        row = {"id": "cache-probe-1", "ts": "2026-01-01T00:00:00", "user": "admin",
               "action": "in", "partName": "cache-probe", "qty": 1, "note": ""}
        response = client.put("/api/state", json={**base, "logsAppend": [row]}, headers=edit)
        assert response.status_code == 200, response.text

        found = client.get("/api/logs", params={"q": "cache-probe"}, headers=headers).json()
        assert found["total"] == 1
        assert found["rows"][0]["id"] == "cache-probe-1"
        meta = client.get("/api/logs/meta", headers=headers).json()
        assert meta["total"] == before["total"] + 1


def test_session_touch_is_throttled(clean_admin):
    """Polling must not rewrite last_seen on every request."""
    with TestClient(main.app) as client:
        headers = _login(client)
        sid = headers["X-Session-Id"]
        with main.SessionLocal() as db:
            before = db.query(main.UserSession).filter_by(id=sid).first().last_seen
        for _ in range(3):
            assert client.get("/api/logs/meta", headers=headers).status_code == 200
        with main.SessionLocal() as db:
            after = db.query(main.UserSession).filter_by(id=sid).first().last_seen
        assert after == before


def test_wrong_password_is_not_served_from_the_auth_cache(clean_admin):
    with TestClient(main.app) as client:
        assert client.post("/api/login", headers=auth()).status_code == 200
        assert client.post("/api/login",
                           headers=auth(password="definitely-wrong")).status_code == 401


def test_sqlite_uses_wal(clean_admin):
    with main.SessionLocal() as db:
        assert str(db.execute(text("PRAGMA journal_mode")).scalar()).lower() == "wal"
