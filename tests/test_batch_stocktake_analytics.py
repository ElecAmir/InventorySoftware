"""Tests for Multi-item Batch PO, Partial Receive, Cycle Count Stocktake, and Consumption Analytics."""

import base64
import json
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
            max_req_id = (db.query(main.StockRequest.id).order_by(main.StockRequest.id.desc()).first() or (0,))[0] or 0
            max_po_id = (db.query(main.PurchaseOrder.id).order_by(main.PurchaseOrder.id.desc()).first() or (0,))[0] or 0
            orig_users = {u.username for u in db.query(main.User.username).all()}
            st = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap_data = st.data if st else None
            snap_ver = st.version if st else None
        yield c
        with main.SessionLocal() as db:
            db.query(main.Log).filter(main.Log.id > max_log_id).delete(synchronize_session=False)
            db.query(main.PurchaseOrder).filter(main.PurchaseOrder.id > max_po_id).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(main.StockRequest.id > max_req_id).delete(synchronize_session=False)
            db.query(main.User).filter(~main.User.username.in_(orig_users)).delete(synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            st = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if st and snap_data is not None:
                st.data = snap_data
                st.version = snap_ver
            db.commit()
        main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)


def test_batch_po_and_partial_receive_lifecycle(client):
    sfx = uuid.uuid4().hex[:6]
    p1 = f"pt-b1-{sfx}"
    p2 = f"pt-b2-{sfx}"
    wh_user = (f"wh_{sfx}", "pw123456")
    req_user = (f"rq_{sfx}", "pw123456")

    admin_h = _login(client, ADMIN)
    for uname, perms in (
        (wh_user[0], {"read_only": False, "stock_io": True, "warehouse_full": True, "project_orders": False, "projects_full": False}),
        (req_user[0], {"read_only": True}),
    ):
        rc = client.post("/api/users", headers=admin_h, json={"username": uname, "password": "pw123456", "permissions": perms})
        assert rc.status_code == 200, rc.text

    req_h = _login(client, req_user)
    wh_h = _login(client, wh_user)

    # Seed two parts in AppState
    st_r = client.get("/api/state", headers=admin_h)
    data = st_r.json()
    ver = st_r.headers["X-State-Version"]
    data["parts"] = data.get("parts", []) + [
        {"id": p1, "name": "خازن سبد 1", "stockCode": f"C1-{sfx}", "qty": 0, "unit": "عدد", "price": 1000, "attrs": {}},
        {"id": p2, "name": "مقاومت سبد 2", "stockCode": f"R2-{sfx}", "qty": 10, "unit": "عدد", "price": 500, "attrs": {}},
    ]
    admin_lock = _lock(client, admin_h)
    save = client.put("/api/state", headers={**admin_lock, "X-State-Version": ver}, json=data)
    assert save.status_code == 200, save.text

    # Requester files supply request for p1, admin approves to purchase queue
    sr = client.post("/api/supply-requests", headers=req_h, json={"partId": p1, "qty": 20, "note": "ضروری"})
    assert sr.status_code == 200, sr.text
    rid = sr.json()["row"]["id"]
    qp = client.post(f"/api/stock-requests/{rid}/add-to-purchase", headers=admin_lock)
    assert qp.status_code == 200, qp.text

    # Non-admin forbidden from batch PO
    forb = client.post("/api/purchase-orders/batch", headers=wh_h, json={
        "orderCode": "PO-FORB", "orderDate": "2026-12-11T10:00",
        "items": [{"sourceKind": "shortage", "partId": p2, "qtyOrdered": 50, "price": 5000}]
    })
    assert forb.status_code == 403

    # Admin creates atomic 2-item batch PO (supply p1 + shortage p2)
    batch = client.post("/api/purchase-orders/batch", headers=admin_lock, json={
        "orderCode": f"BATCH-{sfx}",
        "orderDate": "2026-12-11T10:30",
        "link": "https://example.com/cart",
        "items": [
            {"sourceKind": "supply", "supplyRequestId": rid, "qtyOrdered": 100, "price": 100000},
            {"sourceKind": "shortage", "partId": p2, "qtyOrdered": 40, "qtyNeeded": 40, "price": 20000},
        ],
    })
    assert batch.status_code == 200, batch.text
    assert batch.json()["count"] == 2
    po1, po2 = batch.json()["rows"]
    assert po1["orderCode"] == f"BATCH-{sfx}" and po1["link"] == "https://example.com/cart"
    assert po2["orderCode"] == f"BATCH-{sfx}"

    # Partial receive 40 of 100 on po1
    pr1 = client.post(f"/api/purchase-orders/{po1['id']}/complete", headers=admin_lock,
                      json={"receivedQty": 40, "partial": True})
    assert pr1.status_code == 200, pr1.text
    assert pr1.json()["partial"] is True
    assert pr1.json()["part"]["qty"] == 40
    assert pr1.json()["row"]["status"] == "ordered"
    assert pr1.json()["row"]["qtyReceived"] == 40
    assert pr1.json()["row"]["qtyRemaining"] == 60
    assert pr1.json()["row"]["isPartial"] is True

    # Requester sees partial progress while status is still 'ordered'
    mine = client.get("/api/stock-requests/mine", headers=req_h)
    mine_row = next(r for r in mine.json()["rows"] if r["id"] == rid)
    assert mine_row["status"] == "ordered"
    assert mine_row["purchaseOrder"]["isPartial"] is True
    assert mine_row["purchaseOrder"]["qtyReceived"] == 40

    # Complete remaining 60 (default omitted receivedQty should receive remaining 60)
    pr2 = client.post(f"/api/purchase-orders/{po1['id']}/complete", headers=admin_lock, json={})
    assert pr2.status_code == 200, pr2.text
    assert pr2.json()["partial"] is False
    assert pr2.json()["part"]["qty"] == 100
    assert pr2.json()["row"]["status"] == "completed"
    assert pr2.json()["row"]["qtyReceived"] == 100
    assert pr2.json()["row"]["qtyRemaining"] == 0

    # Requester sees 'completed'
    mine2 = client.get("/api/stock-requests/mine", headers=req_h)
    mine_row2 = next(r for r in mine2.json()["rows"] if r["id"] == rid)
    assert mine_row2["status"] == "completed"

    # Partial receive + early close on po2 (received 35 of 40 and closeOrder=True)
    pr3 = client.post(f"/api/purchase-orders/{po2['id']}/complete", headers=admin_lock,
                      json={"receivedQty": 35, "partial": True, "closeOrder": True})
    assert pr3.status_code == 200, pr3.text
    assert pr3.json()["partial"] is False
    assert pr3.json()["part"]["qty"] == 10 + 35
    assert pr3.json()["row"]["status"] == "completed"
    assert pr3.json()["row"]["qtyReceived"] == 35


