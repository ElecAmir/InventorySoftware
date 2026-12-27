"""Critical server tables must travel with the backup file and survive a restore.

Drives the real HTTP boundary with an in-process TestClient against the
hermetic database from conftest.py. The production inventory.db is never used.
"""
import json

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("backup_viewer", "viewer123")
VIEWER2 = ("backup_viewer2", "viewer123")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _clean_own_rows(client):
    """Keep this file's accounts/requests out of other tests' exact counts.

    Depending on `client` matters: the temp DB schema is created by TestClient's
    lifespan, so querying it before that would fail with 'no such table'.
    """
    names = (VIEWER[0], VIEWER2[0], "backup_viewer3")

    def clean():
        with main.SessionLocal() as db:
            db.query(main.StockRequest).filter(main.StockRequest.requester.in_(names)).delete(
                synchronize_session=False)
            db.query(main.UserSession).filter(main.UserSession.username.in_(names)).delete(
                synchronize_session=False)
            db.query(main.User).filter(main.User.username.in_(names)).delete(
                synchronize_session=False)
            db.commit()

    clean()
    yield
    clean()


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _seed_part():
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [{"id": "part-bk-1", "name": "قطعه پشتیبان", "stockCode": "BK-1",
                          "qty": 7, "unit": "عدد", "value": "", "attrs": {}}]
        data.setdefault("projects", [])
        data.setdefault("reservations", [])
        data.setdefault("logs", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()


def _file_request(c, creds, headers):
    r = c.post("/api/stock-requests", auth=creds, headers=headers,
               json={"partId": "part-bk-1", "qty": 2, "projectId": "", "note": "تست پشتیبان"})
    assert r.status_code == 200, r.text
    return r.json()["row"]["id"]


def test_export_contains_every_critical_table(client):
    _seed_part()
    admin_h = _session(client, ADMIN)
    r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                    json={"username": VIEWER[0], "password": VIEWER[1], "can_edit": False})
    assert r.status_code == 200, r.text
    viewer_h = _session(client, VIEWER)
    rid = _file_request(client, VIEWER, viewer_h)

    r = client.get("/api/backup/server-tables", auth=ADMIN, headers=admin_h)
    assert r.status_code == 200, r.text
    body = r.json()
    for key in ("users", "user_sessions", "stock_requests", "server_time",
                "backup_config", "backup_state"):
        assert isinstance(body.get(key), list), key
    assert any(u["username"] == VIEWER[0] for u in body["users"])
    assert any(x["id"] == rid and x["requester"] == VIEWER[0] for x in body["stock_requests"])
    assert body["server_time"] and body["backup_config"]

    # The auto-backup file built on the server carries the same tables.
    with main.SessionLocal() as db:
        auto = main._build_backup_payload(db)
    assert auto["serverTables"]["users"] == body["users"]
    assert auto["_meta"]["backupVersion"] == 4


def test_restore_brings_back_users_sessions_and_requests(client):
    _seed_part()
    admin_h = _session(client, ADMIN)
    client.post("/api/users", auth=ADMIN, headers=admin_h,
                json={"username": VIEWER2[0], "password": VIEWER2[1], "can_edit": False})
    viewer_h = _session(client, VIEWER2)
    rid = _file_request(client, VIEWER2, viewer_h)
    saved = client.get("/api/backup/server-tables", auth=ADMIN, headers=admin_h).json()

    with main.SessionLocal() as db:
        db.query(main.StockRequest).filter(main.StockRequest.id == rid).delete(
            synchronize_session=False)
        db.query(main.UserSession).filter(main.UserSession.username == VIEWER2[0]).delete(
            synchronize_session=False)
        db.query(main.User).filter(main.User.username == VIEWER2[0]).delete(
            synchronize_session=False)
        db.commit()

    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h,
                   json={"tables": saved})
    assert r.status_code == 200, r.text
    assert r.json()["restored"]["stock_requests"] >= 1
    with main.SessionLocal() as db:
        assert db.query(main.User).filter_by(username=VIEWER2[0]).one()
        assert db.query(main.StockRequest).filter_by(id=rid).one()
        assert db.query(main.UserSession).filter_by(username=VIEWER2[0]).count() >= 1


def test_non_admin_cannot_export_and_old_backup_is_a_noop(client):
    _seed_part()
    admin_h = _session(client, ADMIN)
    client.post("/api/users", auth=ADMIN, headers=admin_h,
                json={"username": "backup_viewer3", "password": "viewer123", "can_edit": False})
    viewer_h = _session(client, ("backup_viewer3", "viewer123"))
    denied = client.get("/api/backup/server-tables", auth=("backup_viewer3", "viewer123"),
                        headers=viewer_h)
    assert denied.status_code == 403

    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h, json={"tables": {}})
    assert r.status_code == 200 and r.json()["restored"] == {}


def test_restore_refuses_a_file_with_no_admin(client):
    admin_h = _session(client, ADMIN)
    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h,
                   json={"tables": {"users": [{"username": "someone", "hashed_password": "x",
                                               "is_admin": False, "can_edit": False}]}})
    assert r.status_code == 400
