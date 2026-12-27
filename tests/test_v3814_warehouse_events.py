"""v3.8.14 warehouse-events overhaul.

Pins the corrected logging semantics: every warehouse activity is
recorded once with the right kind, actor, quantity/balance and status;
the red strikethrough only means cancelled/rejected or a genuine
before-value; and the Excel export is a real .xlsx of the current
filtered view, verified cell by cell against /api/logs.
"""

import base64
import io
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")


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
            max_log = (db.query(main.WarehouseLog.id)
                       .order_by(main.WarehouseLog.id.desc()).first() or (0,))[0] or 0
            max_req = (db.query(main.StockRequest.id)
                       .order_by(main.StockRequest.id.desc()).first() or (0,))[0] or 0
            max_po = (db.query(main.PurchaseOrder.id)
                      .order_by(main.PurchaseOrder.id.desc()).first() or (0,))[0] or 0
            max_vendor = (db.query(main.Vendor.id)
                          .order_by(main.Vendor.id.desc()).first() or (0,))[0] or 0
            orig_users = {u.username for u in db.query(main.User.username).all()}
            st = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap = (st.data, st.version) if st else (None, None)
        yield c
        with main.SessionLocal() as db:
            db.query(main.WarehouseLog).filter(
                main.WarehouseLog.id > max_log).delete(synchronize_session=False)
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.id > max_po).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(
                main.StockRequest.id > max_req).delete(synchronize_session=False)
            db.query(main.Vendor).filter(
                main.Vendor.id > max_vendor).delete(synchronize_session=False)
            db.query(main.User).filter(
                ~main.User.username.in_(orig_users)).delete(
                    synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            st = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if st and snap[0] is not None:
                st.data, st.version = snap
            db.commit()
        main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)


# ---- unit: taxonomy / status / detail text --------------------------------

def test_legacy_rows_classify_under_new_kinds():
    assert main._log_kind({"actionType": "part_request",
                           "details": "سفارش خرید ثبت شد — کد سفارش: X"}) == "purchase_create"
    assert main._log_kind({"action": "in", "actionType": "part_request",
                           "details": "تکمیل خرید — کد سفارش: X"}) == "purchase_receive"
    assert main._log_kind({"actionType": "part_request",
                           "details": "درخواست تامین: کاربر Ali"}) == "supply_request"
    assert main._log_kind({"actionType": "prjGroup_add",
                           "entityType": "prjGroups"}) == "project_group"
    assert main._log_kind({"actionType": "vendor_merge"}) == "vendor_merge"
    assert main._log_kind({"actionType": "stocktake_out"}) == "stocktake_out"
    assert main._log_kind({"action": "delete",
                           "partName": "حذف گروه «A» (2 قطعه)"}) == "category"


def test_event_status_only_for_cancel_reject():
    assert main._log_event_status(
        {"details": "درخواست کسر: کاربر Ali درخواست خود را لغو کرد"}) == "cancelled"
    assert main._log_event_status(
        {"details": "رد سرپرست: کاربر admin درخواست را رد کرد"}) == "rejected"
    # A genuine before-value in an edit is not a cancellation.
    assert main._log_event_status(
        {"actionType": "part_edit", "details": "قیمت: 100 ← 120"}) == ""


def test_detail_text_drops_technical_and_identity():
    row = {"partName": "مقاومت", "details":
           "قطعه: مقاومت\nmouser: {\"price\":1}\nlastStocktakeAt: 2026-01-01\n"
           "قیمت: 100 ← 120",
           "changes": [{"label": "حد هشدار", "before": "", "after": "2"},
                       {"label": "یادداشت", "before": "قدیم", "after": ""}]}
    text = main._log_detail_text(row)
    assert "mouser:" not in text and "lastStocktakeAt" not in text
    assert "اطلاعات فنی Mouser" in text
    assert "حد هشدار: 2" in text
    assert "یادداشت: قدیم (حذف شد)" in text


def test_audit_ignores_mouser_cache_and_same_display():
    old = {"parts": [{"id": "x", "name": "A", "qty": 1, "price": None,
                      "mouser": {"price": 1}, "lastStocktakeAt": "t1"}],
           "projects": [], "prjGroups": [{"id": "g", "name": "گروه یک"}]}
    new = {"parts": [{"id": "x", "name": "A", "qty": 1.0, "price": "",
                      "mouser": {"price": 2}, "lastStocktakeAt": "t2"}],
           "projects": [{"id": "p", "name": "پروژه", "groupId": "g"}],
           "prjGroups": [{"id": "g", "name": "گروه یک"}]}
    events = main._inventory_audit_diff(old, new)
    actions = [a for a, _l, _d in events]
    assert "part_edit" not in actions
    detail = {a: d for a, _l, d in events}["project_add"]
    assert "گروه پروژه: گروه یک" in detail


