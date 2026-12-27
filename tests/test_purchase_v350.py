"""v3.5.0 Stage D — Purchase Management (مدیریت خرید), admin-only.

New ``purchase_orders`` table + admin-only endpoints:

* GET    /api/purchase-orders                     (admin)
* POST   /api/purchase-orders                     (admin + edit lock)
* PATCH  /api/purchase-orders/{id}               (admin + edit lock, ordered only)
* POST   /api/purchase-orders/{id}/complete      (admin + edit lock)
* POST   /api/purchase-orders/{id}/cancel        (admin + edit lock)
* POST   /api/supply-requests/{id}/cancel-purchase (admin + edit lock)

State machine: requested (supply row ``added_to_purchase`` / computed
shortage row in the tab) -> ordered (pending) -> completed / canceled.
Creating an order moves the supply row out of the Stage C queue
(status ``added_to_purchase`` -> ``ordered``); completing it adds the
received quantity to warehouse stock (same ``in`` log shape as a manual
stock-in) and moves the supply row to ``completed`` — visible to the
requester in GET /api/stock-requests/mine and nowhere else as a
notification. Canceling an order (or a queued supply request) moves the
supply row to ``canceled``.

Runs against the hermetic DB from conftest.py; production inventory.db
is never opened.
"""
import json
import os
import shutil
import sqlite3
import tempfile

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
AMIR = ("v350d_amir", "amir1234")   # editor (can_edit, non-admin)
ALI = ("v350d_ali", "ali1234")     # preview-only, the requester
OTHER = ("v350d_other", "other1234")  # preview-only, never files anything

PART_OUT = {"id": "part-v350d-out", "name": "قطعه v350d تمام‌شده",
            "stockCode": "V350D-OUT", "qty": 0, "unit": "عدد", "value": "",
            "attrs": {}}
PART_IN = {"id": "part-v350d-in", "name": "قطعه v350d موجود",
           "stockCode": "V350D-IN", "qty": 5, "unit": "عدد", "value": "",
           "attrs": {}}
PROJECT = {"id": "prj-v350d", "name": "پروژه v350d"}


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
            db.query(main.PurchaseOrder).delete(synchronize_session=False)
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
                        "projectId": project_id, "note": "v350d"})


def _queue_supply(client, admin_h, ali_h, qty=3):
    """File a supply request as ali and move it to the purchase list.

    Returns the supply request id.
    """
    r = _file_supply(client, ali_h, ALI, qty=qty)
    assert r.status_code == 200, r.text
    rid = r.json()["row"]["id"]
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/stock-requests/%d/add-to-purchase" % rid,
                    auth=ADMIN, headers=locked)
    assert r.status_code == 200, r.text
    return rid


def _order_body(**over):
    body = {"sourceKind": "supply", "link": "https://example.com/shop/item-1",
            "price": 12500, "orderDate": "2026-12-06T10:30",
            "orderCode": "PO-20261206-1030", "qtyOrdered": 3}
    body.update(over)
    return body


def _part_qty(part_id):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        main._merge_state_collections(db, data)
        part = next(p for p in data["parts"] if p["id"] == part_id)
        return part["qty"], data


# ---------- admin-only visibility ----------

def test_endpoints_forbidden_for_non_admin(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    amir_h = _session(client, AMIR)
    ali_h = _session(client, ALI)
    rid = _queue_supply(client, admin_h, ali_h)
    locked_admin = _lock_headers(client, admin_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked_admin,
                    json=_order_body(supplyRequestId=rid))
    assert r.status_code == 200, r.text
    po_id = r.json()["row"]["id"]
    cases = [
        ("GET", "/api/purchase-orders", None),
        ("POST", "/api/purchase-orders",
         _order_body(supplyRequestId=rid)),
        ("PATCH", "/api/purchase-orders/%d" % po_id, {"price": 1}),
        ("POST", "/api/purchase-orders/%d/complete" % po_id, {}),
        ("POST", "/api/purchase-orders/%d/cancel" % po_id, {}),
        ("POST", "/api/supply-requests/%d/cancel-purchase" % rid, None),
    ]
    for method, url, payload in cases:
        for creds, headers in ((AMIR, amir_h), (ALI, ali_h)):
            # No edit lock: the admin check runs before the lock check,
            # so a non-admin is 403 with or without a lock — and the
            # admin already holds the lock here anyway.
            kw = dict(auth=creds, headers=headers)
            if payload is not None:
                kw["json"] = payload
            got = getattr(client, method.lower())(url, **kw)
            assert got.status_code == 403, (method, url, creds, got.text)


def test_list_empty_for_admin(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.get("/api/purchase-orders", auth=ADMIN, headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json()["rows"] == []


# ---------- order pop-up validation ----------

@pytest.mark.parametrize("over, why", [
    ({"price": -1}, "negative price"),
    ({"price": "abc"}, "non-numeric price"),
    ({"price": None}, "missing price"),
    ({"orderDate": "not-a-date"}, "garbage date"),
    ({"orderDate": ""}, "empty date"),
    ({"orderCode": ""}, "empty order code"),
    ({"orderCode": "   "}, "blank order code"),
    ({"link": "example.com/item"}, "link without scheme"),
    ({"link": "ftp://example.com/item"}, "non-http link"),
    ({"qtyOrdered": 0}, "zero quantity"),
    ({"qtyOrdered": -2}, "negative quantity"),
])
def test_create_validation_refused(client, over, why):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    rid = _queue_supply(client, admin_h, ali_h)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid, **over))
    assert r.status_code == 400, (why, r.text)
    assert r.json().get("detail"), r.text


def test_create_unknown_supply_and_wrong_state_refused(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=999999))
    assert r.status_code == 404, r.text
    # A pending (not yet queued) supply request cannot be ordered either.
    ali_h = _session(client, ALI)
    r = _file_supply(client, ali_h, ALI)
    assert r.status_code == 200, r.text
    rid = r.json()["row"]["id"]
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid))
    assert r.status_code == 409, r.text


