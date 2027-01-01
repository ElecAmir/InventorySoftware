# -*- coding: utf-8 -*-
"""v3.8.37 «سفارشات من» — new-order popup backend + frontend contracts.

Batch create (existing + unregistered), permissions, validation,
idempotency, approval chain, queue/PO copy, receive-time resolution
(link existing / register new, exact qty, no double count), edit
resetting the chain, backup specs, and the rename/KPI/popup/similar/
eye frontend contracts. Hermetic DB from conftest.py.
"""
import base64
import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
ADMIN = ("admin", "admin123")
ALI = ("v3837_ali", "ali12345")        # preview-only requester
SUP = ("v3837_sup", "sup12345")        # approver (preview-only)
IO = ("v3837_io", "io123456")          # stock_io user
PART = {"id": "part-v3837-eca", "name": "خازن ECA", "stockCode": "ECA-1",
        "qty": 10, "unit": "عدد", "value": "470uF",
        "partNumber": "ECA-2AHG471", "attrs": {"سازنده": "Panasonic"},
        "palletId": "pal-v3837", "locationId": None}
PALLET = {"id": "pal-v3837", "name": "پالت تست 3837"}
PROJECT = {"id": "prj-v3837", "name": "پروژه 3837"}


def _basic(creds):
    return {"Authorization": "Basic " + base64.b64encode(
        ("%s:%s" % creds).encode()).decode()}


def _login(c, creds):
    device = "dev-" + uuid.uuid4().hex[:8]
    tab = "tab-" + uuid.uuid4().hex[:8]
    r = c.post("/api/login", headers={**_basic(creds),
                                      "X-Device-Id": device,
                                      "X-Tab-Id": tab, "X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"],
            "X-Device-Id": device, "X-Tab-Id": tab}


def _lock(c, headers):
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


@pytest.fixture()
def env():
    with TestClient(main.app) as c:
        admin_h = _login(c, ADMIN)
        for creds, perms, approver in (
                (SUP, {"read_only": True}, None),
                (ALI, {"read_only": True}, SUP[0]),
                (IO, {"stock_io": True}, None)):
            body = {"username": creds[0], "password": creds[1],
                    "permissions": perms}
            if approver:
                body["approver"] = approver
            r = c.post("/api/users", headers=admin_h, json=body)
            assert r.status_code in (200, 409), r.text
            if approver:
                c.patch("/api/users/" + creds[0], headers=admin_h,
                        json={"approver": approver})
        with main.SessionLocal() as db:
            db.query(main.StockRequest).filter(
                main.StockRequest.requester.in_(
                    (ALI[0], SUP[0], IO[0]))).delete(
                        synchronize_session=False)
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.requester.in_(
                    (ALI[0], SUP[0], IO[0]))).delete(
                        synchronize_session=False)
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            data = json.loads(row.data)
            data["parts"] = [p for p in data.get("parts", [])
                             if p.get("id") != PART["id"]
                             and not str(p.get("id", "")).startswith(
                                 "part-v3837-new")]
            data["parts"].append(dict(PART))
            data["pallets"] = [p for p in data.get("pallets", [])
                               if p.get("id") != PALLET["id"]]
            data["pallets"].append(dict(PALLET))
            data["projects"] = [p for p in data.get("projects", [])
                                if p.get("id") != PROJECT["id"]]
            data["projects"].append(dict(PROJECT))
            data["reservations"] = [
                r for r in data.get("reservations", [])
                if r.get("partId") != PART["id"]]
            row.data = json.dumps(data)
            row.version = (row.version or 0) + 1
            db.commit()
        yield c, admin_h


def _order(c, headers, items, op=None):
    return c.post("/api/my-orders", headers=headers,
                  json={"opId": op or uuid.uuid4().hex, "items": items})


def _unreg(**kw):
    base = {"kind": "unregistered", "name": "آی‌سی جدید XYZ",
            "mpn": "XYZ-123", "manufacturer": "Acme", "value": "SOIC-8",
            "unit": "عدد", "link": "https://example.com/xyz",
            "similarAck": True, "qty": 4, "projectId": PROJECT["id"],
            "note": "برای برد جدید"}
    base.update(kw)
    return base


def _approve_and_queue(c, admin_h, rid):
    sup_h = _login(c, SUP)
    r = c.post("/api/approvals/%d/approve" % rid, headers=sup_h,
               json={"opId": uuid.uuid4().hex, "note": "ok"})
    assert r.status_code == 200, r.text
    ah = _lock(c, _login(c, ADMIN))
    r = c.post("/api/stock-requests/%d/add-to-purchase" % rid, headers=ah,
               json={"opId": uuid.uuid4().hex})
    assert r.status_code == 200, r.text
    return ah