def test_log_columns_carry_details_and_note_for_migration():
    # The v3.7.0 blob-log migration inserts these columns by name; when
    # details/note were missing from that insert, a pre-warehouse_logs
    # database (the bundled snapshot) migrated zero rows.
    cols = main._warehouse_log_columns(
        {"id": "x", "details": "جزئیات", "note": "یادداشت"})
    assert cols["details"] == "جزئیات"
    assert cols["note"] == "یادداشت"
    src = (Path(main.__file__).read_text(encoding="utf-8"))
    assert '"search_text", "details", "note", "payload"' in src


def test_audit_agg_orders_and_orphan_bom():
    old = {"projects": [], "prjItems": [], "aggOrders": []}
    new = {"projects": [],
           "prjItems": [{"id": "i1", "prjId": "gone", "partId": "x", "qty": 2}],
           "aggOrders": [{"id": "a1", "code": "AGG-1", "status": "wait",
                          "items": [{"prjId": "p", "qty": 1}]}]}
    actions = [a for a, _l, _d in main._inventory_audit_diff(old, new)]
    assert "project_bom" in actions
    assert "agg_order_add" in actions


# ---- scenario: every activity type end to end ------------------------------

def _put_state(c, admin_h, admin_lock, mutate):
    r = c.get("/api/state", headers=admin_h)
    data, ver = r.json(), r.headers["X-State-Version"]
    mutate(data)
    save = c.put("/api/state", headers={**admin_lock, "X-State-Version": ver},
                 json=data)
    assert save.status_code == 200, save.text
    return save


