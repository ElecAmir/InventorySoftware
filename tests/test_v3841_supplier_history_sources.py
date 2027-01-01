# -*- coding: utf-8 -*-
"""v3.8.41 — supplier picker must see every history source.

His report: ordering «ACS724LMATR-20AB-T» brought no vendor at all in
the suggested-supplier field, although the part history shows it was
bought from DigiKey. Part history (تاریخچه‌ی قطعه) merges purchase
orders AND stock-in warehouse events; the picker union (v3.8.40) read
registry + PO suppliers + part.source only. A purchase recorded only
as a stock-in event (manual ورود موجودی, or a part whose recorded
source was later cleared/changed, with no PO and no registry row) was
therefore visible in history but invisible to the picker — and the
admin auto-proposal missed 'add' (part-creation) events and POs whose
supplier lives only in vendor_id / chosen_supplier.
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
ALI = ("v3841_ali", "ali12345")
MPN = "ACS724LMATR-20AB-T"
PART = {"id": "part-v3841-acs724", "name": "سنسور جریان " + MPN,
        "stockCode": "ACS-41", "qty": 3, "unit": "عدد", "value": "20A",
        "partNumber": MPN, "attrs": {"پارت نامبر": MPN},
        "palletId": "pal-v3841", "locationId": None, "source": ""}
PALLET = {"id": "pal-v3841", "name": "پالت تست 3841"}
DIGI = "DigiKey3841"          # stock-in-event-only supplier
ADDSUP = "AddEventSup3841"    # part-creation ('add') event only
CHOSEN = "ChosenSup3841"      # PO chosen_supplier only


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


def _log(action, source, supplier="", ts="2026-11-02T10:00:00Z",
         buy_date="2026-11-02", link=""):
    payload = {"id": "log3841-" + uuid.uuid4().hex[:10], "ts": ts,
               "user": "admin", "action": action,
               "actionType": "part_" + action, "entityType": "parts",
               "entityId": PART["id"], "partId": PART["id"],
               "partName": PART["name"], "stockCode": PART["stockCode"],
               "qty": 5, "source": source, "supplier": supplier,
               "buyDate": buy_date, "purchaseLink": link,
               "purchaseOrderCode": "", "note": "", "details": ""}
    with main.SessionLocal() as db:
        db.add(main.WarehouseLog(
            log_key=payload["id"], ts=ts, action=action,
            action_type="part_" + action, kind="part",
            entity_type="parts", entity_id=PART["id"],
            part_id=PART["id"], part_name=PART["name"], qty=5,
            user="admin", source=source, project="",
            search_text="", payload=json.dumps(payload)))
        db.commit()


@pytest.fixture()
def env():
    with TestClient(main.app) as c:
        admin_h = _login(c, ADMIN)
        r = c.post("/api/users", headers=admin_h, json={
            "username": ALI[0], "password": ALI[1],
            "permissions": {"read_only": True}})
        assert r.status_code in (200, 409), r.text
        with main.SessionLocal() as db:
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.part_id == PART["id"]).delete(
                    synchronize_session=False)
            db.query(main.WarehouseLog).filter(
                main.WarehouseLog.part_id == PART["id"]).delete(
                    synchronize_session=False)
            db.query(main.Vendor).filter(main.Vendor.name.in_(
                (DIGI, ADDSUP, CHOSEN))).delete(synchronize_session=False)
            row = db.query(main.AppState).filter(
                main.AppState.id == 1).first()
            data = json.loads(row.data)
            data["parts"] = [p for p in data.get("parts", [])
                             if p.get("id") != PART["id"]]
            data["parts"].append(dict(PART))
            data["pallets"] = [p for p in data.get("pallets", [])
                               if p.get("id") != PALLET["id"]]
            data["pallets"].append(dict(PALLET))
            row.data = json.dumps(data)
            row.version = (row.version or 0) + 1
            db.commit()
        yield c, admin_h


def _names(c, headers):
    r = c.get("/api/vendors/names", headers=headers)
    assert r.status_code == 200, r.text
    return {x["name"]: x for x in r.json()["rows"]}


def test_stock_in_event_only_supplier_appears_in_picker(env):
    """The exact reported shape: DigiKey purchase lives only in the
    stock-in warehouse event (part.source empty, no PO, no registry)."""
    c, admin_h = env
    _log("in", DIGI, link="https://example.com/acs724")
    for headers in (_login(c, ALI), admin_h):
        rows = _names(c, headers)
        assert DIGI in rows, sorted(rows)
        assert rows[DIGI]["registered"] is False
        assert rows[DIGI]["orders"] >= 1
    # read-only: still not auto-registered
    with main.SessionLocal() as db:
        assert db.query(main.Vendor).filter(
            main.Vendor.name == DIGI).count() == 0


def test_add_event_and_supplier_payload_key_appear(env):
    c, admin_h = env
    # part-creation event carries the supplier in source
    _log("add", ADDSUP, ts="2026-10-01T10:00:00Z",
         buy_date="2026-10-01")
    # purchase-receive style event: supplier key, empty source column
    _log("in", "", supplier=DIGI, ts="2026-11-03T10:00:00Z",
         buy_date="2026-11-03")
    rows = _names(c, _login(c, ALI))
    assert ADDSUP in rows
    assert DIGI in rows


def test_admin_proposal_uses_stock_in_history(env):
    c, admin_h = env
    _log("in", DIGI, link="https://example.com/acs724")
    with main.SessionLocal() as db:
        hist = main._part_supplier_history(db, PART["id"], None)
    assert hist and hist[0]["supplier"] == DIGI
    assert hist[0]["link"] == "https://example.com/acs724"


def test_admin_proposal_add_event_and_chosen_only_po(env):
    c, admin_h = env
    _log("add", ADDSUP, ts="2026-10-01T10:00:00Z",
         buy_date="2026-10-01")
    with main.SessionLocal() as db:
        hist = main._part_supplier_history(db, PART["id"], None)
        assert hist and hist[0]["supplier"] == ADDSUP
        # PO whose supplier text is empty but chosen_supplier recorded
        po = main.PurchaseOrder(
            source_kind="supply", part_id=PART["id"],
            part_code=PART["stockCode"], part_name=PART["name"],
            unit="عدد", qty_needed=5, qty_ordered=5, qty_received=5,
            status="completed", link="", price=1000, supplier="",
            vendor_id=None, order_date="2026-12-05",
            order_code="PO-3841-C1", requester="admin", project_name="")
        po.chosen_supplier = CHOSEN
        db.add(po)
        db.commit()
        hist = main._part_supplier_history(db, PART["id"], None)
    assert hist[0]["supplier"] == CHOSEN
    rows = _names(c, _login(c, ALI))
    assert CHOSEN in rows


def test_version_bumped():
    ver = json.loads((ROOT / "app" / "version.json").read_text(
        encoding="utf-8"))
    assert ver["version"] == "3.8.41" and ver["label"] == "3.8.41"
    assert ver["shell"] == 121
    assert '<span class="app-ver">3.8.41</span>' in INDEX
    sw = (ROOT / "app" / "frontend" / "service-worker.js").read_text(
        encoding="utf-8")
    assert "inventory-shell-v121" in sw
