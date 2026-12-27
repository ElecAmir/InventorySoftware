"""3.8.24 stage B: request notifications + order-tracking fixes.

Items 4/8/9 (floating notifications) and 5 (tracking page):
- requester float is a change notice (ack snapshot), not a permanent
  pill; dark-theme hover no longer wipes the gradient through a
  near-transparent transition frame;
- admin float gains a hover x that dismisses for the page session
  only (in-memory: reload / new tab / logout-login bring it back);
- /api/stock-requests/mine counts added_to_purchase/ordered as active
  and never lets history crowd them out; approval history is no
  longer capped to the newest 1000 rows of all users; list endpoints
  build the stock-figures map once instead of rescanning per row.
"""
import json
import os
import re
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
ALI = ("v3824b_ali", "viewer123")
SUP = ("v3824b_sup", "viewer123")
NAMES = (ALI[0], SUP[0])
INDEX = os.path.join(os.path.dirname(__file__), "..",
                     "app", "frontend", "index.html")


@pytest.fixture(scope="module")
def html():
    with open(INDEX, encoding="utf-8", newline="") as f:
        return f.read().replace("\r", "")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _basic(creds):
    import base64
    return {"Authorization": "Basic " + base64.b64encode(
        ("%s:%s" % creds).encode()).decode()}


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds, headers={"X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


@pytest.fixture(autouse=True)
def _isolate(client):
    def clean():
        with main.SessionLocal() as db:
            db.query(main.StockRequest).filter(
                main.StockRequest.requester.in_(NAMES)).delete(
                synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username.in_(NAMES)).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username.in_(NAMES)).delete(
                synchronize_session=False)
            db.commit()
    clean()
    yield
    clean()


def _make_users(client):
    admin_h = _session(client, ADMIN)
    for creds, approver in ((SUP, None), (ALI, SUP[0])):
        body = {"username": creds[0], "password": creds[1],
                "can_edit": False}
        if approver:
            body["approver"] = approver
        r = client.post("/api/users", auth=ADMIN, headers=admin_h, json=body)
        assert r.status_code in (200, 409), r.text
    return admin_h


def _seed_request(requester, status, kind="supply", mins=0, hist=None,
                  approver=None):
    with main.SessionLocal() as db:
        row = main.StockRequest(
            part_id="part-v3824b", part_code="B-1", part_name="قطعه",
            unit="عدد", qty=1, project_id="", project_name="", note="",
            requester=requester, kind=kind, status=status,
            current_approver=approver,
            approval_history=json.dumps(hist or []),
            created_at=datetime.utcnow() - timedelta(minutes=mins))
        db.add(row)
        db.commit()
        return row.id


# ==== item 5 backend: /mine active bucket ====

def test_mine_active_includes_purchase_stages_and_survives_history(client):
    _make_users(client)
    # Old active rows in every active stage...
    active_ids = {}
    for i, st in enumerate(("awaiting_approval", "pending",
                            "added_to_purchase", "ordered")):
        active_ids[st] = _seed_request(
            ALI[0], st, mins=10000 - i,
            approver=SUP[0] if st == "awaiting_approval" else None)
    # ...buried under 80 newer closed rows (history cap is 50).
    for i in range(80):
        _seed_request(ALI[0], "completed", mins=100 - i)
    ali_h = _session(client, ALI)
    r = client.get("/api/stock-requests/mine?limit=50",
                   auth=ALI, headers=ali_h)
    assert r.status_code == 200, r.text
    body = r.json()
    got = {row["id"]: row["status"] for row in body["rows"]}
    for st, rid in active_ids.items():
        assert got.get(rid) == st, (st, got)
    assert body["active"] == 4
    assert body["pastTotal"] == 80
    assert len(body["rows"]) == 54  # 4 active + 50 capped history