def _make_po(c, ah, rid, qty=4):
    r = c.post("/api/purchase-orders", headers=ah, json={
        "opId": uuid.uuid4().hex, "sourceKind": "supply",
        "supplyRequestId": rid, "qtyOrdered": qty, "price": 4000,
        "orderDate": "2026-12-20T10:00", "orderCode": "PO-3837-%d" % rid,
        "supplier": "فروشگاه تست"})
    assert r.status_code == 200, r.text
    return r.json()["row"]


def _part_qty(part_id):
    with main.SessionLocal() as db:
        _st, data = main._load_state_payload(db)
    part = next((p for p in data["parts"] if p.get("id") == part_id), None)
    return part


# ---------- create ----------

def test_batch_mixed_existing_and_unregistered(env):
    c, _admin_h = env
    ali_h = _login(c, ALI)
    r = _order(c, ali_h, [
        {"kind": "existing", "partId": PART["id"], "qty": 2.5,
         "projectId": PROJECT["id"]},
        _unreg()])
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    assert len(rows) == 2
    ex, un = rows
    # Existing part may be ordered ahead of need (stock figures shown).
    assert ex["partId"] == PART["id"] and ex["qty"] == 2.5
    assert ex["stockQty"] == 10 and ex["availableQty"] == 10
    assert ex["isUnregistered"] is False
    assert ex["status"] == "awaiting_approval"
    assert ex["currentApprover"] == SUP[0]
    assert un["isUnregistered"] is True and un["partId"] == ""
    assert un["partCode"] == "" and un["itemMpn"] == "XYZ-123"
    assert un["itemManufacturer"] == "Acme"
    assert un["itemValue"] == "SOIC-8"
    assert un["itemLink"] == "https://example.com/xyz"
    assert un["similarAck"] == "1"
    assert un["orderSource"] == "my_orders"


def test_permissions_admin_and_stock_io_refused(env):
    c, admin_h = env
    r = _order(c, admin_h, [_unreg()])
    assert r.status_code == 403, r.text
    io_h = _login(c, IO)
    r = _order(c, io_h, [_unreg()])
    assert r.status_code == 403, r.text


def test_validation(env):
    c, _admin_h = env
    ali_h = _login(c, ALI)
    assert _order(c, ali_h, []).status_code == 400
    assert _order(c, ali_h, [_unreg()] * 51).status_code == 400
    for bad in (0, -1, "x", None, 1000001, "NaN"):
        r = _order(c, ali_h, [_unreg(qty=bad)])
        assert r.status_code == 400, (bad, r.text)
    assert _order(c, ali_h, [_unreg(name="  ")]).status_code == 400
    assert _order(c, ali_h, [_unreg(name="x" * 201)]).status_code == 400
    assert _order(c, ali_h, [_unreg(link="javascript:alert(1)")]).status_code == 400
    assert _order(c, ali_h, [_unreg(link="ftp://x")]).status_code == 400
    assert _order(c, ali_h, [{"kind": "existing", "partId": "deleted-part",
                              "qty": 1}]).status_code == 404
    assert _order(c, ali_h, [_unreg(projectId="nope")]).status_code == 404
    # Nothing was created by the failed batches.
    with main.SessionLocal() as db:
        n = db.query(main.StockRequest).filter(
            main.StockRequest.requester == ALI[0]).count()
    assert n == 0


def test_xss_name_stored_raw_and_escaped_in_frontend(env):
    c, _admin_h = env
    ali_h = _login(c, ALI)
    payload = "<script>alert(1)</script>"
    r = _order(c, ali_h, [_unreg(name=payload)])
    assert r.status_code == 200, r.text
    assert r.json()["rows"][0]["partName"] == payload  # raw in JSON
    # Every render path escapes it (contract).
    assert "esc(r.partName)" in INDEX
    assert "esc(it.name)" in INDEX
    assert "safeHttpLink" in INDEX


def test_idempotent_double_submit(env):
    c, _admin_h = env
    ali_h = _login(c, ALI)
    op = uuid.uuid4().hex
    r1 = _order(c, ali_h, [_unreg()], op=op)
    r2 = _order(c, ali_h, [_unreg()], op=op)
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["ids"] == r2.json()["ids"]
    with main.SessionLocal() as db:
        n = db.query(main.StockRequest).filter(
            main.StockRequest.requester == ALI[0]).count()
    assert n == 1


