# -*- coding: utf-8 -*-
"""v3.8.39 — per-item suggested supplier + admin supplier review + BOM UI.

Covers: suggestion create (existing + unregistered, registered snap,
free text, invalid link, deleted vendor id), vendor-names permissions,
proposal ordering/tie-break/alternatives/no-history/deleted/merged/
invalid-link, user-suggestion and unregistered proposals, add-to-
purchase choice sources (+ source-spoof downgrade), legacy rows,
double-confirm idempotency, permissions, PO copy/defaults/manual
restamp, backup specs, and the frontend contracts (placeholder,
clear ×, supplier field, review wiring, BOM order-like UI, version).
Hermetic DB from conftest.py.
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
ALI = ("v3839_ali", "ali12345")        # preview-only requester
PART = {"id": "part-v3839-eca", "name": "خازن ECA", "stockCode": "ECA-9",
        "qty": 10, "unit": "عدد", "value": "470uF",
        "partNumber": "ECA-2AHG471", "attrs": {"سازنده": "Panasonic"},
        "palletId": "pal-v3839", "locationId": None, "source": ""}
PALLET = {"id": "pal-v3839", "name": "پالت تست 3839"}
PROJECT = {"id": "prj-v3839", "name": "پروژه 3839"}
VENDOR_A = "فروشگاه آلفا 3839"
VENDOR_B = "فروشگاه بتا 3839"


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
        r = c.post("/api/users", headers=admin_h, json={
            "username": ALI[0], "password": ALI[1],
            "permissions": {"read_only": True}})
        assert r.status_code in (200, 409), r.text
        with main.SessionLocal() as db:
            db.query(main.StockRequest).filter(
                main.StockRequest.requester == ALI[0]).delete(
                    synchronize_session=False)
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.part_id == PART["id"]).delete(
                    synchronize_session=False)
            db.query(main.Vendor).filter(
                main.Vendor.name.in_((VENDOR_A, VENDOR_B))).delete(
                    synchronize_session=False)
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            data = json.loads(row.data)
            data["parts"] = [p for p in data.get("parts", [])
                             if p.get("id") != PART["id"]]
            data["parts"].append(dict(PART))
            data["pallets"] = [p for p in data.get("pallets", [])
                               if p.get("id") != PALLET["id"]]
            data["pallets"].append(dict(PALLET))
            data["projects"] = [p for p in data.get("projects", [])
                                if p.get("id") != PROJECT["id"]]
            data["projects"].append(dict(PROJECT))
            row.data = json.dumps(data)
            row.version = (row.version or 0) + 1
            db.commit()
        yield c, admin_h


def _vendor(name):
    with main.SessionLocal() as db:
        v = main.Vendor(name=name, norm_key=main._norm_vendor_key(name))
        db.add(v)
        db.commit()
        return v.id


def _po(supplier, link, order_date, price=1000, vendor_id=None,
        status="completed", code=None):
    with main.SessionLocal() as db:
        po = main.PurchaseOrder(
            source_kind="supply", part_id=PART["id"],
            part_code=PART["stockCode"], part_name=PART["name"],
            unit="عدد", qty_needed=5, qty_ordered=5, qty_received=5,
            status=status, link=link, price=price, supplier=supplier,
            vendor_id=vendor_id, order_date=order_date,
            order_code=code or ("PO-3839-" + uuid.uuid4().hex[:6]),
            requester="admin", project_name=PROJECT["name"])
        db.add(po)
        db.commit()
        return po.id


def _pending(**kw):
    base = dict(part_id=PART["id"], part_code=PART["stockCode"],
                part_name=PART["name"], unit="عدد", qty=3,
                project_id=PROJECT["id"], project_name=PROJECT["name"],
                note="", requester=ALI[0], status="pending",
                kind="supply")
    base.update(kw)
    with main.SessionLocal() as db:
        row = main.StockRequest(**base)
        db.add(row)
        db.commit()
        return row.id


def _proposal(c, admin_h, rid):
    r = c.get("/api/stock-requests/%d/supplier-proposal" % rid,
              headers=admin_h)
    assert r.status_code == 200, r.text
    return r.json()


def _order(c, headers, items):
    return c.post("/api/my-orders", headers=headers,
                  json={"opId": uuid.uuid4().hex, "items": items})


def _existing(**kw):
    base = {"kind": "existing", "partId": PART["id"], "qty": 2,
            "projectId": PROJECT["id"], "note": ""}
    base.update(kw)
    return base


# --- suggestion create -------------------------------------------------

def test_suggestion_existing_registered_snap_and_free_text(env):
    c, admin_h = env
    vid = _vendor(VENDOR_A)
    ali_h = _login(c, ALI)
    r = _order(c, ali_h, [_existing(
        supplier=VENDOR_A.replace(" ", ""),  # spaceless -> snaps
        suggestedLink="https://example.com/a")])
    assert r.status_code == 200, r.text
    row = r.json()["rows"][0]
    assert row["suggestedSupplier"] == VENDOR_A
    assert row["suggestedVendorId"] == vid
    assert row["suggestedLink"] == "https://example.com/a"

    r = _order(c, ali_h, [_existing(
        supplier="فروشگاه ثبت‌نشده 3839",
        suggestedLink="https://example.com/free")])
    assert r.status_code == 200, r.text
    row = r.json()["rows"][0]
    assert row["suggestedSupplier"].replace(" ", "") == "فروشگاهثبت‌نشده3839".replace("‌", "")
    assert not row["suggestedVendorId"]


def test_suggestion_unregistered_and_invalid_link_and_deleted_vendor(env):
    c, admin_h = env
    ali_h = _login(c, ALI)
    r = _order(c, ali_h, [{
        "kind": "unregistered", "name": "آی‌سی 3839", "mpn": "X-3839",
        "manufacturer": "Acme", "value": "", "unit": "عدد",
        "similarAck": True, "qty": 1, "projectId": PROJECT["id"],
        "note": "", "supplier": "فروشنده آزاد 3839",
        "suggestedLink": "https://example.com/u"}])
    assert r.status_code == 200, r.text
    row = r.json()["rows"][0]
    assert row["suggestedSupplier"] == "فروشنده آزاد 3839"
    assert row["suggestedLink"] == "https://example.com/u"
    assert row["itemLink"] == "https://example.com/u"

    r = _order(c, ali_h, [_existing(suggestedLink="ftp://bad.example")])
    assert r.status_code == 400, r.text
    r = _order(c, ali_h, [_existing(supplier="x", vendorId=999999)])
    assert r.status_code == 400, r.text


def test_vendor_names_names_only_for_any_signed_in_user(env):
    c, admin_h = env
    _vendor(VENDOR_A)
    ali_h = _login(c, ALI)
    r = c.get("/api/vendors/names", headers=ali_h)
    assert r.status_code == 200, r.text
    rows = [x for x in r.json()["rows"] if x["name"] == VENDOR_A]
    assert rows and rows[0]["registered"] is True and rows[0]["id"]
    r = c.get("/api/vendors", headers=ali_h)
    assert r.status_code == 403, r.text


# --- proposal ----------------------------------------------------------

def test_proposal_last_by_date_tiebreak_and_alternatives(env):
    c, admin_h = env
    _po(VENDOR_B, "https://example.com/b-old", "2026-01-01T10:00",
        price=500, code="PO-3839-B1")
    _po(VENDOR_A, "https://example.com/a-new", "2026-02-01T10:00",
        price=700, code="PO-3839-A1")
    # same date as the newest: later-recorded row wins the tie-break
    _po(VENDOR_B, "https://example.com/b-same-day", "2026-02-01T10:00",
        price=650, code="PO-3839-B2")
    _po("لغوشده", "https://example.com/canceled", "2026-03-01T10:00",
        status="canceled", code="PO-3839-C1")
    rid = _pending()
    info = _proposal(c, admin_h, rid)
    assert info["proposal"]["source"] == "auto_last"
    assert info["proposal"]["supplier"] == VENDOR_B
    assert info["proposal"]["link"] == "https://example.com/b-same-day"
    alt_suppliers = [a["supplier"] for a in info["alternatives"]]
    assert alt_suppliers == [VENDOR_A, VENDOR_B]
    assert info["alternatives"][0]["price"] == 700
    assert info["historyCount"] == 3


def test_proposal_no_history_and_user_suggestion_wins(env):
    c, admin_h = env
    rid = _pending()
    info = _proposal(c, admin_h, rid)
    assert info["proposal"]["source"] == ""
    assert info["proposal"]["supplier"] == ""
    assert info["alternatives"] == []

    _po(VENDOR_A, "https://example.com/a", "2026-02-01T10:00")
    rid2 = _pending(suggested_supplier="پیشنهاد خود کاربر",
                    suggested_link="https://example.com/user")
    info = _proposal(c, admin_h, rid2)
    assert info["proposal"]["source"] == "user"
    assert info["proposal"]["supplier"] == "پیشنهاد خود کاربر"
    assert [a["supplier"] for a in info["alternatives"]] == [VENDOR_A]


def test_proposal_deleted_vendor_and_invalid_historical_link(env):
    c, admin_h = env
    vid = _vendor(VENDOR_A)
    _po(VENDOR_A, "not-a-link", "2026-02-01T10:00", vendor_id=vid)
    with main.SessionLocal() as db:
        db.query(main.Vendor).filter(main.Vendor.id == vid).delete(
            synchronize_session=False)
        db.commit()
    rid = _pending()
    info = _proposal(c, admin_h, rid)
    prop = info["proposal"]
    assert prop["supplier"] == VENDOR_A          # name snapshot kept
    assert prop["vendorDeleted"] is True
    assert prop["vendorId"] is None
    assert prop["link"] == "" and prop["rawLink"] == "not-a-link"
    assert prop["linkValid"] is False


def test_proposal_unregistered_uses_own_suggestion(env):
    c, admin_h = env
    _po(VENDOR_A, "https://example.com/a", "2026-02-01T10:00")
    rid = _pending(part_id="", part_code="", part_name="قلم ثبت‌نشده",
                   is_unregistered=1,
                   suggested_supplier="فروشنده قلم",
                   suggested_link="https://example.com/item")
    info = _proposal(c, admin_h, rid)
    assert info["proposal"]["source"] == "user"
    assert info["proposal"]["supplier"] == "فروشنده قلم"
    assert info["alternatives"] == []


def test_merged_vendor_rewrites_suggestion_refs(env):
    c, admin_h = env
    src = _vendor(VENDOR_A)
    dst = _vendor(VENDOR_B)
    rid = _pending(suggested_supplier=VENDOR_A, suggested_vendor_id=src)
    ah = _lock(c, _login(c, ADMIN))
    r = c.post("/api/vendors/merge", headers=ah,
               json={"sourceId": src, "targetId": dst})
    assert r.status_code == 200, r.text
    with main.SessionLocal() as db:
        row = db.query(main.StockRequest).filter(
            main.StockRequest.id == rid).first()
        assert row.suggested_vendor_id == dst
        assert row.suggested_supplier == VENDOR_B


# --- confirm / add-to-purchase ----------------------------------------

def _confirm(c, rid, choice=None, op=None):
    ah = _lock(c, _login(c, ADMIN))
    body = {"opId": op or uuid.uuid4().hex}
    if choice is not None:
        body["supplierChoice"] = choice
    return c.post("/api/stock-requests/%d/add-to-purchase" % rid,
                  headers=ah, json=body)


def test_confirm_sources_and_spoof_downgrade(env):
    c, admin_h = env
    _po(VENDOR_A, "https://example.com/a", "2026-02-01T10:00")
    _po(VENDOR_B, "https://example.com/b", "2026-01-01T10:00")

    rid = _pending()
    r = _confirm(c, rid, {"supplier": VENDOR_A,
                          "link": "https://example.com/a",
                          "source": "auto_last"})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["chosenSource"] == "auto_last"
    assert r.json()["row"]["chosenBy"] == "admin"
    assert r.json()["row"]["status"] == "added_to_purchase"

    rid = _pending()
    r = _confirm(c, rid, {"supplier": VENDOR_B,
                          "link": "https://example.com/b",
                          "source": "alternative"})
    assert r.json()["row"]["chosenSource"] == "alternative"

    rid = _pending(suggested_supplier="پیشنهاد کاربر",
                   suggested_link="https://example.com/user")
    r = _confirm(c, rid, {"supplier": "پیشنهاد کاربر",
                          "link": "https://example.com/user",
                          "source": "user"})
    assert r.json()["row"]["chosenSource"] == "user"

    # claimed auto_last but values do not match -> recorded manual
    rid = _pending()
    r = _confirm(c, rid, {"supplier": "دستی ادمین",
                          "link": "https://example.com/manual",
                          "source": "auto_last"})
    assert r.json()["row"]["chosenSource"] == "manual"

    # blank choice: no source, but the review is still stamped
    rid = _pending()
    r = _confirm(c, rid, {"supplier": "", "link": "", "source": ""})
    row = r.json()["row"]
    assert row["chosenSource"] == "" and row["chosenBy"] == "admin"
    assert row["chosenAt"]


def test_confirm_legacy_row_without_supplier_fields(env):
    c, admin_h = env
    rid = _pending()  # legacy shape: no suggestion, no history
    r = _confirm(c, rid)  # bare legacy call, no supplierChoice
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "added_to_purchase"


def test_confirm_invalid_link_rejected_and_double_confirm(env):
    c, admin_h = env
    rid = _pending()
    r = _confirm(c, rid, {"supplier": "x", "link": "javascript:bad",
                          "source": "manual"})
    assert r.status_code == 400, r.text

    op = uuid.uuid4().hex
    r1 = _confirm(c, rid, {"supplier": VENDOR_A, "link": "",
                           "source": "manual"}, op=op)
    assert r1.status_code == 200, r1.text
    r2 = _confirm(c, rid, {"supplier": VENDOR_A, "link": "",
                           "source": "manual"}, op=op)  # replay
    assert r2.status_code == 200, r2.text
    r3 = _confirm(c, rid, {"supplier": VENDOR_B, "link": "",
                           "source": "manual"})  # different op
    assert r3.status_code == 409, r3.text
    with main.SessionLocal() as db:
        row = db.query(main.StockRequest).filter(
            main.StockRequest.id == rid).first()
        assert row.chosen_supplier == VENDOR_A  # first confirm stands


def test_permissions_proposal_and_confirm_admin_only(env):
    c, admin_h = env
    rid = _pending()
    ali_h = _login(c, ALI)
    r = c.get("/api/stock-requests/%d/supplier-proposal" % rid,
              headers=ali_h)
    assert r.status_code == 403, r.text
    r = c.post("/api/stock-requests/%d/add-to-purchase" % rid,
               headers=ali_h, json={"opId": uuid.uuid4().hex})
    assert r.status_code == 403, r.text


# --- PO copy -----------------------------------------------------------

def test_po_copies_chosen_defaults_and_manual_restamp(env):
    c, admin_h = env
    rid = _pending(suggested_supplier="پیشنهاد کاربر",
                   suggested_link="https://example.com/user")
    r = _confirm(c, rid, {"supplier": "پیشنهاد کاربر",
                          "link": "https://example.com/user",
                          "source": "user"})
    assert r.status_code == 200, r.text
    ah = _lock(c, _login(c, ADMIN))
    r = c.post("/api/purchase-orders", headers=ah, json={
        "opId": uuid.uuid4().hex, "sourceKind": "supply",
        "supplyRequestId": rid, "qtyOrdered": 3, "price": 3000,
        "orderDate": "2026-12-20T10:00",
        "orderCode": "PO-3839-CHOICE"})
    assert r.status_code == 200, r.text
    po = r.json()["row"]
    assert po["supplier"] == "پیشنهاد کاربر"      # chosen default
    assert po["link"] == "https://example.com/user"
    assert po["chosenSource"] == "user"
    assert po["suggestedSupplier"] == "پیشنهاد کاربر"

    rid2 = _pending()
    _confirm(c, rid2, {"supplier": VENDOR_A,
                       "link": "https://example.com/a",
                       "source": "manual"})
    ah = _lock(c, _login(c, ADMIN))
    r = c.post("/api/purchase-orders", headers=ah, json={
        "opId": uuid.uuid4().hex, "sourceKind": "supply",
        "supplyRequestId": rid2, "qtyOrdered": 3, "price": 3000,
        "orderDate": "2026-12-20T10:00", "orderCode": "PO-3839-DIFF",
        "supplier": "فروشنده دیگر", "link": "https://example.com/other"})
    assert r.status_code == 200, r.text
    po = r.json()["row"]
    assert po["supplier"] == "فروشنده دیگر"
    assert po["chosenSource"] == "manual"        # restamped
    assert po["chosenSupplier"] == "فروشنده دیگر"


def test_backup_specs_include_supplier_columns():
    specs = dict((name, cols) for name, _model, cols
                 in main._SERVER_TABLE_SPECS)
    for table in ("stock_requests", "purchase_orders"):
        for col in ("suggested_supplier", "suggested_vendor_id",
                    "suggested_link", "chosen_supplier",
                    "chosen_vendor_id", "chosen_link", "chosen_source",
                    "chosen_by", "chosen_at"):
            assert col in specs[table], (table, col)


# --- frontend contracts ------------------------------------------------

def test_frontend_version_placeholder_and_clear():
    ver = json.loads((ROOT / "app" / "version.json").read_text(
        encoding="utf-8"))
    assert ver["version"] == "3.8.41" and ver["label"] == "3.8.41"
    assert ver["shell"] == 121
    assert '<span class="app-ver">3.8.41</span>' in INDEX
    sw = (ROOT / "app" / "frontend" / "service-worker.js").read_text(
        encoding="utf-8")
    assert "inventory-shell-v121" in sw
    # item 5: exact placeholder, old one gone everywhere
    assert 'placeholder="جستجو در قطعات انبار..."' in INDEX
    assert "مثلاً ECA یا کد انبار" not in INDEX
    # item 2a: clear × component + every alike search bar in the flow
    for needle in ("searchClearBtnHTML", "myOrdSearchClear",
                   "bomSearchClear", "tpickSearchClear",
                   "purSupSearchClear", "purRecLinkClear",
                   "پاک کردن جستجو"):
        assert needle in INDEX, needle


def test_frontend_supplier_field_and_review_wiring():
    for needle in ("فروشنده/تامین‌کننده پیشنهادی (اختیاری)",
                   "لینک خرید پیشنهادی (اختیاری)",
                   "supplierPickHTML", "نام آزاد (ثبت‌نشده)",
                   "ثبت‌شده در فروشندگان", "/api/vendors/names",
                   "openSupplierReview", "supplier-proposal",
                   "supplierChoice", "تایید و اضافه به لیست خرید",
                   "supRevOptionHTML"):
        assert needle in INDEX, needle
    # both add-to-purchase entry points open the review first
    assert INDEX.count("openSupplierReview(") >= 3


def test_frontend_bom_order_like_ui():
    for needle in ("function prjItemRow", "bom-row myord-row",
                   "در انبار هست", "در انبار نیست",
                   "bomRenderHits", "bomRenderSimilar",
                   "تعداد در هر واحد", "همین است، انتخاب کن",
                   "bomPreview", "partPreviewEsc"):
        assert needle in INDEX, needle
    # BOM saved shapes unchanged
    assert "out.push({id,manual:true,name,qty,note})" in INDEX
    assert "out.push({id,code,partId:pid,qty,note})" in INDEX
