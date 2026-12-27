"""Tests for Vendor registry, Sat-Wed working-day lead time, outlier-trimmed stats, space dedup, and vendor merge."""

import base64
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
PAGE = Path(__file__).parents[1] / "app" / "frontend" / "index.html"


def _basic(creds):
    tok = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {tok}"}


def _login(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=creds[0]).delete(synchronize_session=False)
        db.query(main.Lock).filter_by(user=creds[0]).delete(synchronize_session=False)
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
            max_log_id = (db.query(main.Log.id).order_by(main.Log.id.desc()).first() or (0,))[0] or 0
            max_po_id = (db.query(main.PurchaseOrder.id).order_by(main.PurchaseOrder.id.desc()).first() or (0,))[0] or 0
            max_vnd_id = (db.query(main.Vendor.id).order_by(main.Vendor.id.desc()).first() or (0,))[0] or 0
            st_row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap_data = st_row.data if st_row else None
            snap_ver = st_row.version if st_row else None
        yield c
        with main.SessionLocal() as db:
            db.query(main.Log).filter(main.Log.id > max_log_id).delete(synchronize_session=False)
            db.query(main.PurchaseOrder).filter(main.PurchaseOrder.id > max_po_id).delete(synchronize_session=False)
            db.query(main.Vendor).filter(main.Vendor.id > max_vnd_id).delete(synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            db.query(main.UserSession).delete(synchronize_session=False)
            st_row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if st_row and snap_data is not None:
                st_row.data = snap_data
                st_row.version = snap_ver
            db.commit()
        main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)


def test_working_days_sat_to_wed_skips_thu_fri():
    # Wednesday 2026-12-09 10:00 -> Saturday 2026-12-12 10:00 (Thu Dec 10 + Fri Dec 11 skipped) = 1.0 working day
    wed = datetime(2026, 12, 9, 10, 0)
    sat = datetime(2026, 12, 12, 10, 0)
    assert main._working_days_sat_wed(wed, sat) == 1.0

    # Saturday 10:00 -> Wednesday 10:00 = 4.0 working days
    next_wed = datetime(2026, 12, 16, 10, 0)
    assert main._working_days_sat_wed(sat, next_wed) == 4.0

    # Full 7 calendar days Sat 09:00 -> next Sat 09:00 = 5.0 working days (Thu+Fri skipped)
    next_sat = datetime(2026, 12, 19, 10, 0)
    assert main._working_days_sat_wed(sat, next_sat) == 5.0


def test_working_days_thu_fri_delivery_counts_endpoint_day():
    """Item 9: goods received Thu/Fri count that day; interior Thu/Fri
    remain weekend. 2026-12-09 is Wednesday, 10 Thu, 11 Fri, 12 Sat."""
    wed = datetime(2026, 12, 9, 10, 0)
    thu = datetime(2026, 12, 10, 10, 0)
    fri = datetime(2026, 12, 11, 10, 0)
    sat = datetime(2026, 12, 12, 10, 0)
    f = main._working_days_sat_wed
    assert f(wed, thu) == 1.0          # Thu delivery day counts
    assert f(wed, fri) == 1.0          # Thu interior skipped, Fri counts
    assert f(thu, fri) == 1.0          # was 0.0 before item 9
    assert f(thu, sat) == 1.0          # Fri interior skipped
    assert f(fri, sat) == 1.0
    assert f(fri, datetime(2026, 12, 11, 16, 0)) == 0.25   # same Fri
    assert f(datetime(2026, 12, 7, 10, 0), thu) == 3.0     # Mon->Thu
    assert f(thu, datetime(2026, 12, 17, 10, 0)) == 6.0    # Thu->next Thu
    # Historical Sat..Wed-endpoint values unchanged:
    assert f(wed, sat) == 1.0
    assert f(sat, datetime(2026, 12, 19, 10, 0)) == 5.0
    # Stats never see a bogus 0 from a Thu/Fri delivery:
    stats = main._compute_vendor_lead_stats([f(thu, fri), f(wed, thu)])
    assert stats["minDays"] == 1.0 and stats["estimatedWorkingDays"] == 1.0


