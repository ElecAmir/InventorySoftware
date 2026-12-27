"""HTTP regression tests for reject / cancel / edit of deduction requests.

Runs against the hermetic DB from conftest.py; production inventory.db is never
opened. Each test restores the app_state row it touched so other suites' exact
counts stay intact.
"""
import json

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("req_action_viewer", "viewer123")
OTHER = ("req_action_other", "viewer123")
PART = {"id": "part-req-actions", "name": "قطعه اقدامات", "stockCode": "RA-1",
        "qty": 40, "unit": "عدد", "value": "", "attrs": {}}


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None
    names = (VIEWER[0], OTHER[0])

    def clean():
        with main.SessionLocal() as db:
            db.query(main.Lock).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(main.StockRequest.requester.in_(names)).delete(
                synchronize_session=False)
            db.query(main.UserSession).filter(main.UserSession.username.in_(names)).delete(
                synchronize_session=False)
            db.query(main.User).filter(main.User.username.in_(names)).delete(
                synchronize_session=False)
            if snap is not None:
                row = db.query(main.AppState).filter(main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()

    clean()
    yield
    clean()


def _basic(creds):
    import base64
    token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    # v89: lock calls use headers only, so Basic auth must ride along.
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _lock_headers(c, headers):
    """Headers carrying the caller's own edit lock (v89: reviewer actions
    on a request need the lock)."""
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


def _setup(client, admin_h):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [p for p in data.get("parts", []) if p.get("id") != PART["id"]] + [PART.copy()]
        data.setdefault("projects", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    for creds in (VIEWER, OTHER):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1], "can_edit": False})
        assert r.status_code in (200, 409), r.text


def _file(client, creds, headers, qty=2, project=""):
    r = client.post("/api/stock-requests", auth=creds, headers=headers,
                    json={"partId": PART["id"], "qty": qty, "projectId": project, "note": "نخست"})
    assert r.status_code == 200, r.text
    return r.json()["row"]["id"]


def _events(client, admin_h, part_id=PART["id"]):
    r = client.get("/api/logs?kind=part_request&limit=500", auth=ADMIN, headers=admin_h)
    assert r.status_code == 200, r.text
    rows = [x for x in r.json().get("rows", []) if x.get("partId") == part_id]
    return list(reversed(rows))  # API is newest-first; tests read oldest-first


def test_admin_rejects_and_the_event_names_the_rejecting_user(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    rid = _file(client, VIEWER, viewer_h)

    before = len(_events(client, admin_h))
    r = client.post("/api/stock-requests/%d/reject" % rid, auth=ADMIN,
                    headers=_lock_headers(client, admin_h))
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "rejected"
    assert r.json()["row"]["rejectedBy"] == ADMIN[0]
    assert r.json()["row"]["rejectedAt"]

    rows = _events(client, admin_h)
    assert len(rows) == before + 1
    assert ADMIN[0] in rows[-1]["details"] and "رد کرد" in rows[-1]["details"]
    assert rows[-1]["user"] == ADMIN[0]
    assert rows[-1]["ts"]

    desk = client.get("/api/stock-requests", auth=ADMIN, headers=admin_h).json()
    assert rid not in [x["id"] for x in desk["rows"]]
    assert any(x["id"] == rid for x in client.get(
        "/api/stock-requests/mine", auth=VIEWER, headers=viewer_h).json()["rows"])


def test_requester_edits_qty_and_project_and_event_records_it(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    other_h = _session(client, OTHER)
    rid = _file(client, VIEWER, viewer_h)

    denied = client.patch("/api/stock-requests/%d" % rid, auth=OTHER, headers=other_h,
                          json={"qty": 9, "projectId": ""})
    assert denied.status_code == 403

    before = len(_events(client, admin_h))
    r = client.patch("/api/stock-requests/%d" % rid, auth=VIEWER, headers=viewer_h,
                     json={"qty": 5, "projectId": "", "note": "ویرایش‌شده"})
    assert r.status_code == 200, r.text
    row = r.json()["row"]
    assert row["qty"] == 5 and row["projectName"] == "بدون پروژه هدف" and row["note"] == "ویرایش‌شده"
    rows = _events(client, admin_h)
    assert len(rows) == before + 1 and "ویرایش کرد" in rows[-1]["details"]
    # v3.8.14: before/after travel as structured changes.
    assert {"label": "تعداد", "before": "2", "after": "5"} in rows[-1]["changes"]

    # No-op edits must not spam the log.
    r2 = client.patch("/api/stock-requests/%d" % rid, auth=VIEWER, headers=viewer_h,
                      json={"qty": 5, "projectId": "", "note": "ویرایش‌شده"})
    assert r2.status_code == 200 and r2.json()["changed"] is False
    assert len(_events(client, admin_h)) == before + 1


def test_requester_cancels_and_other_user_cannot(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    other_h = _session(client, OTHER)
    rid = _file(client, VIEWER, viewer_h)

    denied = client.post("/api/stock-requests/%d/cancel" % rid, auth=OTHER, headers=other_h)
    assert denied.status_code == 403
    before = len(_events(client, admin_h))
    r = client.post("/api/stock-requests/%d/cancel" % rid, auth=VIEWER, headers=viewer_h)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "canceled"
    assert r.json()["row"]["canceledAt"]
    rows = _events(client, admin_h)
    assert len(rows) == before + 1 and "لغو کرد" in rows[-1]["details"]
    assert rows[-1]["user"] == VIEWER[0]
    assert rid not in [x["id"] for x in client.get(
        "/api/stock-requests", auth=ADMIN, headers=admin_h).json()["rows"]]


def test_mine_keeps_all_active_plus_fifty_past(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    with main.SessionLocal() as db:
        for i in range(55):
            db.add(main.StockRequest(
                part_id=PART["id"], part_code=PART["stockCode"], part_name=PART["name"],
                unit=PART["unit"], qty=1, project_id="", project_name="بدون پروژه هدف",
                note="", requester=VIEWER[0], created_at=main.server_now(),
                status="pending" if i < 3 else "done"))
        db.commit()
    r = client.get("/api/stock-requests/mine", auth=VIEWER, headers=viewer_h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["active"] == 3 and body["shown"] == 53
    assert len([x for x in body["rows"] if x["status"] == "pending"]) == 3