def test_create_requires_edit_lock(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    rid = _queue_supply(client, admin_h, ali_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=admin_h,
                    json=_order_body(supplyRequestId=rid))
    assert r.status_code == 409, r.text


# ---------- supply flow: queue -> ordered -> completed ----------

def test_supply_order_leaves_queue_and_completes(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    other_h = _session(client, OTHER)
    rid = _queue_supply(client, admin_h, ali_h, qty=3)
    q = client.get("/api/supply-requests/queue", auth=ADMIN, headers=admin_h)
    assert [row["id"] for row in q.json()["rows"]] == [rid]

    locked = _lock_headers(client, admin_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid))
    assert r.status_code == 200, r.text
    po = r.json()["row"]
    assert po["status"] == "ordered"
    assert po["orderedBy"] == "admin"
    assert po["supplyRequestId"] == rid
    assert po["requester"] == ALI[0]
    assert po["partCode"] == PART_OUT["stockCode"]
    po_id = po["id"]

    # The supply row left the Stage C queue by definition.
    q = client.get("/api/supply-requests/queue", auth=ADMIN, headers=admin_h)
    assert q.json()["rows"] == []
    # ... and shows as ordered in the requester's own list.
    mine = client.get("/api/stock-requests/mine", auth=ALI, headers=ali_h)
    row = next(x for x in mine.json()["rows"] if x["id"] == rid)
    assert row["status"] == "ordered"
    # Nobody else's own list contains it.
    mine_other = client.get("/api/stock-requests/mine", auth=OTHER,
                            headers=other_h)
    assert all(x["id"] != rid for x in mine_other.json()["rows"])

    # Pending list shows the order; the main purchase list must not
    # show the same item twice (it left the queue above).
    lst = client.get("/api/purchase-orders", auth=ADMIN, headers=admin_h)
    assert [x["id"] for x in lst.json()["rows"]] == [po_id]
    assert lst.json()["rows"][0]["status"] == "ordered"

    # Ordering the same queued row twice is refused.
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid,
                                     orderCode="PO-OTHER"))
    assert r.status_code == 409, r.text

    # Complete: stock + history, supply row completed, arrival visible
    # only to the requester.
    before, _ = _part_qty(PART_OUT["id"])
    assert before == 0
    r = client.post("/api/purchase-orders/%d/complete" % po_id,
                    auth=ADMIN, headers=locked, json={"receivedQty": 3})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "completed"
    assert r.json()["part"]["qty"] == 3
    after, data = _part_qty(PART_OUT["id"])
    assert after == 3
    with main.SessionLocal() as db:
        ins = [e for e in main._warehouse_log_payloads(db)
               if e.get("action") == "in" and e.get("partId") == PART_OUT["id"]]
    assert ins, "no stock-in history entry recorded"
    assert ins[-1].get("qty") == 3
    assert "PO-20261206-1030" in (ins[-1].get("details") or "")

    mine = client.get("/api/stock-requests/mine", auth=ALI, headers=ali_h)
    row = next(x for x in mine.json()["rows"] if x["id"] == rid)
    assert row["status"] == "completed"
    assert row.get("completedBy") == "admin"
    # The live feed must not leak the arrival to anyone else: the other
    # preview user and the editor see no supply row at all.
    for creds, headers in ((OTHER, other_h),
                           (AMIR, _session(client, AMIR))):
        feed = client.get("/api/stock-requests/new?after=0", auth=creds,
                          headers=headers)
        assert feed.status_code == 200, feed.text
        assert all(x["id"] != rid for x in feed.json()["rows"]), creds
    mine_other = client.get("/api/stock-requests/mine", auth=OTHER,
                            headers=other_h)
    assert all(x["id"] != rid for x in mine_other.json()["rows"])

    # Terminal states refuse further transitions.
    r = client.post("/api/purchase-orders/%d/complete" % po_id,
                    auth=ADMIN, headers=locked, json={"receivedQty": 1})
    assert r.status_code == 409, r.text
    r = client.post("/api/purchase-orders/%d/cancel" % po_id,
                    auth=ADMIN, headers=locked, json={})
    assert r.status_code == 409, r.text


