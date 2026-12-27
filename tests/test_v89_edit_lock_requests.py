"""v89 regression tests: stock-request actions respect the edit lock.

A user with edit access must HOLD the edit lock (be in edit mode) to
approve/fulfil, reject, cancel someone else's request, or edit their own
request when they have edit access. The lock check is the existing
owned_lock() — HTTP 409, same as PUT /api/state.

Carve-out (approved rule binds "a user with edit access"): a preview-only
requester cancelling/editing their OWN request needs no lock — they cannot
hold one (acquiring requires edit permission) — and filing a request never
needs one.

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened.
"""
import json

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("v89_viewer", "viewer123")        # preview-only
EDITOR = ("v89_editor", "editor123")        # non-admin, can_edit=True
EDITOR2 = ("v89_editor2", "editor123")      # second editor (the "other" lock holder)
PART = {"id": "part-v89-lock", "name": "قطعه قفل ویرایش", "stockCode": "V89-1",
        "qty": 40, "unit": "عدد", "value": "", "attrs": {}}
LOCK_DETAIL = "Edit session expired or not owned"


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None
    names = (VIEWER[0], EDITOR[0], EDITOR2[0])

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
            time_row = db.query(main.ServerTime).filter(main.ServerTime.id == 1).first()
            if time_row is not None:
                time_row.clock_ok = True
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
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _lock(c, headers):
    """Acquire the edit lock; return headers carrying the caller's token."""
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


def _unlock(c, locked_headers):
    r = c.delete("/api/lock/edit", headers=locked_headers)
    assert r.status_code == 200, r.text


def _setup(client, admin_h):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [p for p in data.get("parts", []) if p.get("id") != PART["id"]] + [dict(PART)]
        data.setdefault("projects", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    for creds, can_edit in ((VIEWER, False), (EDITOR, True), (EDITOR2, True)):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1],
                              "can_edit": can_edit})
        assert r.status_code in (200, 409), r.text


def _file(client, creds, headers, qty=2):
    r = client.post("/api/stock-requests", auth=creds, headers=headers,
                    json={"partId": PART["id"], "qty": qty, "projectId": "",
                          "note": "v89"})
    assert r.status_code == 200, r.text
    return r.json()["row"]["id"]


def _part_qty():
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        return next(p["qty"] for p in data["parts"] if p["id"] == PART["id"])


def _assert_lock_error(resp):
    assert resp.status_code == 409, resp.text
    assert LOCK_DETAIL in (resp.json().get("detail") or ""), resp.text


# ==== fulfil (approve + deduct stock) ====

