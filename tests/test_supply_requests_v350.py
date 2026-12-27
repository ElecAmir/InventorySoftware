"""v3.5.0 Stage C — supply requests (درخواست تامین) for preview-only users.

A preview-only user opening a part page with ZERO available stock sees
«درخواست تامین» instead of «درخواست کسر قطعه». The request is filed
through POST /api/supply-requests and is notified ONLY to the admin:
the live feed (GET /api/stock-requests/new) and the review desk
(GET /api/stock-requests) expose supply rows to the admin alone — editors
see only deduction rows there, and preview users see supply rows only via
their own list (GET /api/stock-requests/mine). The admin moves a pending
supply request to the purchase list with POST
/api/stock-requests/{id}/add-to-purchase (status ``added_to_purchase``),
which is the Stage D handoff: Stage D reads supply rows in that status
from GET /api/supply-requests/queue (admin-only).

Storage: supply requests extend ``stock_requests`` with a ``kind`` column
('deduct' | 'supply', default 'deduct'); no new table. Existing deduction
behaviour is pinned by the v72/v89 suites and must keep passing.

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened.
"""
import json
import os

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
AMIR = ("v350_amir", "amir1234")   # editor (can_edit, non-admin)
ALI = ("v350_ali", "ali1234")     # preview-only, the requester
OTHER = ("v350_other", "other1234")  # preview-only, never files anything

PART_OUT = {"id": "part-v350-out", "name": "قطعه v350 تمام‌شده",
            "stockCode": "V350-OUT", "qty": 0, "unit": "عدد", "value": "",
            "attrs": {}}
PART_IN = {"id": "part-v350-in", "name": "قطعه v350 موجود",
           "stockCode": "V350-IN", "qty": 5, "unit": "عدد", "value": "",
           "attrs": {}}
PROJECT = {"id": "prj-v350", "name": "پروژه v350"}


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None
    names = (AMIR[0], ALI[0], OTHER[0])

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
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _lock_headers(c, headers):
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


