"""Regression tests for the v41 deduction-request flow.

Uses the hermetic DB from conftest.py (never the real inventory.db) and drives
the real HTTP boundary with an in-process TestClient.
"""
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import main


ADMIN = ("admin", "admin123")
VIEWER = ("viewer_req", "viewer123")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _basic(creds):
    import base64
    token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _session(c, creds):
    # Only this fixture user's sessions are cleared; other users stay signed in.
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    # v89: lock calls use headers only, so Basic auth must ride along.
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _edit_headers(c, headers):
    """Headers carrying the caller's own edit lock (v89: request actions
    need the lock)."""
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


@pytest.fixture(autouse=True)
def _clear_locks(client):
    # v89: no lock may leak between tests — another user holding the lock
    # would make the next test's acquire fail with 409.
    with main.SessionLocal() as db:
        db.query(main.Lock).delete(synchronize_session=False)
        db.commit()
    yield
    with main.SessionLocal() as db:
        db.query(main.Lock).delete(synchronize_session=False)
        db.commit()


def _seed_part_and_project():
    """Seed one part and one project directly, then bump the state version."""
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [{"id": "part-req-1", "name": "مقاومت تست", "stockCode": "R-REQ-1",
                          "qty": 10, "unit": "عدد", "value": "۱ کیلو", "attrs": {}}]
        data["projects"] = [{"id": "prj-req-1", "name": "پروژه درخواست", "description": "",
                             "groupId": None, "createdAt": "2026-01-01T00:00:00.000Z"}]
        data.setdefault("reservations", [])
        data.setdefault("logs", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
        return row.version


def test_request_flow_preview_files_admin_fulfills(client):
    version = _seed_part_and_project()
    admin_h = _session(client, ADMIN)

    # create a preview-only account through the admin API
    r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                    json={"username": VIEWER[0], "password": VIEWER[1], "can_edit": False})
    assert r.status_code == 200, r.text
    viewer_h = _session(client, VIEWER)

    # preview user can file, but cannot approve
    r = client.post("/api/stock-requests", auth=VIEWER, headers=viewer_h,
                    json={"partId": "part-req-1", "qty": 3, "projectId": "prj-req-1",
                          "note": "برای پروژه تست"})
    assert r.status_code == 200, r.text
    req = r.json()["row"]
    assert req["status"] == "pending" and req["qty"] == 3
    assert req["requester"] == VIEWER[0] and req["partName"] == "مقاومت تست"
    assert req["projectName"] == "پروژه درخواست"

    denied = client.post(f"/api/stock-requests/{req['id']}/fulfill", auth=VIEWER, headers=viewer_h)
    assert denied.status_code == 403

    listed = client.get("/api/stock-requests", auth=VIEWER, headers=viewer_h)
    assert listed.status_code == 200 and len(listed.json()["rows"]) == 1
    row = listed.json()["rows"][0]
    assert row["stockQty"] == 10 and row["availableQty"] == 10

    # admin approves: stock is deducted, version advances, both actors recorded
    # (v89: the approver must hold the edit lock)
    admin_lock = _edit_headers(client, admin_h)
    ok = client.post(f"/api/stock-requests/{req['id']}/fulfill", auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["part"]["qty"] == 7
    assert body["version"] > version

    with main.SessionLocal() as db:
        state = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(state.data)
        part = next(p for p in data["parts"] if p["id"] == "part-req-1")
        assert part["qty"] == 7
        logs = [l for l in main._warehouse_log_payloads(db)
                if l.get("partId") == "part-req-1"
                and "درخواست کسر" in str(l.get("details", ""))]
        assert logs
        text = logs[-1]["details"]
        assert VIEWER[0] in text and ADMIN[0] in text
        assert "درخواست داد" in text and "تأیید کرد" in text
        assert logs[-1]["action"] == "out" and logs[-1]["qty"] == 3
        assert logs[-1]["user"] == ADMIN[0]
        assert logs[-1]["actionType"] == "part_request"

    req_logs = client.get("/api/logs", params={"kind": "part_request"},
                          auth=ADMIN, headers=admin_h)
    assert req_logs.status_code == 200, req_logs.text
    # v3.8.14: creation and fulfilment are both recorded.
    assert req_logs.json()["total"] == 2
    parts_logs = client.get("/api/logs", params={"kind": "parts"},
                            auth=ADMIN, headers=admin_h)
    assert parts_logs.status_code == 200
    assert any(row.get("partId") == "part-req-1" for row in parts_logs.json()["rows"])

    dup = client.post(f"/api/stock-requests/{req['id']}/fulfill", auth=ADMIN, headers=admin_lock)
    assert dup.status_code == 409
    # approved requests leave the review desk for good
    after = client.get("/api/stock-requests", auth=ADMIN, headers=admin_h)
    assert after.json()["rows"] == []


def test_request_validation(client):
    _seed_part_and_project()
    admin_h = _session(client, ADMIN)
    user = "viewer_bad"
    r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                    json={"username": user, "password": "pass1234", "can_edit": False})
    assert r.status_code == 200, r.text
    h = _session(client, (user, "pass1234"))

    assert client.post("/api/stock-requests", auth=(user, "pass1234"), headers=h,
                       json={"partId": "part-req-1", "qty": 0, "projectId": "prj-req-1"}).status_code == 400
    no_project = client.post("/api/stock-requests", auth=(user, "pass1234"), headers=h,
                             json={"partId": "part-req-1", "qty": 1, "projectId": ""})
    assert no_project.status_code == 200, no_project.text
    assert no_project.json()["row"]["projectName"] == "بدون پروژه هدف"
    assert client.post("/api/stock-requests", auth=(user, "pass1234"), headers=h,
                       json={"partId": "nope", "qty": 1, "projectId": "prj-req-1"}).status_code == 404
    assert client.post("/api/stock-requests", auth=(user, "pass1234"), headers=h,
                       json={"partId": "part-req-1", "qty": 1, "projectId": "no-project"}).status_code == 404

    # more than the available stock is refused at approval time
    req = client.post("/api/stock-requests", auth=(user, "pass1234"), headers=h,
                      json={"partId": "part-req-1", "qty": 99, "projectId": "prj-req-1"}).json()["row"]
    too_many = client.post(f"/api/stock-requests/{req['id']}/fulfill", auth=ADMIN,
                               headers=_edit_headers(client, admin_h))
    assert too_many.status_code == 409