def test_thu_fri_delivery_flows_into_vendor_stats(client):
    """Item 9 end-to-end: PO ordered Thu, received Fri -> 1.0 working
    day in the PO row, vendor list estimate and vendor detail."""
    adm = _login(client, ADMIN)
    lock = _lock(client, adm)
    name = "فروشنده پنجشنبه " + uuid.uuid4().hex[:6]
    rv = client.post("/api/vendors", headers=lock, json={"name": name})
    assert rv.status_code == 200, rv.text
    vid = rv.json()["vendor"]["id"]
    st = client.get("/api/state", headers=adm).json()
    pid = "thu-" + uuid.uuid4().hex[:6]
    st["parts"] = (st.get("parts") or []) + [
        {"id": pid, "stockCode": "THU-" + pid, "name": "قطعه پنجشنبه",
         "value": "1", "qty": 0, "unit": "عدد", "source": name, "attrs": {}}]
    ver = client.get("/api/state", headers=adm).headers["X-State-Version"]
    sv = client.put("/api/state", headers={**lock, "X-State-Version": ver}, json=st)
    assert sv.status_code == 200, sv.text
    po = client.post("/api/purchase-orders", headers=lock, json={
        "sourceKind": "shortage", "partId": pid, "qtyNeeded": 2,
        "qtyOrdered": 2, "supplier": name, "price": 1000,
        "orderDate": "2026-12-10T10:00", "orderCode": "PO-THU-" + pid,
        "sourceRef": []})
    assert po.status_code == 200, po.text
    comp = client.post(
        f"/api/purchase-orders/{po.json()['row']['id']}/complete",
        headers=lock, json={"receivedQty": 2, "partial": False,
                            "completedDate": "2026-12-11T10:00"})
    assert comp.status_code == 200, comp.text
    assert comp.json()["row"]["workingDays"] == 1.0
    det = client.get(f"/api/vendors/{vid}", headers=adm)
    assert det.status_code == 200, det.text
    assert det.json()["vendor"]["estimatedLeadDays"] == 1.0
    assert det.json()["orders"][0]["workingDays"] == 1.0


def test_lead_stats_outlier_resistant_estimator():
    stats = main._compute_vendor_lead_stats([2.0, 3.0, 2.5, 2.5, 45.0])
    assert stats["sampleCount"] == 5
    assert stats["outlierCount"] == 1
    assert 2.0 <= stats["estimatedWorkingDays"] <= 3.0
    assert stats["minDays"] == 2.0
    assert stats["maxDays"] == 45.0


def test_vendor_space_dedup_leadtime_and_merge(client):
    adm = _login(client, ADMIN)
    lock = _lock(client, adm)

    # Create canonical vendor
    r1 = client.post("/api/vendors", headers=lock, json={
        "name": "دیجیکالا",
        "website": "digikala.com",
        "phone": "021-61930000",
        "address": "تهران",
    })
    assert r1.status_code == 200, r1.text
    v_main_id = r1.json()["vendor"]["id"]
    assert r1.json()["vendor"]["website"] == "https://digikala.com"

    # Space / ZWNJ variant MUST be rejected as duplicate (409)
    for dup_name in ("دیجی کالا", "دیجی  کالا", "دیجی\u200cکالا", "  دیجی   کالا  "):
        rd = client.post("/api/vendors", headers=lock, json={"name": dup_name})
        assert rd.status_code == 409, f"Expected 409 for {dup_name!r}, got {rd.status_code}"

    # Typo vendor (like دبجیکالا) allowed, triggers similarity warning
    r2 = client.post("/api/vendors", headers=lock, json={"name": "دبجیکالا"})
    assert r2.status_code == 200, r2.text
    v_typo_id = r2.json()["vendor"]["id"]
    assert any(s["id"] == v_main_id for s in r2.json().get("similar", []))

    # Add two parts assigned to both vendors, and create+complete a PO
    r_st = client.get("/api/state", headers=adm)
    st = r_st.json()
    p1 = f"v-p1-{uuid.uuid4().hex[:6]}"
    p2 = f"v-p2-{uuid.uuid4().hex[:6]}"
    st["parts"] = (st.get("parts") or []) + [
        {"id": p1, "stockCode": f"VK1-{p1}", "name": "قطعه اصلی", "value": "10", "qty": 1, "unit": "عدد", "source": "دیجی   کالا", "attrs": {}},
        {"id": p2, "stockCode": f"VK2-{p2}", "name": "قطعه اشتباهی", "value": "20", "qty": 2, "unit": "عدد", "source": "دبجیکالا", "attrs": {}},
    ]
    sv = client.put("/api/state", headers={**lock, "X-State-Version": r_st.headers["X-State-Version"]}, json=st)
    assert sv.status_code == 200, sv.text
    # Space variant on part.source should snap to canonical دیجیکالا!
    st_after = client.get("/api/state", headers=adm).json()
    p1_saved = next(p for p in st_after["parts"] if p["id"] == p1)
    assert p1_saved["source"] == "دیجیکالا"

    # Create PO under typo vendor and complete it across weekend (Wed 10:00 -> Sat 10:00 = 1 working day)
    po = client.post("/api/purchase-orders", headers=lock, json={
        "sourceKind": "shortage",
        "partId": p2,
        "qtyNeeded": 5,
        "qtyOrdered": 5,
        "supplier": "دبجیکالا",
        "price": 120000,
        "orderDate": "2026-12-09T10:00",
        "orderCode": "PO-TYPO-1",
        "sourceRef": [],
    })
    assert po.status_code == 200, po.text
    po_id = po.json()["row"]["id"]
    comp = client.post(f"/api/purchase-orders/{po_id}/complete", headers=lock, json={
        "receivedQty": 5,
        "partial": False,
        "completedDate": "2026-12-12T10:00",
    })
    assert comp.status_code == 200, comp.text
    assert comp.json()["row"]["workingDays"] == 1.0

    # Merge دبجیکالا -> دیجیکالا and verify history & parts preserve seamlessly
    mg = client.post("/api/vendors/merge", headers=lock, json={
        "sourceId": v_typo_id,
        "targetId": v_main_id,
    })
    assert mg.status_code == 200, mg.text
    assert mg.json()["movedParts"] >= 1
    assert mg.json()["movedOrders"] >= 1
    tv = mg.json()["targetVendor"]
    assert tv["completedOrders"] >= 1
    assert tv["estimatedLeadDays"] == 1.0
    assert tv["firstOrderDate"] == "2026-12-09"

    # Detail endpoint returns moved part + moved PO + stats
    det = client.get(f"/api/vendors/{v_main_id}", headers=adm)
    assert det.status_code == 200, det.text
    assert any(o["orderCode"] == "PO-TYPO-1" and o["workingDays"] == 1.0 for o in det.json()["orders"])
    assert any(pt["id"] == p2 for pt in det.json()["parts"])


