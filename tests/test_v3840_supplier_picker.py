# -*- coding: utf-8 -*-
"""v3.8.40 — supplier picker alignment + vendors actually appearing.

His report on the 3.8.39 new-order popup: (1) the suggested-supplier
label wrapped to two lines so its input sat below its neighbours;
(2) vendors did not appear in the field at all. Root cause of (2):
/api/vendors/names read ONLY the vendors registry table, which is
populated only by an explicit admin sync (vendors page) or write-time
creation — while his suppliers live on parts (source) and purchase
history, where every other vendor picker finds them. The endpoint now
returns the read-only union (registered + history/part-source names,
usage-ordered), the frontend no longer caches an empty/failed answer
forever and refetches on popup open, and the popup is wider with a
one-line label row so all inputs share a baseline.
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
ALI = ("v3840_ali", "ali12345")        # preview-only requester
PART = {"id": "part-v3840-eca", "name": "خازن ECA", "stockCode": "ECA-40",
        "qty": 10, "unit": "عدد", "value": "470uF",
        "partNumber": "ECA-2AHG471", "attrs": {},
        "palletId": "pal-v3840", "locationId": None,
        "source": "Digikey3840"}
PALLET = {"id": "pal-v3840", "name": "پالت تست 3840"}
REG = "فروشگاه ثبت‌شده 3840"
HIST = "فروشگاه سابقه 3840"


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
            db.query(main.Vendor).filter(
                main.Vendor.name.in_((REG, HIST, PART["source"]))).delete(
                    synchronize_session=False)
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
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


def _po(supplier, code):
    with main.SessionLocal() as db:
        po = main.PurchaseOrder(
            source_kind="supply", part_id=PART["id"],
            part_code=PART["stockCode"], part_name=PART["name"],
            unit="عدد", qty_needed=5, qty_ordered=5, qty_received=5,
            status="completed", link="https://example.com/hist",
            price=1000, supplier=supplier, vendor_id=None,
            order_date="2026-12-01", order_code=code,
            requester="admin", project_name="")
        db.add(po)
        db.commit()


def test_names_union_registry_history_and_part_source(env):
    """The exact reported case: suppliers exist on parts + PO history
    but NOT in the vendors table — they must still be listed, for a
    normal/preview user and for admin alike."""
    c, admin_h = env
    _po(HIST, "PO-3840-H1")
    _po(HIST, "PO-3840-H2")
    with main.SessionLocal() as db:
        db.add(main.Vendor(name=REG,
                           norm_key=main._norm_vendor_key(REG)))
        db.commit()
    for headers in (_login(c, ALI), admin_h):
        r = c.get("/api/vendors/names", headers=headers)
        assert r.status_code == 200, r.text
        rows = {x["name"]: x for x in r.json()["rows"]}
        assert rows[REG]["registered"] is True and rows[REG]["id"]
        # history-only: listed, no registry id, order count carried
        assert rows[HIST]["registered"] is False
        assert rows[HIST]["id"] is None and rows[HIST]["orders"] == 2
        # part-source-only (the snapshot-DB case: Digikey/Mouser/…)
        assert rows[PART["source"]]["registered"] is False
        assert rows[PART["source"]]["parts"] >= 1
        # usage ordering: the twice-bought supplier browses first
        names = [x["name"] for x in r.json()["rows"]]
        assert names.index(HIST) < names.index(PART["source"])
    # names only — the full registry stays admin-only
    ali_h = _login(c, ALI)
    assert c.get("/api/vendors", headers=ali_h).status_code == 403
    # the read must not write: history names are not auto-registered
    with main.SessionLocal() as db:
        assert db.query(main.Vendor).filter(
            main.Vendor.name.in_((HIST, PART["source"]))).count() == 0


def test_names_dedupes_registered_against_history(env):
    c, admin_h = env
    _po(REG, "PO-3840-R1")
    with main.SessionLocal() as db:
        db.add(main.Vendor(name=REG,
                           norm_key=main._norm_vendor_key(REG)))
        db.commit()
    r = c.get("/api/vendors/names", headers=_login(c, ALI))
    rows = [x for x in r.json()["rows"] if x["name"] == REG]
    assert len(rows) == 1
    assert rows[0]["registered"] is True and rows[0]["orders"] == 1


def test_frontend_picker_browse_search_and_cache():
    # fresh fetch on open; a failed/empty answer is never cached
    assert INDEX.count("vendorNamesFetch(true)") >= 2
    assert "if(r.status===200" in INDEX
    # browse on focus AND click, search while typing, history badge,
    # and an explicit empty/no-match row instead of silence
    for needle in ("از سابقهٔ خرید", "سابقهٔ خرید", "sup-pick-empty",
                   "هنوز فروشنده‌ای در سابقهٔ خرید",
                   "onclick=\"supPickInput("):
        assert needle in INDEX, needle


def test_frontend_alignment_contract():
    ver = json.loads((ROOT / "app" / "version.json").read_text(
        encoding="utf-8"))
    assert ver["version"] == "3.8.40" and ver["label"] == "3.8.40"
    assert ver["shell"] == 120
    assert '<span class="app-ver">3.8.40</span>' in INDEX
    sw = (ROOT / "app" / "frontend" / "service-worker.js").read_text(
        encoding="utf-8")
    assert "inventory-shell-v120" in sw
    # wider popup + supplier/link columns + one-line label row
    for needle in (".myord-modal{width:1080px",
                   ".myord-grid-main{grid-template-columns:",
                   "minmax(330px,1.75fr)",
                   ".myord-grid>div>label{display:flex",
                   "white-space:nowrap",
                   "myord-grid myord-grid-main",
                   "فروشنده/تامین‌کننده پیشنهادی (اختیاری)"):
        assert needle in INDEX, needle