def test_stocktake_commit_and_analytics_advisor(client):
    sfx = uuid.uuid4().hex[:6]
    p_crit = f"pt-crit-{sfx}"
    p_stag = f"pt-stag-{sfx}"
    ro_user = (f"ro_{sfx}", "pw123456")

    admin_h = _login(client, ADMIN)
    rc = client.post("/api/users", headers=admin_h, json={"username": ro_user[0], "password": "pw123456", "permissions": {"read_only": True}})
    assert rc.status_code == 200, rc.text
    ro_h = _login(client, ro_user)

    now = datetime.utcnow()
    d5 = (now - timedelta(days=5)).isoformat() + "Z"
    d40 = (now - timedelta(days=40)).isoformat() + "Z"

    st_r = client.get("/api/state", headers=admin_h)
    data = st_r.json()
    ver = st_r.headers["X-State-Version"]
    data["parts"] = data.get("parts", []) + [
        {"id": p_crit, "name": "آی‌سی پرتقاضا", "stockCode": f"IC-{sfx}", "qty": 5, "unit": "عدد", "price": 20000, "lowMin": None, "attrs": {}},
        {"id": p_stag, "name": "قطعه راکد", "stockCode": f"STG-{sfx}", "qty": 50, "unit": "عدد", "price": 1000, "lowMin": 2, "attrs": {}},
    ]
    # Add realistic consumption logs (first half 30, second half 60 -> accelerating +100%)
    data["logs"] = data.get("logs", []) + [
        {"id": f"l1-{sfx}", "ts": d40, "user": "admin", "action": "out", "actionType": "part_out", "entityType": "parts", "partId": p_crit, "partName": "آی‌سی پرتقاضا", "qty": 30, "details": "خروج 1"},
        {"id": f"l2-{sfx}", "ts": d5, "user": "admin", "action": "out", "actionType": "part_out", "entityType": "parts", "partId": p_crit, "partName": "آی‌سی پرتقاضا", "qty": 60, "details": "خروج 2"},
    ]
    admin_lock = _lock(client, admin_h)
    save = client.put("/api/state", headers={**admin_lock, "X-State-Version": ver}, json=data)
    assert save.status_code == 200, save.text

    # Read-only user cannot commit stocktake
    forb = client.post("/api/stocktake/commit", headers=ro_h, json={"counts": [{"partId": p_crit, "countedQty": 10}]})
    assert forb.status_code == 403

    # Negative stocktake count rejected
    bad = client.post("/api/stocktake/commit", headers=admin_lock, json={"counts": [{"partId": p_crit, "countedQty": -1}]})
    assert bad.status_code == 400

    # Valid stocktake commit adjusts p_crit from 5 -> 3 (diff -2) and verifies p_stag = 50
    stk = client.post("/api/stocktake/commit", headers=admin_lock, json={
        "scopeLabel": "تست انبار",
        "counts": [
            {"partId": p_crit, "countedQty": 3, "note": "کمتر از سیستم"},
            {"partId": p_stag, "countedQty": 50, "note": ""},
        ]
    })
    assert stk.status_code == 200, stk.text
    assert stk.json()["checked"] == 2
    assert stk.json()["adjusted"] == 1

    # Analytics endpoint excludes stocktake_out from burn velocity (should count 30 + 60 = 90, NOT 92!)
    ana = client.get("/api/analytics/consumption?days=90&targetDays=45&safetyPct=20", headers=admin_h)
    assert ana.status_code == 200, ana.text
    body = ana.json()
    crit_item = next(x for x in body["items"] if x["id"] == p_crit)
    stag_item = next(x for x in body["items"] if x["id"] == p_stag)
    assert crit_item["consumedTotal"] == 90.0
    assert crit_item["accelPct"] == 100.0
    assert crit_item["abc"] == "A"
    assert crit_item["urgency"] == "critical"
    assert crit_item["suggestedMin"] > 0
    assert crit_item["suggestedOrderQty"] > 0
    assert stag_item["urgency"] == "stagnant"
    assert stag_item["consumedTotal"] == 0.0
    assert len(body["timeline"]) == 6

    # Apply suggested min threshold atomically
    am = client.post("/api/analytics/apply-min", headers=admin_lock,
                     json={"updates": [{"partId": p_crit, "lowMin": crit_item["suggestedMin"]}]})
    assert am.status_code == 200, am.text
    assert am.json()["updatedCount"] == 1

    # Queue recommendation into purchase list
    qp = client.post("/api/analytics/queue-purchase", headers=admin_lock,
                     json={"items": [{"partId": p_crit, "qty": crit_item["suggestedOrderQty"]}]})
    assert qp.status_code == 200, qp.text
    assert qp.json()["count"] == 1
    assert qp.json()["rows"][0]["status"] == "added_to_purchase"