def test_vendors_frontend_contracts():
    html = PAGE.read_text(encoding="utf-8")
    for tok in (
        "purVendorsHeroBtn", "openVendorsPage", "renderVendorsPage",
        "renderVendorDetailPage", "openVendorStatsModal", "openVendorMergeModal",
        "purSupColsButton", "purNormVendorKey", "spec-copy-txt"
    ):
        assert tok in html
    assert "spec-cp-badge" not in html
    assert "purCopySupplierOrderList" not in html


def test_vendor_export_and_live_sync_version(client):
    """Items 5-7: styled RTL xlsx of the filtered view; vendor-only edits
    bump the state version so other sessions refresh without a button."""
    import io
    from openpyxl import load_workbook
    adm = _login(client, ADMIN)
    lock = _lock(client, adm)
    name = "فروشنده خروجی " + uuid.uuid4().hex[:6]
    r = client.post("/api/vendors", headers=lock,
                    json={"name": name, "phone": "021-1"})
    assert r.status_code == 200, r.text
    vid = r.json()["vendor"]["id"]
    assert r.json().get("version")
    # Vendor-only edit bumps version again (live-sync signal).
    r2 = client.patch(f"/api/vendors/{vid}", headers=lock,
                      json={"phone": "021-2"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["version"] > r.json()["version"]
    # Filtered list export: only the searched vendor, RTL + frozen header.
    rx = client.post("/api/vendors/export.xlsx", headers=adm,
                     json={"kind": "list", "q": name,
                           "sortKey": "name", "sortDir": 1})
    assert rx.status_code == 200, rx.text
    assert rx.headers["X-Vendor-Exported"] == "1"
    ws = load_workbook(io.BytesIO(rx.content)).active
    assert ws.sheet_view.rightToLeft is True
    assert ws.freeze_panes == "A4"
    assert ws.cell(4, 2).value == name
    assert ws.cell(4, 5).value == "021-2"
    # Detail orders export works even with no orders; bad kind rejected.
    ro = client.post("/api/vendors/export.xlsx", headers=adm,
                     json={"kind": "orders", "vendorId": vid})
    assert ro.status_code == 200, ro.text
    assert client.post("/api/vendors/export.xlsx", headers=adm,
                       json={"kind": "nope", "vendorId": vid}).status_code == 400
    # Delete bumps version too.
    rd = client.delete(f"/api/vendors/{vid}", headers=lock)
    assert rd.status_code == 200, rd.text
    assert rd.json()["version"] > r2.json()["version"]
    page = PAGE.read_text(encoding="utf-8")
    assert 'id="vndSearchIn"' not in page
    assert "جستجو فقط در فروشندگان" in page
