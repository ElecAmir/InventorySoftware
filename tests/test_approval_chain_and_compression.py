"""Tests for multi-level supply approval chains, order tracking, image compression, and UI contracts."""

import base64
import io
import json
import uuid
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
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}, r.json()


def _lock(c, headers):
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}, r.json()["token"]


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        with main.SessionLocal() as db:
            max_log_id = (db.query(main.Log.id).order_by(main.Log.id.desc()).first() or (0,))[0] or 0
            max_req_id = (db.query(main.StockRequest.id).order_by(main.StockRequest.id.desc()).first() or (0,))[0] or 0
            st = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap_data = st.data if st else None
            snap_ver = st.version if st else None
        yield c
        with main.SessionLocal() as db:
            db.query(main.Log).filter(main.Log.id > max_log_id).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(main.StockRequest.id > max_req_id).delete(synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            st = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if st and snap_data is not None:
                st.data = snap_data
                st.version = snap_ver
            db.commit()
        main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)


def test_multilevel_approval_chain_and_privacy_isolation(client):
    admin_h, _ = _login(client, ADMIN)
    suffix = uuid.uuid4().hex[:6]
    uA = f"reqA_{suffix}"
    uB = f"supB_{suffix}"
    uC = f"supC_{suffix}"
    uD = f"otherD_{suffix}"
    pw = "pw123456"

    # Seed an out-of-stock part for supply request
    st_r = client.get("/api/state", headers=admin_h)
    assert st_r.status_code == 200
    state = st_r.json()
    ver = st_r.headers["X-State-Version"]
    part_id = f"part-chain-{suffix}"
    part_id2 = f"part-chain2-{suffix}"
    state.setdefault("parts", []).extend([
        {
            "id": part_id, "name": "قطعه زنجیره تایید", "stockCode": f"CH-{suffix}",
            "qty": 0, "unit": "عدد", "value": "", "attrs": {}
        },
        {
            "id": part_id2, "name": "قطعه رد زنجیره", "stockCode": f"CH2-{suffix}",
            "qty": 0, "unit": "عدد", "value": "", "attrs": {}
        },
    ])
    edit_h, tok = _lock(client, admin_h)
    put_r = client.put("/api/state", json=state, headers={**edit_h, "X-State-Version": ver})
    assert put_r.status_code == 200
    client.delete("/api/lock/edit", headers=edit_h)

    # Create C (top supervisor), B -> C, A -> B, and unrelated D
    assert client.post("/api/users", headers=admin_h, json={"username": uC, "password": pw, "permissions": {"read_only": True}}).status_code == 200
    assert client.post("/api/users", headers=admin_h, json={"username": uB, "password": pw, "permissions": {"read_only": True}, "approver": uC}).status_code == 200
    assert client.post("/api/users", headers=admin_h, json={"username": uA, "password": pw, "permissions": {"read_only": True}, "approver": uB}).status_code == 200
    assert client.post("/api/users", headers=admin_h, json={"username": uD, "password": pw, "permissions": {"read_only": True}}).status_code == 200

    # Self and circular approvers must be rejected
    assert client.patch(f"/api/users/{uA}", headers=admin_h, json={"approver": uA}).status_code == 400
    assert client.patch(f"/api/users/{uC}", headers=admin_h, json={"approver": uA}).status_code == 400

    a_h, a_login = _login(client, (uA, pw))
    assert a_login["approver"] == uB
    b_h, _ = _login(client, (uB, pw))
    c_h, _ = _login(client, (uC, pw))
    d_h, _ = _login(client, (uD, pw))

    try:
        # Step 1: A submits supply request -> goes ONLY to B first
        sup_r = client.post("/api/supply-requests", headers=a_h, json={"partId": part_id, "qty": 4, "note": "نیاز فوری"})
        assert sup_r.status_code == 200, sup_r.text
        row = sup_r.json()["row"]
        rid = row["id"]
        assert row["status"] == "awaiting_approval"
        assert row["currentApprover"] == uB

        # Admin, C, and D do NOT see it yet
        admin_desk = client.get("/api/stock-requests", headers=admin_h).json()["rows"]
        assert all(x["id"] != rid for x in admin_desk)
        assert all(x["id"] != rid for x in client.get("/api/approvals/pending", headers=c_h).json()["rows"])
        assert all(x["id"] != rid for x in client.get("/api/stock-requests/mine", headers=d_h).json()["rows"])
        assert all(x["id"] != rid for x in client.get("/api/approvals/pending", headers=d_h).json()["rows"])

        # Only B sees it in pending approvals
        b_pend = client.get("/api/approvals/pending", headers=b_h).json()["rows"]
        assert any(x["id"] == rid for x in b_pend)

        # D and C cannot approve while B holds it
        assert client.post(f"/api/approvals/{rid}/approve", headers=c_h, json={}).status_code == 403
        assert client.post(f"/api/approvals/{rid}/approve", headers=d_h, json={}).status_code == 403

        # Step 2: B approves -> routes to C
        app1 = client.post(f"/api/approvals/{rid}/approve", headers=b_h, json={"note": "مورد تایید سرپرست اول"})
        assert app1.status_code == 200, app1.text
        assert app1.json()["forwardedTo"] == uC
        assert app1.json()["row"]["status"] == "awaiting_approval"
        assert app1.json()["row"]["currentApprover"] == uC

        assert all(x["id"] != rid for x in client.get("/api/approvals/pending", headers=b_h).json()["rows"])
        assert any(x["id"] == rid for x in client.get("/api/approvals/history", headers=b_h).json()["rows"])
        assert any(x["id"] == rid for x in client.get("/api/approvals/pending", headers=c_h).json()["rows"])
        assert all(x["id"] != rid for x in client.get("/api/stock-requests", headers=admin_h).json()["rows"])

        # Step 3: C approves -> reaches Admin pending queue
        app2 = client.post(f"/api/approvals/{rid}/approve", headers=c_h, json={"note": "تایید نهایی"})
        assert app2.status_code == 200, app2.text
        assert app2.json()["forwardedTo"] == ""
        assert app2.json()["row"]["status"] == "pending"
        assert app2.json()["row"]["currentApprover"] == ""

        admin_desk2 = client.get("/api/stock-requests", headers=admin_h).json()["rows"]
        assert any(x["id"] == rid for x in admin_desk2)
        feed = client.get("/api/stock-requests/new?after=9999999", headers=admin_h).json()
        assert rid in feed["pendingIds"]

        # Step 4: Admin moves to purchase -> PO -> completes -> A's /mine reflects full chain & PO info
        edit_h, _ = _lock(client, admin_h)
        assert client.post(f"/api/stock-requests/{rid}/add-to-purchase", headers=edit_h).status_code == 200
        po_r = client.post("/api/purchase-orders", headers=edit_h, json={
            "sourceKind": "supply", "supplyRequestId": rid, "qtyOrdered": 4,
            "link": "https://example.com/part", "price": 250000,
            "orderDate": "2026-12-11T10:30", "orderCode": f"PO-CH-{suffix}"
        })
        assert po_r.status_code == 200, po_r.text
        po_id = po_r.json()["row"]["id"]
        assert client.post(f"/api/purchase-orders/{po_id}/complete", headers=edit_h, json={"receivedQty": 4}).status_code == 200
        client.delete("/api/lock/edit", headers=edit_h)

        mine = client.get("/api/stock-requests/mine", headers=a_h).json()["rows"]
        mine_row = next(x for x in mine if x["id"] == rid)
        assert mine_row["status"] == "completed"
        assert [h["approver"] for h in mine_row["approvalHistory"]] == [uB, uC]
        assert mine_row["purchaseOrder"]["orderCode"] == f"PO-CH-{suffix}"

        # Reject path test: second request rejected by B (uses zero-stock part_id2)
        sup2 = client.post("/api/supply-requests", headers=a_h, json={"partId": part_id2, "qty": 2})
        assert sup2.status_code == 200
        rid2 = sup2.json()["row"]["id"]
        rej_r = client.post(f"/api/approvals/{rid2}/reject", headers=b_h, json={"note": "نیاز نیست"})
        assert rej_r.status_code == 200
        assert rej_r.json()["row"]["status"] == "rejected"
        assert all(x["id"] != rid2 for x in client.get("/api/approvals/pending", headers=c_h).json()["rows"])
        assert all(x["id"] != rid2 for x in client.get("/api/stock-requests", headers=admin_h).json()["rows"])
    finally:
        with main.SessionLocal() as db:
            db.query(main.PurchaseOrder).filter(main.PurchaseOrder.part_id == part_id).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(main.StockRequest.requester == uA).delete(synchronize_session=False)
            db.query(main.UserSession).filter(main.UserSession.username.in_([uA, uB, uC, uD])).delete(synchronize_session=False)
            db.query(main.User).filter(main.User.username.in_([uA, uB, uC, uD])).delete(synchronize_session=False)
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if row:
                d = json.loads(row.data)
                d["parts"] = [p for p in d.get("parts", []) if p.get("id") not in (part_id, part_id2)]
                row.data = json.dumps(d)
            db.commit()