def test_v365_frontend_contracts():
    html = PAGE.read_text(encoding="utf-8")
    for fn in ("purOpenBatchOrderModal", "purSubmitComplete", "openStocktakeModal", "openAnalyticsModal", "anaTimelineSVG", "anaSetMatrix", "pbsBuildColorMap"):
        assert fn in html
    assert "انبارگردانی سریع" in html
    assert "تحلیل مصرف و پیشنهاد تامین" in html
    assert "ماتریس ABC-XYZ" in html


def test_abc_xyz_classification_project_standby_and_waiting_days(client):
    """Verify X (smooth), Y (periodic), Z (single burst/lumpy), project_standby (in BOM awaiting order),
    and stagnant waiting days (daysSinceLastOut) in /api/analytics/consumption."""
    h = _login(client, ADMIN)
    st_r = client.get("/api/state", headers=h)
    ver = st_r.headers["X-State-Version"]
    st = st_r.json()
    base_ts = datetime.utcnow()
    sfx = uuid.uuid4().hex[:6]

    p_x = f"p-xyz-x-{sfx}"
    p_y = f"p-xyz-y-{sfx}"
    p_z = f"p-xyz-z-{sfx}"
    p_proj = f"p-xyz-proj-{sfx}"
    p_old = f"p-xyz-old-{sfx}"
    prj_id = f"prj-bom-{sfx}"

    buy_40d = (base_ts - timedelta(days=40)).strftime("%Y-%m-%d")
    st["parts"] = st.get("parts", []) + [
        {"id": p_x, "stockCode": f"X-{sfx}", "name": "قطعه منظم X", "value": "", "qty": 200, "unit": "عدد", "price": 10000, "lowMin": 10, "attrs": {}},
        {"id": p_y, "stockCode": f"Y-{sfx}", "name": "قطعه دوره‌ای Y", "value": "", "qty": 100, "unit": "عدد", "price": 5000, "lowMin": 5, "attrs": {}},
        {"id": p_z, "stockCode": f"Z-{sfx}", "name": "قطعه پراکنده Z", "value": "", "qty": 80, "unit": "عدد", "price": 2000, "lowMin": 5, "attrs": {}},
        {"id": p_proj, "stockCode": f"PRJ-{sfx}", "name": "قطعه آماده پروژه", "value": "", "qty": 30, "unit": "عدد", "price": 8000, "buyDate": buy_40d, "lowMin": None, "attrs": {}},
        {"id": p_old, "stockCode": f"OLD-{sfx}", "name": "قطعه راکد قدیمی", "value": "", "qty": 25, "unit": "عدد", "price": 1000, "lowMin": None, "attrs": {}},
    ]
    st["projects"] = st.get("projects", []) + [{"id": prj_id, "name": "پروژه فعال بدون سفارش", "groupId": None, "desc": "", "createdAt": buy_40d}]
    st["prjItems"] = st.get("prjItems", []) + [{"id": f"bi-xyz-{sfx}", "prjId": prj_id, "partId": p_proj, "qty": 12, "note": ""}]

    bin_offsets = [82, 67, 52, 37, 22, 7]
    logs = []
    for idx, off in enumerate(bin_offsets):
        ts_iso = (base_ts - timedelta(days=off)).strftime("%Y-%m-%dT10:00:00Z")
        logs.append({"id": f"lx-{idx}-{sfx}", "ts": ts_iso, "user": "admin", "action": "out", "actionType": "part_out", "partId": p_x, "qty": 10})
    for idx in (0, 2, 4):
        ts_iso = (base_ts - timedelta(days=bin_offsets[idx])).strftime("%Y-%m-%dT11:00:00Z")
        logs.append({"id": f"ly-{idx}-{sfx}", "ts": ts_iso, "user": "admin", "action": "out", "actionType": "part_out", "partId": p_y, "qty": 20})
    logs.append({"id": f"lz-0-{sfx}", "ts": (base_ts - timedelta(days=7)).strftime("%Y-%m-%dT12:00:00Z"),
                 "user": "admin", "action": "out", "actionType": "part_out", "partId": p_z, "qty": 30})
    logs.append({"id": f"lold-0-{sfx}", "ts": (base_ts - timedelta(days=120)).strftime("%Y-%m-%dT09:00:00Z"),
                 "user": "admin", "action": "out", "actionType": "part_out", "partId": p_old, "qty": 5})

    st["logs"] = st.get("logs", []) + logs
    hl = _lock(client, h)
    put = client.put("/api/state", headers={**hl, "X-State-Version": ver}, json=st)
    assert put.status_code == 200, put.text

    res = client.get("/api/analytics/consumption?days=90&targetDays=45&safetyPct=20", headers=h)
    assert res.status_code == 200, res.text
    data = res.json()
    by_id = {x["id"]: x for x in data["items"]}

    assert by_id[p_x]["xyz"] == "X"
    assert by_id[p_x]["cv"] == 0.0
    assert by_id[p_x]["abcXyz"] == by_id[p_x]["abc"] + "X"
    assert by_id[p_x]["avgGapDays"] is not None and by_id[p_x]["avgGapDays"] >= 14.0

    assert by_id[p_y]["xyz"] == "Y"
    assert by_id[p_y]["cv"] == 1.0
    assert by_id[p_y]["abcXyz"] == by_id[p_y]["abc"] + "Y"

    assert by_id[p_z]["xyz"] == "Z"
    assert by_id[p_z]["cv"] > 1.05
    assert by_id[p_z]["demandPattern"] == "single_burst"

    assert by_id[p_proj]["urgency"] == "project_standby"
    assert by_id[p_proj]["bomProjectCount"] == 1
    assert by_id[p_proj]["waitingDays"] >= 39
    assert data["summary"]["projectStandbyCount"] >= 1

    assert by_id[p_old]["urgency"] == "stagnant"
    assert by_id[p_old]["daysSinceLastOut"] >= 119
    assert by_id[p_old]["waitingDays"] >= 119
    assert data["summary"]["stagnantCount"] >= 1
    assert sum(data["summary"]["abcXyzCounts"].values()) == data["summary"]["activeParts"]