def test_complete_defaults_to_ordered_qty(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    rid = _queue_supply(client, admin_h, ali_h, qty=2)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid, qtyOrdered=2))
    po_id = r.json()["row"]["id"]
    r = client.post("/api/purchase-orders/%d/complete" % po_id,
                    auth=ADMIN, headers=locked, json={})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["qtyReceived"] == 2
    qty, _ = _part_qty(PART_OUT["id"])
    assert qty == 2


# ---------- shortage flow (no supply row) ----------

def test_shortage_order_and_edit_before_completion(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    locked = _lock_headers(client, admin_h)
    body = _order_body(sourceKind="shortage", partId=PART_IN["id"],
                       qtyOrdered=4, orderCode="PO-SHORT-1")
    body.pop("supplyRequestId", None)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=body)
    assert r.status_code == 200, r.text
    po = r.json()["row"]
    assert po["status"] == "ordered"
    assert po["sourceKind"] == "shortage"
    assert po["supplyRequestId"] is None
    assert po["partName"] == PART_IN["name"]
    po_id = po["id"]

    # Editable before completion (link / price / date / code / qty).
    r = client.patch("/api/purchase-orders/%d" % po_id, auth=ADMIN,
                     headers=locked,
                     json={"price": 999, "link": "https://shop.example/x",
                           "orderCode": "PO-SHORT-1B", "qtyOrdered": 5})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["price"] == 999
    assert r.json()["row"]["qtyOrdered"] == 5
    # Bad edit values are refused, good values survive.
    r = client.patch("/api/purchase-orders/%d" % po_id, auth=ADMIN,
                     headers=locked, json={"price": -5})
    assert r.status_code == 400, r.text
    r = client.patch("/api/purchase-orders/%d" % po_id, auth=ADMIN,
                     headers=locked, json={"orderCode": ""})
    assert r.status_code == 400, r.text
    lst = client.get("/api/purchase-orders", auth=ADMIN, headers=admin_h)
    assert lst.json()["rows"][0]["price"] == 999

    # Complete with the edited quantity.
    r = client.post("/api/purchase-orders/%d/complete" % po_id,
                    auth=ADMIN, headers=locked, json={"receivedQty": 5})
    assert r.status_code == 200, r.text
    qty, _ = _part_qty(PART_IN["id"])
    assert qty == 5 + 5
    # A completed order can no longer be edited.
    r = client.patch("/api/purchase-orders/%d" % po_id, auth=ADMIN,
                     headers=locked, json={"price": 1})
    assert r.status_code == 409, r.text


def test_shortage_order_unknown_part_refused(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    locked = _lock_headers(client, admin_h)
    body = _order_body(sourceKind="shortage", partId="no-such-part",
                       qtyOrdered=1)
    body.pop("supplyRequestId", None)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=body)
    assert r.status_code == 404, r.text


# ---------- cancellation paths ----------

def test_cancel_order_cancels_supply_row(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    rid = _queue_supply(client, admin_h, ali_h, qty=3)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid))
    po_id = r.json()["row"]["id"]
    r = client.post("/api/purchase-orders/%d/cancel" % po_id,
                    auth=ADMIN, headers=locked, json={})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "canceled"
    assert r.json()["row"]["canceledBy"] == "admin"
    qty, _ = _part_qty(PART_OUT["id"])
    assert qty == 0, "cancel must not touch stock"
    mine = client.get("/api/stock-requests/mine", auth=ALI, headers=ali_h)
    row = next(x for x in mine.json()["rows"] if x["id"] == rid)
    assert row["status"] == "canceled"
    # Completing a canceled order is refused.
    r = client.post("/api/purchase-orders/%d/complete" % po_id,
                    auth=ADMIN, headers=locked, json={"receivedQty": 1})
    assert r.status_code == 409, r.text