def test_duplicate_existing_merged(env):
    c, _admin_h = env
    ali_h = _login(c, ALI)
    r = _order(c, ali_h, [
        {"kind": "existing", "partId": PART["id"], "qty": 2},
        {"kind": "existing", "partId": PART["id"], "qty": 3}])
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 1
    assert r.json()["rows"][0]["qty"] == 5


# ---------- lifecycle ----------

def test_approval_queue_po_copies_item_fields(env):
    c, admin_h = env
    ali_h = _login(c, ALI)
    rid = _order(c, ali_h, [_unreg()]).json()["ids"][0]
    # Supervisor inbox sees the unregistered row.
    sup_h = _login(c, SUP)
    rows = c.get("/api/approvals/pending", headers=sup_h).json()["rows"]
    mine = [r for r in rows if r["id"] == rid]
    assert mine and mine[0]["isUnregistered"] is True
    ah = _approve_and_queue(c, admin_h, rid)
    queue = c.get("/api/supply-requests/queue",
                  headers=ah).json()["rows"]
    q = [r for r in queue if r["id"] == rid]
    assert q and q[0]["itemMpn"] == "XYZ-123"
    po = _make_po(c, ah, rid)
    assert po["isUnregistered"] is True and po["partId"] == ""
    assert po["itemMpn"] == "XYZ-123"
    assert po["link"] == "https://example.com/xyz"
    # ordered_by_part must not crash / must skip the '' part.
    agg = c.get("/api/purchase-orders?aggregate=ordered_by_part",
                headers=ah)
    assert agg.status_code == 200, agg.text
    assert "" not in agg.json()["orderedByPart"]
    # Search finds it by MPN / ثبت‌نشده.
    found = c.get("/api/purchase-orders?q=XYZ-123",
                  headers=ah).json()["rows"]
    assert any(r["id"] == po["id"] for r in found)


def test_receive_unresolved_refused(env):
    c, admin_h = env
    ali_h = _login(c, ALI)
    rid = _order(c, ali_h, [_unreg()]).json()["ids"][0]
    ah = _approve_and_queue(c, admin_h, rid)
    po = _make_po(c, ah, rid)
    r = c.post("/api/purchase-orders/%d/complete" % po["id"], headers=ah,
               json={"opId": uuid.uuid4().hex, "receivedQty": 4})
    assert r.status_code == 400, r.text
    assert "ثبت‌نشده" in r.json()["detail"]


def test_receive_register_new_exact_qty_no_double(env):
    c, admin_h = env
    ali_h = _login(c, ALI)
    rid = _order(c, ali_h, [_unreg()]).json()["ids"][0]
    ah = _approve_and_queue(c, admin_h, rid)
    po = _make_po(c, ah, rid)
    # Duplicate stock code + missing pallet are refused.
    r = c.post("/api/purchase-orders/%d/complete" % po["id"], headers=ah,
               json={"opId": uuid.uuid4().hex, "receivedQty": 1,
                     "resolve": {"mode": "register", "stockCode": "ECA-1",
                                 "palletId": PALLET["id"]}})
    assert r.status_code == 400, r.text
    r = c.post("/api/purchase-orders/%d/complete" % po["id"], headers=ah,
               json={"opId": uuid.uuid4().hex, "receivedQty": 1,
                     "resolve": {"mode": "register",
                                 "stockCode": "XYZ-1"}})
    assert r.status_code == 400, r.text
    # Partial receive registers the part at qty=0 then adds exactly 1.
    r = c.post("/api/purchase-orders/%d/complete" % po["id"], headers=ah,
               json={"opId": uuid.uuid4().hex, "receivedQty": 1,
                     "partial": True,
                     "resolve": {"mode": "register", "stockCode": "XYZ-1",
                                 "palletId": PALLET["id"]}})
    assert r.status_code == 200, r.text
    assert r.json()["partial"] is True
    new_id = r.json()["row"]["partId"]
    assert new_id and r.json()["row"]["partCode"] == "XYZ-1"
    part = _part_qty(new_id)
    assert part["qty"] == 1 and part["partNumber"] == "XYZ-123"
    assert part["palletId"] == PALLET["id"]
    # Supply row backfilled.
    with main.SessionLocal() as db:
        sr = db.query(main.StockRequest).filter(
            main.StockRequest.id == rid).first()
        assert sr.part_id == new_id and sr.part_code == "XYZ-1"
    # Remaining receive is normal, no second registration.
    r = c.post("/api/purchase-orders/%d/complete" % po["id"], headers=ah,
               json={"opId": uuid.uuid4().hex, "receivedQty": 3})
    assert r.status_code == 200, r.text
    assert _part_qty(new_id)["qty"] == 4