def _logs(c, headers, **params):
    r = c.get("/api/logs", headers=headers, params={"per_page": 500, **params})
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def test_warehouse_events_scenario_and_excel(client):
    sfx = uuid.uuid4().hex[:6]
    pa, pb, pc = f"ev-a-{sfx}", f"ev-b-{sfx}", f"ev-c-{sfx}"
    code_a, code_b, code_c = f"EVA-{sfx}", f"EVB-{sfx}", f"EVC-{sfx}"
    po_code = f"PO-{sfx}"
    viewer = (f"ev_{sfx}", "pw123456")

    admin_h = _login(client, ADMIN)
    rc = client.post("/api/users", headers=admin_h, json={
        "username": viewer[0], "password": viewer[1],
        "permissions": {"read_only": True}})
    assert rc.status_code == 200, rc.text
    viewer_h = _login(client, viewer)
    admin_lock = _lock(client, admin_h)

    def seed(data):
        data["projects"] = data.get("projects", []) + [
            {"id": f"prj-{sfx}", "name": f"پروژه {sfx}"}]
        data["parts"] = data.get("parts", []) + [
            {"id": pa, "name": f"قطعه الف {sfx}", "stockCode": code_a,
             "qty": 10, "unit": "عدد", "attrs": {}},
            {"id": pb, "name": f"قطعه ب {sfx}", "stockCode": code_b,
             "qty": 0, "unit": "عدد", "attrs": {}},
            {"id": pc, "name": f"قطعه ج {sfx}", "stockCode": code_c,
             "qty": 5, "unit": "عدد", "attrs": {}}]
    _put_state(client, admin_h, admin_lock, seed)

    # Manual stock in (+3, PO code) and out (-2) via state save + client log.
    def stock_in(data):
        part = next(p for p in data["parts"] if p["id"] == pa)
        part["qty"] = 13
        data["logsAppend"] = [{
            "id": f"in-{sfx}", "ts": "2026-12-24T10:00:00Z", "user": "x",
            "action": "in", "actionType": "part_in", "entityType": "parts",
            "entityId": pa, "partId": pa, "partName": part["name"],
            "stockCode": code_a, "qty": 3, "qtyBefore": 10, "qtyAfter": 13,
            "delta": 3, "source": f"فروشگاه {sfx}", "note": "",
            "purchaseOrderCode": po_code, "buyDate": "2026-12-20",
            "details": ""}]
    _put_state(client, admin_h, admin_lock, stock_in)

    def stock_out(data):
        part = next(p for p in data["parts"] if p["id"] == pa)
        part["qty"] = 11
        data["logsAppend"] = [{
            "id": f"out-{sfx}", "ts": "2026-12-24T11:00:00Z", "user": "x",
            "action": "out", "actionType": "part_out", "entityType": "parts",
            "entityId": pa, "partId": pa, "partName": part["name"],
            "stockCode": code_a, "qty": 2, "qtyBefore": 13, "qtyAfter": 11,
            "delta": -2, "project": f"پروژه {sfx}", "note": "", "details": ""}]
    _put_state(client, admin_h, admin_lock, stock_out)

    # Deduct request: creation is an event, fulfil carries the balance.
    sr = client.post("/api/stock-requests", headers=viewer_h,
                     json={"partId": pa, "qty": 2})
    assert sr.status_code == 200, sr.text
    rid = sr.json()["row"]["id"]
    ok = client.post(f"/api/stock-requests/{rid}/fulfill", headers=admin_lock)
    assert ok.status_code == 200, ok.text

    # Supply request -> purchase queue -> PO (new vendor) -> edit -> receive.
    sr2 = client.post("/api/supply-requests", headers=viewer_h,
                      json={"partId": pb, "qty": 4})
    assert sr2.status_code == 200, sr2.text
    rid2 = sr2.json()["row"]["id"]
    assert client.post(f"/api/stock-requests/{rid2}/add-to-purchase",
                       headers=admin_lock).status_code == 200
    po = client.post("/api/purchase-orders", headers=admin_lock, json={
        "sourceKind": "supply", "supplyRequestId": rid2, "qtyOrdered": 4,
        "price": 4000, "orderCode": po_code, "orderDate": "2026-12-24T09:00",
        "supplier": f"فروشنده {sfx}"})
    assert po.status_code == 200, po.text
    po_id = po.json()["row"]["id"]
    edit = client.patch(f"/api/purchase-orders/{po_id}", headers=admin_lock,
                        json={"qtyOrdered": 5, "price": 5000})
    assert edit.status_code == 200, edit.text
    recv = client.post(f"/api/purchase-orders/{po_id}/complete",
                       headers=admin_lock, json={"receivedQty": 5})
    assert recv.status_code == 200, recv.text

    # Second PO cancelled before any receive.
    po2 = client.post("/api/purchase-orders", headers=admin_lock, json={
        "sourceKind": "shortage", "partId": pc, "qtyOrdered": 3,
        "price": 900, "orderCode": f"CXL-{sfx}",
        "orderDate": "2026-12-24T09:30", "supplier": f"فروشنده {sfx}"})
    assert po2.status_code == 200, po2.text
    assert client.post(f"/api/purchase-orders/{po2.json()['row']['id']}/cancel",
                       headers=admin_lock, json={}).status_code == 200

    # Vendor create/edit/delete, substitute add/remove, image add/delete.
    v = client.post("/api/vendors", headers=admin_lock,
                    json={"name": f"فروشنده موقت {sfx}", "phone": "021"})
    assert v.status_code == 200, v.text
    vid = v.json()["vendor"]["id"]
    assert client.patch(f"/api/vendors/{vid}", headers=admin_lock,
                        json={"phone": "031"}).status_code == 200
    assert client.delete(f"/api/vendors/{vid}",
                         headers=admin_lock).status_code == 200
    assert client.post(f"/api/parts/{pa}/substitutes", headers=admin_h,
                       json={"substituteId": pb}).status_code == 200
    assert client.delete(f"/api/parts/{pa}/substitutes/{pb}",
                         headers=admin_h).status_code == 200
    up = client.post(f"/api/part-image/{pa}", headers=admin_h,
                     files={"file": ("x.png", PNG_1PX, "image/png")})
    assert up.status_code == 200, up.text
    assert client.delete(f"/api/part-image/{pa}",
                         headers=admin_h).status_code == 200

    # Stocktake: C 5 -> 7, A unchanged at 9.
    stk = client.post("/api/stocktake/commit", headers=admin_lock, json={
        "scopeLabel": f"تست {sfx}",
        "counts": [{"partId": pc, "countedQty": 7},
                   {"partId": pa, "countedQty": 9}]})
    assert stk.status_code == 200, stk.text

    # Direct qty patch A 9 -> 8, aggregate order add + cancel, delete part C.
    patch = client.patch(f"/api/parts/{pa}/qty", headers=admin_lock,
                         json={"delta": -1, "note": f"اصلاح {sfx}"})
    assert patch.status_code == 200, patch.text

    def agg_add(data):
        data["aggOrders"] = data.get("aggOrders", []) + [{
            "id": f"agg-{sfx}", "code": f"AGG-{sfx}", "status": "wait",
            "items": [{"prjId": f"prj-{sfx}", "qty": 1}], "logs": []}]
    _put_state(client, admin_h, admin_lock, agg_add)

    def agg_cancel(data):
        for a in data["aggOrders"]:
            if a["id"] == f"agg-{sfx}":
                a["status"] = "canc"
    _put_state(client, admin_h, admin_lock, agg_cancel)

    def delete_c(data):
        data["parts"] = [p for p in data["parts"] if p["id"] != pc]
    _put_state(client, admin_h, admin_lock, delete_c)

    rows = _logs(client, admin_h, q=sfx)
    kinds = [r["kind"] for r in rows]
    for expected in ("part_add", "part_in", "part_out", "part_request",
                     "supply_request", "purchase_create", "purchase_edit",
                     "purchase_receive", "purchase_cancel", "vendor_add",
                     "vendor_edit", "vendor_delete", "part_substitute",
                     "part_image", "stocktake_in", "agg_order_add",
                     "agg_order_cancel", "part_delete"):
        assert expected in kinds, (expected, kinds)

    by_kind = {}
    for r in rows:
        by_kind.setdefault(r["kind"], []).append(r)
    stock_in_row = by_kind["part_in"][0]
    assert (stock_in_row["qtyBefore"], stock_in_row["qtyAfter"],
            stock_in_row["delta"]) == (10, 13, 3)
    assert stock_in_row["purchaseOrderCode"] == po_code
    assert not any(c.get("label") in ("تعداد", "موجودی")
                   for c in stock_in_row.get("changes") or [])
    fulfil = [r for r in by_kind["part_request"]
              if r["action"] == "out"][0]
    assert (fulfil["qtyBefore"], fulfil["qtyAfter"]) == (11, 9)
    receive = by_kind["purchase_receive"][0]
    assert (receive["qtyBefore"], receive["qtyAfter"], receive["delta"]) == (0, 5, 5)
    assert receive["purchaseOrderCode"] == po_code
    assert receive["supplier"] == f"فروشنده {sfx}"
    po_edit = by_kind["purchase_edit"][0]
    assert {"label": "تعداد سفارش", "before": "4", "after": "5"} in po_edit["changes"]
    cancel = by_kind["purchase_cancel"][0]
    assert cancel["eventStatus"] == "cancelled"
    stocktake = by_kind["stocktake_in"][0]
    assert (stocktake["qtyBefore"], stocktake["qtyAfter"],
            stocktake["delta"]) == (5, 7, 2)
    deleted = by_kind["part_delete"][0]
    assert (deleted["qtyBefore"], deleted["qtyAfter"]) == (7, 0)
    assert deleted["stockCode"] == code_c

    # Filters: purchases family + search by PO code.
    purchases = _logs(client, admin_h, kind="purchases", q=po_code)
    assert {r["kind"] for r in purchases} <= {
        "purchase_create", "purchase_edit", "purchase_receive"}
    assert len(purchases) == 3

    # Excel: same view, verified cell by cell against the API rows.
    import openpyxl
    r = client.get("/api/logs/export.xlsx", headers=admin_h,
                   params={"kind": "purchases", "q": po_code, "tz_offset": 210})
    assert r.status_code == 200, r.text
    assert "spreadsheetml" in r.headers["content-type"]
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    ws = wb.active
    assert ws.sheet_view.rightToLeft is True
    headers = [c.value for c in ws[3]]
    assert headers == list(main._LOG_EXPORT_HEADERS)
    excel_rows = list(ws.iter_rows(min_row=4, values_only=True))
    assert len(excel_rows) == len(purchases)
    for excel, api in zip(excel_rows, purchases):
        assert excel[2] == main._LOG_KIND_LABELS[api["kind"]]
        assert excel[3] == api["partName"]
        assert excel[4] == main._log_stock_code(api)
        assert excel[5] == api["qty"]
        assert excel[9] == main._log_detail_text(api)
        assert excel[13] == po_code
        assert excel[14] == api["user"]

    # Cancelled row: status column + struck item name in Excel.
    r2 = client.get("/api/logs/export.xlsx", headers=admin_h,
                    params={"q": f"CXL-{sfx}", "tz_offset": 210})
    wb2 = openpyxl.load_workbook(io.BytesIO(r2.content))
    ws2 = wb2.active
    data_rows = [row for row in ws2.iter_rows(min_row=4)
                 if row[2].value == "لغو سفارش خرید"]
    assert len(data_rows) == 1
    assert data_rows[0][15].value == "لغو شده"
    assert data_rows[0][3].font.strike is True