def _setup(client, admin_h):
    for creds, can_edit in ((AMIR, True), (ALI, False), (OTHER, False)):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1],
                              "can_edit": can_edit})
        assert r.status_code in (200, 409), r.text
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        parts = [p for p in data.get("parts", [])
                 if p.get("id") not in (PART_OUT["id"], PART_IN["id"])]
        parts += [dict(PART_OUT), dict(PART_IN)]
        data["parts"] = parts
        projects = [p for p in data.get("projects", [])
                    if p.get("id") != PROJECT["id"]]
        projects.append(dict(PROJECT))
        data["projects"] = projects
        data.setdefault("reservations", [])
        data.setdefault("logs", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()


def _file_supply(c, headers, creds, part_id=PART_OUT["id"], qty=3,
                project_id=PROJECT["id"]):
    return c.post("/api/supply-requests", auth=creds, headers=headers,
                  json={"partId": part_id, "qty": qty,
                        "projectId": project_id, "note": "v350"})


def _file_deduct(c, headers, creds, qty=1):
    return c.post("/api/stock-requests", auth=creds, headers=headers,
                  json={"partId": PART_IN["id"], "qty": qty, "projectId": "",
                        "note": "v350-deduct"})


# ---------- creation ----------

def test_preview_files_supply_for_out_of_stock_part(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    r = _file_supply(client, ali_h, ALI)
    assert r.status_code == 200, r.text
    row = r.json()["row"]
    assert row["kind"] == "supply"
    assert row["status"] == "pending"
    assert row["partId"] == PART_OUT["id"]
    assert row["qty"] == 3
    assert row["projectId"] == PROJECT["id"]
    assert row["projectName"] == PROJECT["name"]
    assert row["requester"] == ALI[0]


def test_supply_for_part_with_stock_is_refused(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    r = _file_supply(client, ali_h, ALI, part_id=PART_IN["id"])
    assert r.status_code == 400, r.text
    assert "موجود" in r.json()["detail"]


def test_supply_for_reserved_to_zero_part_is_allowed(client):
    # Available = on-hand − reservations: 5 on hand, 5 reserved ⇒ 0
    # available, so a supply request must be allowed even though qty > 0.
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data.setdefault("reservations", []).append(
            {"partId": PART_IN["id"], "prjId": PROJECT["id"], "qty": 5,
             "status": "active"})
        row.data = json.dumps(data)
        db.commit()
    ali_h = _session(client, ALI)
    r = _file_supply(client, ali_h, ALI, part_id=PART_IN["id"])
    assert r.status_code == 200, r.text
    assert r.json()["row"]["kind"] == "supply"


def test_supply_invalid_qty_and_project_refused(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    for bad_qty in (0, -2, "x", None):
        r = _file_supply(client, ali_h, ALI, qty=bad_qty)
        assert r.status_code == 400, (bad_qty, r.text)
        assert "تعداد" in r.json()["detail"]
    r = _file_supply(client, ali_h, ALI, project_id="no-such-project")
    assert r.status_code == 404, r.text
    r = _file_supply(client, ali_h, ALI, part_id="no-such-part")
    assert r.status_code == 404, r.text


def test_admin_and_editor_cannot_file_supply(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = _file_supply(client, admin_h, ADMIN)
    assert r.status_code == 403, r.text
    amir_h = _session(client, AMIR)
    r = _file_supply(client, amir_h, AMIR)
    assert r.status_code == 403, r.text


def test_supply_request_does_not_touch_stock(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    r = _file_supply(client, ali_h, ALI)
    assert r.status_code == 200, r.text
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        part = next(p for p in data["parts"] if p["id"] == PART_OUT["id"])
        assert part["qty"] == 0


# ---------- notification scoping: feed + desk are admin-only for supply ----------

def _seed_both(client, admin_h):
    """One pending supply (ALI, out-of-stock part) + one pending deduction
    (ALI, in-stock part). Returns (supply_id, deduct_id)."""
    ali_h = _session(client, ALI)
    s = _file_supply(client, ali_h, ALI)
    assert s.status_code == 200, s.text
    d = _file_deduct(client, ali_h, ALI)
    assert d.status_code == 200, d.text
    return s.json()["row"]["id"], d.json()["row"]["id"]


def test_feed_supply_visible_only_to_admin(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, deduct_id = _seed_both(client, admin_h)
    amir_h = _session(client, AMIR)
    ali_h = _session(client, ALI)
    other_h = _session(client, OTHER)

    feed = client.get("/api/stock-requests/new?after=0", auth=ADMIN,
                      headers=admin_h)
    assert feed.status_code == 200, feed.text
    # Membership (not exact-set): other test files share this DB and
    # leave their own pending rows behind.
    got = {row["id"] for row in feed.json()["rows"]}
    assert supply_id in got and deduct_id in got

    feed = client.get("/api/stock-requests/new?after=0", auth=AMIR,
                      headers=amir_h)
    got = {row["id"] for row in feed.json()["rows"]}
    assert deduct_id in got and supply_id not in got

    # The requester themself gets no supply notification from the feed —
    # only their own deduction row; the supply row is in /mine instead.
    feed = client.get("/api/stock-requests/new?after=0", auth=ALI,
                      headers=ali_h)
    got = {row["id"] for row in feed.json()["rows"]}
    assert deduct_id in got and supply_id not in got

    feed = client.get("/api/stock-requests/new?after=0", auth=OTHER,
                      headers=other_h)
    got = {row["id"] for row in feed.json()["rows"]}
    assert supply_id not in got and deduct_id not in got


def test_desk_supply_visible_only_to_admin(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, deduct_id = _seed_both(client, admin_h)
    amir_h = _session(client, AMIR)
    ali_h = _session(client, ALI)
    other_h = _session(client, OTHER)

    desk = client.get("/api/stock-requests", auth=ADMIN, headers=admin_h)
    got = {row["id"] for row in desk.json()["rows"]}
    assert supply_id in got and deduct_id in got

    desk = client.get("/api/stock-requests", auth=AMIR, headers=amir_h)
    got = {row["id"] for row in desk.json()["rows"]}
    assert deduct_id in got and supply_id not in got

    desk = client.get("/api/stock-requests", auth=ALI, headers=ali_h)
    got = {row["id"] for row in desk.json()["rows"]}
    assert deduct_id in got and supply_id not in got

    desk = client.get("/api/stock-requests", auth=OTHER, headers=other_h)
    got = {row["id"] for row in desk.json()["rows"]}
    assert supply_id not in got and deduct_id not in got


def test_mine_shows_own_supply_but_not_others(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, deduct_id = _seed_both(client, admin_h)
    ali_h = _session(client, ALI)
    other_h = _session(client, OTHER)

    mine = client.get("/api/stock-requests/mine", auth=ALI, headers=ali_h)
    assert mine.status_code == 200, mine.text
    got = {row["id"]: row for row in mine.json()["rows"]}
    assert set(got) == {supply_id, deduct_id}
    assert got[supply_id]["kind"] == "supply"
    assert got[supply_id]["status"] == "pending"
    assert got[deduct_id]["kind"] == "deduct"

    mine = client.get("/api/stock-requests/mine", auth=OTHER, headers=other_h)
    assert mine.json()["rows"] == []
    assert mine.json()["active"] == 0


# ---------- admin actions ----------

def test_add_to_purchase_handoff(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, _ = _seed_both(client, admin_h)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 200, r.text
    row = r.json()["row"]
    assert row["kind"] == "supply"
    assert row["status"] == "added_to_purchase"
    # Stage D handoff: the queue endpoint exposes exactly this row.
    q = client.get("/api/supply-requests/queue", auth=ADMIN, headers=admin_h)
    assert q.status_code == 200, q.text
    assert [row["id"] for row in q.json()["rows"]] == [supply_id]
    assert q.json()["rows"][0]["status"] == "added_to_purchase"
    # It left the pending desk/feed, but the requester still sees the
    # new status in their own list.
    ali_h = _session(client, ALI)
    mine = client.get("/api/stock-requests/mine", auth=ALI, headers=ali_h)
    got = {row["id"]: row for row in mine.json()["rows"]}
    assert got[supply_id]["status"] == "added_to_purchase"
    desk = client.get("/api/stock-requests", auth=ADMIN, headers=admin_h)
    assert supply_id not in {row["id"] for row in desk.json()["rows"]}
    # Stock untouched: adding to the purchase list is not a deduction.
    with main.SessionLocal() as db:
        state = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(state.data)
        part = next(p for p in data["parts"] if p["id"] == PART_OUT["id"])
        assert part["qty"] == 0


def test_add_to_purchase_requires_admin_and_lock(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, _ = _seed_both(client, admin_h)
    amir_h = _session(client, AMIR)
    ali_h = _session(client, ALI)
    # Editor (even with an edit lock) and preview user: 403.
    locked_amir = _lock_headers(client, amir_h)
    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=AMIR, headers=locked_amir)
    assert r.status_code == 403, r.text
    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=ALI, headers=ali_h)
    assert r.status_code == 403, r.text
    # Admin without the edit lock: 409 (v89 reviewer-decision rule).
    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=ADMIN, headers=admin_h)
    assert r.status_code == 409, r.text
    # Still pending after the refused attempts.
    with main.SessionLocal() as db:
        row = db.query(main.StockRequest).filter(
            main.StockRequest.id == supply_id).first()
        assert row.status == "pending"


def test_add_to_purchase_terminal_states(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, deduct_id = _seed_both(client, admin_h)
    locked = _lock_headers(client, admin_h)
    # A deduction request is not a supply request.
    r = client.post("/api/stock-requests/%d/add-to-purchase" % deduct_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 409, r.text
    # Twice on the same supply request: the second is a 409.
    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 200, r.text
    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 409, r.text
    r = client.post("/api/stock-requests/%d/add-to-purchase" % 999999,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 404, r.text


def test_queue_endpoint_is_admin_only(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, _ = _seed_both(client, admin_h)
    amir_h = _session(client, AMIR)
    ali_h = _session(client, ALI)
    for creds, headers in ((AMIR, amir_h), (ALI, ali_h)):
        r = client.get("/api/supply-requests/queue", auth=creds,
                       headers=headers)
        assert r.status_code == 403, (creds, r.text)


def test_admin_cancels_supply_and_requester_sees_it(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, _ = _seed_both(client, admin_h)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/stock-requests/%d/cancel" % supply_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "canceled"
    assert r.json()["row"]["kind"] == "supply"
    ali_h = _session(client, ALI)
    mine = client.get("/api/stock-requests/mine", auth=ALI, headers=ali_h)
    got = {row["id"]: row for row in mine.json()["rows"]}
    assert got[supply_id]["status"] == "canceled"
    # A canceled supply request can no longer move to the purchase list.
    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 409, r.text


def test_requester_cancels_own_supply(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, _ = _seed_both(client, admin_h)
    ali_h = _session(client, ALI)
    r = client.post("/api/stock-requests/%d/cancel" % supply_id,
                    auth=ALI, headers=ali_h)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "canceled"


def test_fulfill_and_reject_refuse_supply_requests(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, _ = _seed_both(client, admin_h)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/stock-requests/%d/fulfill" % supply_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 409, r.text
    r = client.post("/api/stock-requests/%d/reject" % supply_id,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 409, r.text
    with main.SessionLocal() as db:
        row = db.query(main.StockRequest).filter(
            main.StockRequest.id == supply_id).first()
        assert row.status == "pending"


def test_owner_can_edit_supply_without_stock_check(client):
    # Editing a supply request must not apply the deduction rule
    # (qty <= available): the part is out of stock by definition.
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    supply_id, _ = _seed_both(client, admin_h)
    ali_h = _session(client, ALI)
    r = client.patch("/api/stock-requests/%d" % supply_id, auth=ALI,
                     headers=ali_h,
                     json={"qty": 7, "projectId": "", "note": "بیشتر"})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["qty"] == 7
    assert r.json()["row"]["projectName"] == "بدون پروژه هدف"


# ---------- frontend: button swap + supply form exist ----------

def test_frontend_supply_button_and_form():
    path = os.path.join(os.path.dirname(__file__), "..", "app", "frontend",
                        "index.html")
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    assert "درخواست تامین" in html
    assert "openSupplyRequest" in html
    # The part page swaps the button only for preview-only users and only
    # when nothing is available; editors/admin keep the old behaviour.
    assert "availableOf(p)===0" in html
    assert "API_AUTH.canEdit" in html
    # The supply form posts to the new endpoint and never applies the
    # deduction stock check.
    assert "/api/supply-requests" in html
    assert "add-to-purchase" in html
    assert "اضافه به لیست خرید" in html