def test_cancel_queued_supply_from_purchase_tab(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    rid = _queue_supply(client, admin_h, ali_h, qty=3)
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/supply-requests/%d/cancel-purchase" % rid,
                    auth=ADMIN, headers=locked, json={})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "canceled"
    q = client.get("/api/supply-requests/queue", auth=ADMIN, headers=admin_h)
    assert q.json()["rows"] == []
    mine = client.get("/api/stock-requests/mine", auth=ALI, headers=ali_h)
    row = next(x for x in mine.json()["rows"] if x["id"] == rid)
    assert row["status"] == "canceled"
    # Second cancel is refused; ordering a canceled row is refused.
    r = client.post("/api/supply-requests/%d/cancel-purchase" % rid,
                    auth=ADMIN, headers=locked, json={})
    assert r.status_code == 409, r.text
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid))
    assert r.status_code == 409, r.text


def test_cancel_purchase_wrong_state_refused(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    # Still pending (never queued): the tab's cancel is for queued rows.
    r = _file_supply(client, ali_h, ALI)
    rid = r.json()["row"]["id"]
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/supply-requests/%d/cancel-purchase" % rid,
                    auth=ADMIN, headers=locked, json={})
    assert r.status_code == 409, r.text


# ---------- pending reservations are fulfilled on arrival ----------

def test_complete_fulfils_pending_reservation(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    rid = _queue_supply(client, admin_h, ali_h, qty=4)
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data.setdefault("reservations", []).append(
            {"id": "rsv-v350d-1", "prjId": PROJECT["id"],
             "partId": PART_OUT["id"], "qty": 2, "purpose": "test",
             "prodCode": "", "createdAt": "2026-12-06T00:00:00Z",
             "status": "pending"})
        row.data = json.dumps(data)
        db.commit()
    locked = _lock_headers(client, admin_h)
    r = client.post("/api/purchase-orders", auth=ADMIN, headers=locked,
                    json=_order_body(supplyRequestId=rid, qtyOrdered=4))
    po_id = r.json()["row"]["id"]
    r = client.post("/api/purchase-orders/%d/complete" % po_id,
                    auth=ADMIN, headers=locked, json={"receivedQty": 4})
    assert r.status_code == 200, r.text
    _, data = _part_qty(PART_OUT["id"])
    rsv = next(x for x in data["reservations"] if x["id"] == "rsv-v350d-1")
    assert rsv["status"] == "active", rsv


# ---------- migration on a copy of the snapshot DB ----------

def test_migration_creates_table_on_snapshot_copy():
    src = os.path.join(os.path.dirname(__file__), "..", "app", "inventory.db")
    if not os.path.exists(src):
        pytest.skip("developer snapshot DB missing (app/inventory.db)")
    tmp = tempfile.mkdtemp(prefix="inventory-v350d-mig-")
    try:
        copy = os.path.join(tmp, "inventory.db")
        shutil.copyfile(src, copy)
        con = sqlite3.connect(copy)
        try:
            # The working snapshot may already be migrated; go back to the
            # pre-3.5.0 shape this test is about.
            for (name,) in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name LIKE 'purchase%'").fetchall():
                con.execute('DROP TABLE IF EXISTS "%s"' % name)
            con.commit()
            before = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            assert "purchase_orders" not in before
            # Point the migration at the copy only.
            from sqlalchemy import create_engine
            from sqlalchemy.orm import sessionmaker
            engine = create_engine(
                "sqlite:///" + copy.replace("\\", "/"),
                connect_args={"check_same_thread": False})
            old_engine, old_session = main.engine, main.SessionLocal
            main.engine = engine
            main.SessionLocal = sessionmaker(
                autocommit=False, autoflush=False, bind=engine)
            try:
                main.migrate_database()
                main.migrate_database()  # idempotent re-run
            finally:
                main.engine, main.SessionLocal = old_engine, old_session
                engine.dispose()
        finally:
            con.close()
        con = sqlite3.connect(copy)
        try:
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            assert "purchase_orders" in tables
            cols = {r[1] for r in con.execute(
                "PRAGMA table_info(purchase_orders)")}
            for needed in ("id", "source_kind", "supply_request_id",
                           "part_id", "qty_ordered", "qty_received",
                           "status", "link", "price", "order_date",
                           "order_code", "ordered_by", "completed_by"):
                assert needed in cols, needed
            req_cols = {r[1] for r in con.execute(
                "PRAGMA table_info(stock_requests)")}
            assert "completed_by" in req_cols
            assert "completed_at" in req_cols
            # The snapshot part count is untouched by the migration.
            n = con.execute("SELECT COUNT(*) FROM app_state").fetchone()[0]
            assert n == 1
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