def test_review_shows_only_pending(client):
    """Approved rows leave the desk immediately; pending rows always remain."""
    _seed_part_and_project()
    with main.SessionLocal() as db:
        db.query(main.StockRequest).delete(synchronize_session=False)
        db.commit()
    admin_h = _session(client, ADMIN)
    now = main.server_now()
    old = now - timedelta(hours=72)
    fresh = now - timedelta(hours=1)
    with main.SessionLocal() as db:
        created_ids = []
        for i in range(1, 61):
            created = now - timedelta(seconds=(60 - i) * 60)
            approved = fresh if i == 5 else old
            row = main.StockRequest(
                part_id="part-req-1", part_code="R-REQ-1", part_name="مقاومت تست",
                unit="عدد", qty=1, project_id="prj-req-1", project_name="پروژه درخواست",
                note="", requester="user" + str(i), created_at=created,
                status="pending" if i == 1 else "done", approved_by="admin",
                approved_at=None if i == 1 else approved)
            db.add(row)
            db.flush()
            created_ids.append(row.id)
        db.commit()

    r = client.get("/api/stock-requests", auth=ADMIN, headers=admin_h)
    assert r.status_code == 200, r.text
    body = r.json()
    ids = {row["id"] for row in body["rows"]}
    # only the pending row (created_ids[0]) survives; all approved rows are gone
    expected = {created_ids[0]}
    assert ids == expected
    assert body["visible"] == 1 and body["scanned"] == 1
    assert all(row["status"] == "pending" for row in body["rows"])


def test_new_requests_feed(client):
    _seed_part_and_project()
    with main.SessionLocal() as db:
        db.query(main.StockRequest).delete(synchronize_session=False)
        db.commit()
    admin_h = _session(client, ADMIN)
    with main.SessionLocal() as db:
        ids = []
        for i in range(3):
            row = main.StockRequest(
                part_id="part-req-1", part_code="R-REQ-1", part_name="مقاومت تست",
                unit="عدد", qty=1, project_id="prj-req-1", project_name="پروژه درخواست",
                note="", requester="viewer", created_at=main.server_now(),
                status="pending")
            db.add(row)
            db.flush()
            ids.append(row.id)
        db.commit()

    r = client.get(f"/api/stock-requests/new?after={ids[0]}", auth=ADMIN, headers=admin_h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [row["id"] for row in body["rows"]] == ids[1:]
    assert body["maxId"] == ids[-1]


def test_new_feed_ignores_approved_rows(client):
    """A login must not be greeted with «new requests» for old fulfilled rows."""
    _seed_part_and_project()
    with main.SessionLocal() as db:
        db.query(main.StockRequest).delete(synchronize_session=False)
        db.commit()
    admin_h = _session(client, ADMIN)
    now = main.server_now()
    with main.SessionLocal() as db:
        for i in range(10):
            db.add(main.StockRequest(
                part_id="part-req-1", part_code="R-REQ-1", part_name="مقاومت تست",
                unit="عدد", qty=1, project_id="prj-req-1", project_name="پروژه درخواست",
                note="", requester="old_user" + str(i), created_at=now,
                status="done", approved_by="admin", approved_at=now))
        db.commit()

    feed = client.get("/api/stock-requests/new?after=0", auth=ADMIN, headers=admin_h)
    assert feed.status_code == 200, feed.text
    assert feed.json()["rows"] == []

    with main.SessionLocal() as db:
        row = main.StockRequest(
            part_id="part-req-1", part_code="R-REQ-1", part_name="مقاومت تست",
            unit="عدد", qty=2, project_id="prj-req-1", project_name="پروژه درخواست",
            note="", requester="viewer", created_at=now, status="pending")
        db.add(row)
        db.flush()
        new_id = row.id
        db.commit()

    feed2 = client.get("/api/stock-requests/new?after=0", auth=ADMIN, headers=admin_h)
    assert [x["id"] for x in feed2.json()["rows"]] == [new_id]