def test_approval_history_not_buried_by_other_users(client):
    _make_users(client)
    hist = [{"approver": SUP[0], "action": "approved",
             "at": "2026-12-26T00:00:00Z", "note": ""}]
    mine_id = _seed_request(ALI[0], "completed", mins=50000, hist=hist)
    other = [{"approver": "someone_else", "action": "approved",
              "at": "2026-12-26T00:00:00Z", "note": ""}]
    # 1100 newer chained rows for other approvers (old scan cap: 1000).
    with main.SessionLocal() as db:
        db.add_all([
            main.StockRequest(
                part_id="p", part_code="B-1", part_name="قطعه", unit="عدد",
                qty=1, project_id="", project_name="", note="",
                requester="v3824b_other", kind="supply", status="completed",
                approval_history=json.dumps(other),
                created_at=datetime.utcnow() - timedelta(minutes=i))
            for i in range(1100)])
        db.commit()
    try:
        sup_h = _session(client, SUP)
        r = client.get("/api/approvals/history", auth=SUP, headers=sup_h)
        assert r.status_code == 200, r.text
        ids = [row["id"] for row in r.json()["rows"]]
        assert mine_id in ids
    finally:
        with main.SessionLocal() as db:
            db.query(main.StockRequest).filter(
                main.StockRequest.requester == "v3824b_other").delete(
                synchronize_session=False)
            db.commit()


def test_stock_figures_map_matches_per_row_helper():
    payload = {
        "parts": [{"id": "a", "qty": 10}, {"id": "b", "qty": 3},
                  {"id": "c", "qty": "bad"}],
        "reservations": [
            {"partId": "a", "qty": 4, "status": "reserved"},
            {"partId": "a", "qty": 100, "status": "pending"},
            {"partId": "b", "qty": 5, "status": "reserved"},
        ],
    }
    stock_map = main._stock_figures_map(payload)
    for pid in ("a", "b", "c", "missing"):
        assert stock_map.get(pid, (None, None)) == \
            main._stock_request_stock(payload, pid), pid


# ==== items 4/8/9 frontend shape ====

def test_float_hover_gradient_both_themes_no_background_transition(html):
    # Dark hover restates the gradient (was: generic button:hover navy
    # + transition:all animated through a near-transparent frame).
    # 3.8.25 item 7: hover brightens through gradient stops only;
    # animating filter repainted the page (perceived shake).
    assert ".req-float:hover{background:linear-gradient" \
           "(135deg,#6f9dff,#8a6ef5);color:#fff}" in html
    assert ".my-req-float:hover{background:linear-gradient" \
           "(135deg,#10946f,#128a66);color:#fff}" in html
    assert "transition:box-shadow .15s ease;cursor:pointer;contain:layout;" in html  # v3.8.26 paint containment clipped close disc
    assert "transition:filter" not in html.split(".req-float{")[1][:700]


def test_admin_float_dismiss_x_is_session_only(html):
    assert "class=\"rf-x\"" in html
    assert "reqDismissFloat" in html
    body = re.search(r"function reqDismissFloat\(ev\)\{(.*?)\n\}", html, re.S)
    assert body and "REQ._floatDismissed=true" in body.group(1)
    assert "stopPropagation" in body.group(1)
    # In-memory only: no web storage may persist the dismissal.
    assert "_floatDismissed" not in html.split("localStorage")[1][:200] \
        if "localStorage" in html else True
    assert "sessionStorage.setItem" not in body.group(1)
    assert "localStorage.setItem" not in body.group(1)
    # Logout resets it (reload/new tab reset by construction).
    assert "REQ._floatDismissed=false" in html


def test_requester_float_is_change_notice(html):
    assert "myReqFloatAck" in html and "myReqFloatChanged" in html
    assert "MYREQ._floatAck=null" in html  # primed on login, no pill
    # Clicking acks and goes to tracking; terminal/vanished changes count.
    assert "_vanished" in html
    # Poll must not fetch approval history every 5s.
    assert "trackFetchApprovals(true,false)" in html
    # KPI/filter re-renders reuse loaded data.
    assert "renderTrackOrders({fetch:false})" in html


def test_status_text_awaiting_approval(html):
    body = re.search(r"function reqStatusText\(r\)\{(.*?)\n\}", html, re.S)
    assert body and "awaiting_approval" in body.group(1)
    assert "در انتظار تایید سرپرست" in body.group(1)