def test_fulfill_needs_callers_own_lock(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    rid = _file(client, VIEWER, viewer_h)

    # No lock at all -> 409, stock untouched, request still pending.
    _assert_lock_error(client.post("/api/stock-requests/%d/fulfill" % rid,
                                   auth=ADMIN, headers=admin_h))
    assert _part_qty() == 40

    # With the caller's own lock -> works, stock deducted.
    admin_lock = _lock(client, admin_h)
    ok = client.post("/api/stock-requests/%d/fulfill" % rid,
                     auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text
    assert ok.json()["part"]["qty"] == 38
    assert _part_qty() == 38


def test_fulfill_lock_held_by_another_user_is_409(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    editor_h = _session(client, EDITOR)
    rid = _file(client, VIEWER, viewer_h)

    # Another reviewer holds the lock: no token -> 409, bogus token -> 409.
    editor_lock = _lock(client, editor_h)
    _assert_lock_error(client.post("/api/stock-requests/%d/fulfill" % rid,
                                   auth=ADMIN, headers=admin_h))
    _assert_lock_error(client.post(
        "/api/stock-requests/%d/fulfill" % rid, auth=ADMIN,
        headers={**admin_h, "X-Edit-Token": "bogus-token"}))
    assert _part_qty() == 40

    # Once the other lock is released the admin's own lock works.
    _unlock(client, editor_lock)
    admin_lock = _lock(client, admin_h)
    ok = client.post("/api/stock-requests/%d/fulfill" % rid,
                     auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text
    assert ok.json()["part"]["qty"] == 38


# ==== reject ====

def test_reject_needs_callers_own_lock(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    editor_h = _session(client, EDITOR)
    rid = _file(client, VIEWER, viewer_h)

    _assert_lock_error(client.post("/api/stock-requests/%d/reject" % rid,
                                   auth=ADMIN, headers=admin_h))
    editor_lock = _lock(client, editor_h)
    _assert_lock_error(client.post("/api/stock-requests/%d/reject" % rid,
                                   auth=ADMIN, headers=admin_h))
    _unlock(client, editor_lock)

    admin_lock = _lock(client, admin_h)
    ok = client.post("/api/stock-requests/%d/reject" % rid,
                     auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text
    assert ok.json()["row"]["status"] == "rejected"


# ==== cancel ====

def test_reviewer_cancel_needs_callers_own_lock_but_owner_cancel_does_not(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    editor_h = _session(client, EDITOR)
    editor2_h = _session(client, EDITOR2)

    # A reviewer cancelling someone else's request without a lock -> 409.
    rid = _file(client, VIEWER, viewer_h)
    _assert_lock_error(client.post("/api/stock-requests/%d/cancel" % rid,
                                   auth=EDITOR, headers=editor_h))
    # Lock held by another reviewer -> 409 as well.
    editor2_lock = _lock(client, editor2_h)
    _assert_lock_error(client.post("/api/stock-requests/%d/cancel" % rid,
                                   auth=EDITOR, headers=editor_h))
    _unlock(client, editor2_lock)
    # With the caller's own lock -> works.
    editor_lock = _lock(client, editor_h)
    ok = client.post("/api/stock-requests/%d/cancel" % rid,
                     auth=EDITOR, headers=editor_lock)
    assert ok.status_code == 200, ok.text
    assert ok.json()["row"]["status"] == "canceled"
    _unlock(client, editor_lock)

    # The requester cancelling their OWN request needs no lock at all:
    # a preview-only user cannot hold one.
    rid2 = _file(client, VIEWER, viewer_h)
    own = client.post("/api/stock-requests/%d/cancel" % rid2,
                      auth=VIEWER, headers=viewer_h)
    assert own.status_code == 200, own.text
    assert own.json()["row"]["status"] == "canceled"


# ==== edit (PATCH) ====

def test_edit_by_editor_needs_own_lock_but_preview_owner_edit_does_not(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    editor_h = _session(client, EDITOR)
    editor2_h = _session(client, EDITOR2)

    # An editor editing their own request without a lock -> 409.
    rid = _file(client, EDITOR, editor_h)
    _assert_lock_error(client.patch(
        "/api/stock-requests/%d" % rid, auth=EDITOR, headers=editor_h,
        json={"qty": 5, "projectId": "", "note": "v89"}))
    # Lock held by another editor -> 409.
    editor2_lock = _lock(client, editor2_h)
    _assert_lock_error(client.patch(
        "/api/stock-requests/%d" % rid, auth=EDITOR, headers=editor_h,
        json={"qty": 5, "projectId": "", "note": "v89"}))
    _unlock(client, editor2_lock)
    # With the caller's own lock -> works.
    editor_lock = _lock(client, editor_h)
    ok = client.patch("/api/stock-requests/%d" % rid, auth=EDITOR,
                      headers=editor_lock,
                      json={"qty": 5, "projectId": "", "note": "v89"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["row"]["qty"] == 5
    _unlock(client, editor_lock)

    # A preview-only requester editing their own request needs no lock.
    rid2 = _file(client, VIEWER, viewer_h)
    own = client.patch("/api/stock-requests/%d" % rid2, auth=VIEWER,
                       headers=viewer_h,
                       json={"qty": 3, "projectId": "", "note": "v89"})
    assert own.status_code == 200, own.text
    assert own.json()["row"]["qty"] == 3


# ==== filing stays lock-free ====

def test_preview_user_filing_needs_no_lock(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    r = client.post("/api/stock-requests", auth=VIEWER, headers=viewer_h,
                    json={"partId": PART["id"], "qty": 1, "projectId": "",
                          "note": "v89"})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "pending"