def test_receive_link_existing(env):
    c, admin_h = env
    ali_h = _login(c, ALI)
    rid = _order(c, ali_h, [_unreg(name="خازن مشابه", mpn="ECA-2AHG471",
                                 qty=2)]).json()["ids"][0]
    ah = _approve_and_queue(c, admin_h, rid)
    po = _make_po(c, ah, rid, qty=2)
    before = _part_qty(PART["id"])["qty"]
    r = c.post("/api/purchase-orders/%d/complete" % po["id"], headers=ah,
               json={"opId": uuid.uuid4().hex, "receivedQty": 2,
                     "resolve": {"mode": "link", "partId": PART["id"]}})
    assert r.status_code == 200, r.text
    assert _part_qty(PART["id"])["qty"] == before + 2
    with main.SessionLocal() as db:
        sr = db.query(main.StockRequest).filter(
            main.StockRequest.id == rid).first()
        assert sr.part_id == PART["id"]


def test_edit_unregistered_resets_chain(env):
    c, admin_h = env
    ali_h = _login(c, ALI)
    rid = _order(c, ali_h, [_unreg()]).json()["ids"][0]
    sup_h = _login(c, SUP)
    r = c.post("/api/approvals/%d/approve" % rid, headers=sup_h,
               json={"opId": uuid.uuid4().hex})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "pending"
    # Material edit by owner sends it back to the supervisor.
    r = c.patch("/api/stock-requests/%d" % rid, headers=ali_h, json={
        "opId": uuid.uuid4().hex, "qty": 6, "projectId": PROJECT["id"],
        "note": "", "name": "آی‌سی جدید XYZ ویرایش‌شده", "mpn": "XYZ-124",
        "manufacturer": "Acme", "value": "SOIC-8", "unit": "عدد",
        "link": "https://example.com/xyz2"})
    assert r.status_code == 200, r.text
    row = r.json()["row"]
    assert row["status"] == "awaiting_approval"
    assert row["currentApprover"] == SUP[0]
    assert row["itemMpn"] == "XYZ-124" and row["qty"] == 6
    assert [h.get("action") for h in row["approvalHistory"]] == ["approved", "reset"]  # v3.8.42: preserved, not erased


def test_backup_specs_include_new_columns():
    specs = {name: cols for name, _m, cols in main._SERVER_TABLE_SPECS}
    for table in ("stock_requests", "purchase_orders"):
        for col in ("is_unregistered", "item_mpn", "item_manufacturer",
                    "item_value", "item_link", "similar_ack",
                    "order_source"):
            assert col in specs[table], (table, col)


def test_export_contracts():
    for needle in ("'ثبت‌نشده','نام قطعه','کد انبار','پارت نامبر','سازنده'",
                   "r.itemMpn", "it.itemMpn", "it.isUnregistered?'بله':'خیر'"):
        assert needle in INDEX, needle


# ---------- frontend contracts ----------

def test_frontend_rename_kpi_popup():
    assert "📦 سفارشات من</button>" in INDEX
    assert "پیگیری سفارشات" not in INDEX
    assert "ثبت سفارش جدید برای اقلام موجود و ثبت‌نشده" in INDEX
    assert "openMyOrderPopup()" in INDEX
    assert "➕ سفارش جدید" in INDEX
    assert "اقلام موجود یا ثبت‌نشده در انبار" in INDEX
    assert "درخواست‌های فعال من" in INDEX
    assert "تاریخچه درخواست‌های من" in INDEX
    # popup mechanics
    for needle in ("در انبار هست", "در انبار نیست", "myOrdPreview",
                   "انتخاب این قطعه", "همین است، انتخاب کن",
                   "بررسی کردم، قطعه دیگری است", "پارت نامبر یکسان",
                   "نام مشابه", "parseSearchQuery", "partScore",
                   "partThumbHTML", "/api/my-orders",
                   "purRecResolveHTML", "ثبت قطعه جدید",
                   "اتصال به قطعه موجود"):
        assert needle in INDEX, needle
    assert '<span class="app-ver">3.8.42</span>' in INDEX
