"""v72 regression tests for the stock-request (deduction request) fixes.

- POST /api/stock-requests refuses the admin (403); the button is hidden
  for the admin in the UI, this pins the same rule on the API.
- An editor may file, but nobody may fulfil their own request (403);
  another reviewer can still fulfil it (200, stock deducted once).
- Terminal-state transitions are all rejected: fulfil/cancel/edit after
  the request left «pending» (409).
- Fulfilling a request whose part was deleted is a 404 and the request
  stays pending; rejecting it still works.
- A request for a part with zero stock may be filed (by design: stock can
  be replenished before approval) but fulfilment is a 409 and stock is
  never driven negative.

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened.
"""
import json

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("v72_viewer", "viewer123")
EDITOR = ("v72_editor", "editor123")
PART = {"id": "part-v72", "name": "قطعه v72", "stockCode": "V72-1",
        "qty": 10, "unit": "عدد", "value": "", "attrs": {}}


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None
    names = (VIEWER[0], EDITOR[0])

    def clean():
        with main.SessionLocal() as db:
            db.query(main.Lock).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(
                main.StockRequest.requester.in_(names)).delete(
                synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username.in_(names)).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username.in_(names)).delete(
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
        db.query(main.UserSession).filter(
            main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    # v89: lock calls use headers only, so Basic auth must ride along.
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _lock_headers(c, headers):
    """Headers carrying the caller's own edit lock (v89)."""
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


def _unlock(c, locked_headers):
    r = c.delete("/api/lock/edit", headers=locked_headers)
    assert r.status_code == 200, r.text


def _setup(client, admin_h, qty=10):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        part = dict(PART, qty=qty)
        data["parts"] = [p for p in data.get("parts", []) if p.get("id") != PART["id"]] + [part]
        data.setdefault("projects", [])
        data.setdefault("reservations", [])
        data.setdefault("logs", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    for creds, can_edit in ((VIEWER, False), (EDITOR, True)):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1],
                              "can_edit": can_edit})
        assert r.status_code in (200, 409), r.text


def _file(client, creds, headers, qty=2):
    r = client.post("/api/stock-requests", auth=creds, headers=headers,
                    json={"partId": PART["id"], "qty": qty, "projectId": "",
                          "note": "v72"})
    assert r.status_code == 200, r.text
    return r.json()["row"]["id"]


def _part_qty():
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        return next(p["qty"] for p in data["parts"] if p["id"] == PART["id"])


def test_admin_cannot_file_stock_request(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.post("/api/stock-requests", auth=ADMIN, headers=admin_h,
                    json={"partId": PART["id"], "qty": 1, "projectId": "", "note": ""})
    assert r.status_code == 403, r.text
    with main.SessionLocal() as db:
        assert db.query(main.StockRequest).filter(
            main.StockRequest.requester == ADMIN[0]).count() == 0


def test_editor_files_but_cannot_fulfill_own_request(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    editor_h = _session(client, EDITOR)
    rid = _file(client, EDITOR, editor_h)
    # Self-approval is refused even though the editor has edit permission.
    # (v89: the editor's own lock is needed to reach the self-approval check.)
    editor_lock = _lock_headers(client, editor_h)
    denied = client.post("/api/stock-requests/%d/fulfill" % rid,
                         auth=EDITOR, headers=editor_lock)
    assert denied.status_code == 403, denied.text
    assert _part_qty() == 10
    _unlock(client, editor_lock)
    # Another reviewer can still fulfil it exactly once.
    admin_lock = _lock_headers(client, admin_h)
    ok = client.post("/api/stock-requests/%d/fulfill" % rid,
                     auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text
    assert ok.json()["part"]["qty"] == 8
    assert ok.json()["row"]["approvedBy"] == ADMIN[0]
    assert _part_qty() == 8
    dup = client.post("/api/stock-requests/%d/fulfill" % rid,
                      auth=ADMIN, headers=admin_lock)
    assert dup.status_code == 409


def test_fulfill_after_cancel_is_409(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    rid = _file(client, VIEWER, viewer_h)
    assert client.post("/api/stock-requests/%d/cancel" % rid,
                       auth=VIEWER, headers=viewer_h).status_code == 200
    r = client.post("/api/stock-requests/%d/fulfill" % rid,
                    auth=ADMIN, headers=_lock_headers(client, admin_h))
    assert r.status_code == 409, r.text
    assert _part_qty() == 10


def test_cancel_after_fulfill_is_409(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    rid = _file(client, VIEWER, viewer_h)
    assert client.post("/api/stock-requests/%d/fulfill" % rid,
                       auth=ADMIN, headers=_lock_headers(client, admin_h)).status_code == 200
    r = client.post("/api/stock-requests/%d/cancel" % rid,
                    auth=VIEWER, headers=viewer_h)
    assert r.status_code == 409, r.text
    assert _part_qty() == 8


def test_fulfill_after_reject_is_409_and_edit_after_fulfill_is_409(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    rid = _file(client, VIEWER, viewer_h)
    admin_lock = _lock_headers(client, admin_h)
    assert client.post("/api/stock-requests/%d/reject" % rid,
                       auth=ADMIN, headers=admin_lock).status_code == 200
    r = client.post("/api/stock-requests/%d/fulfill" % rid,
                    auth=ADMIN, headers=admin_lock)
    assert r.status_code == 409, r.text
    rid2 = _file(client, VIEWER, viewer_h)
    assert client.post("/api/stock-requests/%d/fulfill" % rid2,
                       auth=ADMIN, headers=admin_lock).status_code == 200
    r2 = client.patch("/api/stock-requests/%d" % rid2, auth=VIEWER,
                      headers=viewer_h,
                      json={"qty": 3, "projectId": "", "note": "دیر شد"})
    assert r2.status_code == 409, r2.text
    assert _part_qty() == 8


def test_fulfill_deleted_part_is_404_and_reject_still_works(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    rid = _file(client, VIEWER, viewer_h)
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [p for p in data["parts"] if p.get("id") != PART["id"]]
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    admin_lock = _lock_headers(client, admin_h)
    r = client.post("/api/stock-requests/%d/fulfill" % rid,
                    auth=ADMIN, headers=admin_lock)
    assert r.status_code == 404, r.text
    mine = client.get("/api/stock-requests/mine", auth=VIEWER, headers=viewer_h)
    assert mine.status_code == 200
    assert any(x["id"] == rid and x["status"] == "pending"
               for x in mine.json()["rows"])
    ok = client.post("/api/stock-requests/%d/reject" % rid,
                     auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text
    assert ok.json()["row"]["status"] == "rejected"


def test_zero_stock_request_can_be_filed_but_not_fulfilled(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h, qty=0)
    viewer_h = _session(client, VIEWER)
    rid = _file(client, VIEWER, viewer_h, qty=1)
    r = client.post("/api/stock-requests/%d/fulfill" % rid,
                    auth=ADMIN, headers=_lock_headers(client, admin_h))
    assert r.status_code == 409, r.text
    assert _part_qty() == 0
