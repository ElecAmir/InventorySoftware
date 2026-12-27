"""v3.8.6 — fixes for the 2026-12-18 review leftovers.

* Double-receive guards (already fixed in 3.7.0) get regression tests:
  over-receive and edit-below-received are refused.
* Cancel after a partial receive closes the order short instead of
  pretending nothing arrived: PO + supply row become 'completed',
  received stock stays, vendor spend keeps only the received share.
* Price semantics: purchase_orders.price is the ROW TOTAL everywhere;
  receiving sets the part's UNIT price (total / qty ordered) instead
  of overwriting it with the total (~qty× inflation).
* Vendor discovery is an explicit POST /api/vendors/sync; the vendor
  GET endpoints no longer write.
* Analytics queue-purchase dedups against any open supply row for the
  part, reports skipped items, caps qty, and a fully-deduped no-op
  does not bump the state version.
* Dead purchase_orders.current_approver / approval_history removed
  from the model (approval lives on StockRequest).

Runs against the hermetic DB from conftest.py.
"""
import base64
import json
import uuid

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")


def _basic(creds):
    tok = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {tok}"}


def _login(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=creds[0]).delete(
            synchronize_session=False)
        db.query(main.Lock).filter_by(user=creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", headers=_basic(creds))
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _lock(c, headers):
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        with main.SessionLocal() as db:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap = (row.data, row.version) if row else None
            max_po = (db.query(main.PurchaseOrder.id)
                      .order_by(main.PurchaseOrder.id.desc()).first() or (0,))[0] or 0
            max_req = (db.query(main.StockRequest.id)
                       .order_by(main.StockRequest.id.desc()).first() or (0,))[0] or 0
            vendor_ids = {v.id for v in db.query(main.Vendor.id).all()}
        yield c
        with main.SessionLocal() as db:
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.id > max_po).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(
                main.StockRequest.id > max_req).delete(synchronize_session=False)
            db.query(main.Vendor).filter(
                ~main.Vendor.id.in_(vendor_ids or {0})).delete(
                synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            if snap is not None:
                row = db.query(main.AppState).filter(main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()


def _seed_part(pid, qty=0, price=1000, source=""):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [p for p in data.get("parts", []) if p.get("id") != pid]
        data["parts"].append({
            "id": pid, "name": "قطعه تست 386", "stockCode": "T386-" + pid[-6:],
            "qty": qty, "unit": "عدد", "value": "", "price": price,
            "source": source, "attrs": {}})
        data.setdefault("logs", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()


def _part(pid):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
    return next(p for p in data["parts"] if p.get("id") == pid)


def _order(client, locked, pid, qty=10, price=100000, supplier="", sfx=""):
    body = {"sourceKind": "shortage", "partId": pid, "qtyOrdered": qty,
            "qtyNeeded": qty, "price": price, "supplier": supplier,
            "link": "", "orderDate": "2026-12-20T10:00",
            "orderCode": f"PO386-{sfx}"}
    r = client.post("/api/purchase-orders", headers=locked, json=body)
    assert r.status_code == 200, r.text
    return r.json()["row"]["id"]


def test_double_receive_sequence_refused(client):
    sfx = uuid.uuid4().hex[:6]
    pid = f"pt-386a-{sfx}"
    _seed_part(pid)
    locked = _lock(client, _login(client, ADMIN))
    po_id = _order(client, locked, pid, qty=10, sfx=sfx)
    r = client.post(f"/api/purchase-orders/{po_id}/complete",
                    headers=locked, json={"receivedQty": 5, "partial": True})
    assert r.status_code == 200, r.text
    # Edit qtyOrdered below the received amount is refused.
    r = client.patch(f"/api/purchase-orders/{po_id}", headers=locked,
                     json={"qtyOrdered": 4})
    assert r.status_code == 400, r.text
    # Edit down to exactly the received amount, then empty complete:
    # remaining is 0, so it must not add another 5.
    r = client.patch(f"/api/purchase-orders/{po_id}", headers=locked,
                     json={"qtyOrdered": 5})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/purchase-orders/{po_id}/complete",
                    headers=locked, json={})
    assert r.status_code == 400, r.text
    assert _part(pid)["qty"] == 5
    # Over-receive beyond remaining is refused too.
    po2 = _order(client, locked, pid, qty=10, sfx=sfx + "b")
    r = client.post(f"/api/purchase-orders/{po2}/complete",
                    headers=locked, json={"receivedQty": 11})
    assert r.status_code == 400, r.text
    assert _part(pid)["qty"] == 5


def test_cancel_after_partial_closes_short(client):
    sfx = uuid.uuid4().hex[:6]
    pid = f"pt-386b-{sfx}"
    supplier = f"فروشنده تست {sfx}"
    _seed_part(pid)
    admin_h = _login(client, ADMIN)
    locked = _lock(client, admin_h)
    # Supply row linked to the order (as the purchase tab creates it).
    with main.SessionLocal() as db:
        sr = main.StockRequest(
            part_id=pid, part_code="T386", part_name="قطعه تست 386",
            unit="عدد", qty=10, project_id="", project_name="پروژه تست",
            note="", requester="admin", status="added_to_purchase",
            kind="supply", approved_by="admin", approval_history="[]")
        db.add(sr)
        db.commit()
        rid = sr.id
    r = client.post("/api/purchase-orders", headers=locked, json={
        "sourceKind": "supply", "supplyRequestId": rid, "qtyOrdered": 10,
        "price": 100000, "supplier": supplier, "link": "",
        "orderDate": "2026-12-20T10:00", "orderCode": f"PO386-{sfx}"})
    assert r.status_code == 200, r.text
    po_id = r.json()["row"]["id"]
    r = client.post(f"/api/purchase-orders/{po_id}/complete",
                    headers=locked, json={"receivedQty": 4, "partial": True})
    assert r.status_code == 200, r.text
    assert _part(pid)["qty"] == 4
    # Unit price = row total / qty ordered, not the total itself.
    assert _part(pid)["price"] == 10000
    # Cancel the remainder: closes short, stock stays, supply completed.
    r = client.post(f"/api/purchase-orders/{po_id}/cancel",
                    headers=locked, json={})
    assert r.status_code == 200, r.text
    assert r.json()["partial"] is True
    assert r.json()["row"]["status"] == "completed"
    assert _part(pid)["qty"] == 4
    with main.SessionLocal() as db:
        sr = db.query(main.StockRequest).filter(
            main.StockRequest.id == rid).first()
        assert sr.status == "completed"
    # Vendor spend keeps only the received share: 4/10 of 100000.
    r = client.get("/api/vendors", headers=admin_h)
    assert r.status_code == 200, r.text
    row = next(v for v in r.json()["rows"] if v["name"] == supplier)
    assert row["totalSpend"] == 40000
    assert row["completedOrders"] == 1
    # Purchase summary completedTotal is proportional too.
    r = client.get("/api/purchase-orders?summary=1", headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json()["summary"]["completedTotal"] >= 40000


def test_cancel_without_receive_still_cancels(client):
    sfx = uuid.uuid4().hex[:6]
    pid = f"pt-386c-{sfx}"
    _seed_part(pid)
    locked = _lock(client, _login(client, ADMIN))
    po_id = _order(client, locked, pid, qty=10, sfx=sfx)
    r = client.post(f"/api/purchase-orders/{po_id}/cancel",
                    headers=locked, json={})
    assert r.status_code == 200, r.text
    assert r.json()["partial"] is False
    assert r.json()["row"]["status"] == "canceled"
    assert _part(pid)["qty"] == 0


def test_vendor_get_is_read_only_sync_is_explicit(client):
    sfx = uuid.uuid4().hex[:6]
    pid = f"pt-386d-{sfx}"
    supplier = f"فروشنده کشف {sfx}"
    _seed_part(pid, source=supplier)
    admin_h = _login(client, ADMIN)
    # GET must not create the vendor.
    r = client.get("/api/vendors", headers=admin_h)
    assert r.status_code == 200, r.text
    assert all(v["name"] != supplier for v in r.json()["rows"])
    with main.SessionLocal() as db:
        assert db.query(main.Vendor).filter(
            main.Vendor.name == supplier).first() is None
    # Explicit sync discovers it; then GET lists it.
    r = client.post("/api/vendors/sync", headers=admin_h, json={})
    assert r.status_code == 200, r.text
    assert r.json()["created"] >= 1
    r = client.get("/api/vendors", headers=admin_h)
    assert any(v["name"] == supplier for v in r.json()["rows"])
    # Second sync is a no-op.
    r = client.post("/api/vendors/sync", headers=admin_h, json={})
    assert r.json()["created"] == 0


def test_queue_purchase_dedup_skipped_and_noop_version(client):
    sfx = uuid.uuid4().hex[:6]
    pid = f"pt-386e-{sfx}"
    pid2 = f"pt-386f-{sfx}"
    _seed_part(pid)
    _seed_part(pid2)
    locked = _lock(client, _login(client, ADMIN))
    # A real user supply row already open for pid (not a smart row).
    with main.SessionLocal() as db:
        db.add(main.StockRequest(
            part_id=pid, part_code="T386", part_name="قطعه تست 386",
            unit="عدد", qty=3, project_id="", project_name="پروژه کاربر",
            note="", requester="someone", status="added_to_purchase",
            kind="supply", approved_by="admin", approval_history="[]"))
        db.commit()
        ver_before = db.query(main.AppState).filter(
            main.AppState.id == 1).first().version
    # Queueing pid again is deduped and reported; no version bump.
    r = client.post("/api/analytics/queue-purchase", headers=locked,
                    json={"items": [{"partId": pid, "qty": 5}]})
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 0
    assert r.json()["skipped"] == 1
    with main.SessionLocal() as db:
        ver_after = db.query(main.AppState).filter(
            main.AppState.id == 1).first().version
    assert ver_after == ver_before
    # A fresh part queues normally; re-queueing it dedups.
    r = client.post("/api/analytics/queue-purchase", headers=locked,
                    json={"items": [{"partId": pid2, "qty": 5}]})
    assert r.json()["count"] == 1 and r.json()["skipped"] == 0
    r = client.post("/api/analytics/queue-purchase", headers=locked,
                    json={"items": [{"partId": pid2, "qty": 5}]})
    assert r.json()["count"] == 0 and r.json()["skipped"] == 1
    # Absurd qty is refused (fresh part, so dedup does not skip first).
    pid3 = f"pt-386g-{sfx}"
    _seed_part(pid3)
    r = client.post("/api/analytics/queue-purchase", headers=locked,
                    json={"items": [{"partId": pid3, "qty": 2000000}]})
    assert r.status_code == 400, r.text


def test_dead_po_approval_columns_removed():
    cols = set(main.PurchaseOrder.__table__.columns.keys())
    assert "current_approver" not in cols
    assert "approval_history" not in cols
    # The live StockRequest approval columns stay.
    req_cols = set(main.StockRequest.__table__.columns.keys())
    assert "current_approver" in req_cols
    assert "approval_history" in req_cols


def test_image_section_redesign_present():
    """v3.8.6 add-image redesign: stage + self-contained source panes,
    paste support, status banner, lightbox. String contract only —
    behaviour is covered by the browser smoke test."""
    from pathlib import Path
    html = (Path(__file__).parents[1] / "app" / "frontend"
            / "index.html").read_text(encoding="utf-8")
    for needle in ("img-card", "img-stage", "img-remove-chip",
                   "partImgSetStatus", "partImgLightbox",
                   "partImgCellClick", "img-drop-hint",
                   "addEventListener('paste'", "partimglink",
                   'id="mf-imgLink"', 'id="mf-imgLink2"'):
        assert needle in html, needle