def test_part_image_compression_reduces_large_upload_size(client):
    from PIL import Image, ImageDraw
    admin_h, _ = _login(client, ADMIN)
    suffix = uuid.uuid4().hex[:6]
    pid = f"part-img-{suffix}"

    st_r = client.get("/api/state", headers=admin_h)
    state = st_r.json()
    ver = st_r.headers["X-State-Version"]
    state.setdefault("parts", []).append({"id": pid, "name": "قطعه تصویر", "stockCode": f"IMG-{suffix}", "qty": 1, "unit": "عدد"})
    edit_h, _ = _lock(client, admin_h)
    assert client.put("/api/state", json=state, headers={**edit_h, "X-State-Version": ver}).status_code == 200
    client.delete("/api/lock/edit", headers=edit_h)

    try:
        # Build a large 3000x2000 uncompressed-style RGB PNG screenshot
        im = Image.new("RGB", (3000, 2000), (240, 245, 255))
        draw = ImageDraw.Draw(im)
        for i in range(0, 3000, 40):
            draw.line([(i, 0), (3000 - i, 2000)], fill=(30 + (i % 200), 90, 200), width=4)
        buf = io.BytesIO()
        im.save(buf, "PNG", compress_level=1)
        raw_bytes = buf.getvalue()

        up = client.post(f"/api/part-image/{pid}", headers=admin_h,
                         files={"file": ("shot.png", raw_bytes, "image/png")})
        assert up.status_code == 200, up.text
        meta = up.json()
        assert meta["compressed"] is True
        assert meta["originalSize"] == len(raw_bytes)
        assert meta["size"] < len(raw_bytes)

        got = client.get(f"/api/part-image/{pid}", headers=admin_h)
        assert got.status_code == 200
        with Image.open(io.BytesIO(got.content)) as out_im:
            assert max(out_im.size) <= 2000
    finally:
        with main.SessionLocal() as db:
            db.query(main.PartImage).filter_by(part_id=pid).delete(synchronize_session=False)
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if row:
                d = json.loads(row.data)
                d["parts"] = [p for p in d.get("parts", []) if p.get("id") != pid]
                row.data = json.dumps(d)
            db.commit()


def test_ui_contracts_track_tab_pur_columns_and_desktop_notifications():
    html = PAGE.read_text(encoding="utf-8")
    assert 'id="tab-track"' in html
    assert html.index('id="tab-log"') < html.index('id="tab-track"') < html.index('id="tab-set"')
    assert 'needStock' not in html
    assert "{key:'need',label:'نیاز',num:true}" in html
    assert "{key:'stock',label:'موجودی',num:true}" in html
    assert "purColsButton()" in html
    assert "invSendDesktopNotif" in html
    assert "new Notification" in html


def test_pbs_v364_12_colors_orientation_and_autofit():
    html = PAGE.read_text(encoding="utf-8")
    for idx in range(12):
        assert f".pbs-f{idx}{{" in html
    assert ".pbs-tree.pbs-horiz" in html
    assert "function pbsFitView(" in html
    assert "function pbsToggleDir(" in html
    assert "pbs-legend" not in html
    assert "function pbsMeasureCardHeight(" in html
    assert "pbs-scroll.is-fitted" in html