def test_migrate_legacy_purchase_orders_table(client):
    """Simulate a legacy purchase_orders table lacking newer columns,
    then run migrate_database() and hit Purchase + Analytics.
    (v3.8.6: the dead PO current_approver/approval_history columns are
    gone from the model, so migration no longer re-adds them.)"""
    headers = _login(client, ADMIN)
    with main.engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS purchase_orders")
        conn.exec_driver_sql(
            "CREATE TABLE purchase_orders ("
            "id INTEGER PRIMARY KEY, source_kind VARCHAR NOT NULL DEFAULT 'supply', "
            "supply_request_id INTEGER, part_id VARCHAR NOT NULL, "
            "part_code VARCHAR NOT NULL DEFAULT '', part_name VARCHAR NOT NULL DEFAULT '', "
            "unit VARCHAR NOT NULL DEFAULT '', qty_needed FLOAT NOT NULL DEFAULT 0.0, "
            "qty_ordered FLOAT NOT NULL, qty_received FLOAT NOT NULL DEFAULT 0.0, "
            "status VARCHAR NOT NULL DEFAULT 'ordered', link VARCHAR NOT NULL DEFAULT '', "
            "price FLOAT NOT NULL DEFAULT 0.0, order_date VARCHAR NOT NULL DEFAULT '', "
            "order_code VARCHAR NOT NULL DEFAULT '', source_ref TEXT NOT NULL DEFAULT '[]', "
            "requester VARCHAR NOT NULL DEFAULT '', project_name VARCHAR NOT NULL DEFAULT '', "
            "ordered_by VARCHAR NOT NULL DEFAULT '', ordered_at DATETIME, "
            "completed_by VARCHAR, completed_at DATETIME, "
            "canceled_by VARCHAR, canceled_at DATETIME, "
            "created_at DATETIME)"
        )
    main.migrate_database()
    r_po = client.get("/api/purchase-orders", headers=headers)
    assert r_po.status_code == 200, r_po.text
    r_ana = client.get("/api/analytics/consumption", headers=headers)
    assert r_ana.status_code == 200, r_ana.text
