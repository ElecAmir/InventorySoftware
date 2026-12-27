"""v3.8.16: request pop-up notifications audit fixes.

Pins: requester-visible outcomes for approve (deduct done, supply
added_to_purchase) and cancel/reject (canceledBy recorded), mixed
deduct+supply bell labelling, admin-as-approver not stranding a
request, and edit-time stock re-checks.
"""
import json
import pathlib

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
ALI = ("v3816_ali", "viewer123")
SARA = ("v3816_sara", "viewer123")
BOSS = ("v3816_boss", "viewer123")
PART_IN = {"id": "part-v3816-in", "name": "قطعه موجود", "stockCode": "N16-IN",
           "qty": 20, "unit": "عدد", "value": "", "attrs": {}}
PART_OUT = {"id": "part-v3816-out", "name": "قطعه تمام‌شده", "stockCode": "N16-OUT",
            "qty": 0, "unit": "عدد", "value": "", "attrs": {}}
NAMES = (ALI[0], SARA[0], BOSS[0])


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None

    def clean():
        with main.SessionLocal() as db:
            db.query(main.Lock).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(
                main.StockRequest.requester.in_(NAMES)).delete(
                synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username.in_(NAMES)).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username.in_(NAMES)).delete(
                synchronize_session=False)
            if snap is not None:
                row = db.query(main.AppState).filter(main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()

    clean()
    yield
    clean()


def _basic(creds):
    import base64
    token = base64.b64encode(("%s:%s" % creds).encode()).decode()
    return {"Authorization": "Basic " + token}


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _lock(c, headers):
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


def _setup(client, admin_h):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        ids = {PART_IN["id"], PART_OUT["id"]}
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") not in ids] + [PART_IN.copy(), PART_OUT.copy()]
        data.setdefault("projects", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    for creds, approver in ((BOSS, None), (ALI, BOSS[0]), (SARA, None)):
        body = {"username": creds[0], "password": creds[1], "can_edit": False}
        if approver:
            body["approver"] = approver
        r = client.post("/api/users", auth=ADMIN, headers=admin_h, json=body)
        assert r.status_code in (200, 409), r.text


def _mine(client, creds, headers, rid):
    r = client.get("/api/stock-requests/mine", auth=creds, headers=headers)
    assert r.status_code == 200, r.text
    return next(x for x in r.json()["rows"] if x["id"] == rid)


def test_requester_outcomes_approve_and_cancel(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    ali_h = _session(client, ALI)
    boss_h = _session(client, BOSS)
    sara_h = _session(client, SARA)

    # Deduct: filed by preview user, fulfilled by admin -> status 'done'
    # (the exact status the requester pop-up must react to).
    r = client.post("/api/stock-requests", auth=ALI, headers=ali_h,
                    json={"partId": PART_IN["id"], "qty": 2, "projectId": ""})
    assert r.status_code == 200, r.text
    deduct_id = r.json()["row"]["id"]

    # Supply with approver chain: boss first, admin desk after approval.
    r = client.post("/api/supply-requests", auth=ALI, headers=ali_h,
                    json={"partId": PART_OUT["id"], "qty": 3, "projectId": ""})
    assert r.status_code == 200, r.text
    supply_id = r.json()["row"]["id"]
    assert r.json()["row"]["status"] == "awaiting_approval"
    assert r.json()["row"]["currentApprover"] == BOSS[0]

    # Supervisor sees it; admin desk does not (still in chain).
    r = client.get("/api/approvals/pending", auth=BOSS, headers=boss_h)
    assert [x["id"] for x in r.json()["rows"]] == [supply_id]
    r = client.get("/api/stock-requests", auth=ADMIN, headers=admin_h)
    assert deduct_id in [x["id"] for x in r.json()["rows"]]
    assert supply_id not in [x["id"] for x in r.json()["rows"]]

    r = client.post("/api/approvals/%d/approve" % supply_id,
                    auth=BOSS, headers=boss_h, json={})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "pending"

    # Mixed pending kinds reach the admin feed together.
    r = client.get("/api/stock-requests/new?after=0", auth=ADMIN, headers=admin_h)
    kinds = {x["id"]: x["kind"] for x in r.json()["rows"]}
    assert kinds.get(deduct_id) == "deduct"
    assert kinds.get(supply_id) == "supply"

    # Approve deduct + approve supply into purchase list.
    r = client.post("/api/stock-requests/%d/fulfill" % deduct_id,
                    auth=ADMIN, headers=_lock(client, admin_h))
    assert r.status_code == 200, r.text
    mine = _mine(client, ALI, ali_h, deduct_id)
    assert mine["status"] == "done" and mine["approvedBy"] == ADMIN[0]

    r = client.post("/api/stock-requests/%d/add-to-purchase" % supply_id,
                    auth=ADMIN, headers=_lock(client, admin_h))
    assert r.status_code == 200, r.text
    mine = _mine(client, ALI, ali_h, supply_id)
    assert mine["status"] == "added_to_purchase"
    assert mine["approvedBy"] == ADMIN[0]

    # Cancel from the purchase list notifies via canceledBy.
    r = client.post("/api/supply-requests/%d/cancel-purchase" % supply_id,
                    auth=ADMIN, headers=_lock(client, admin_h), json={})
    assert r.status_code == 200, r.text
    mine = _mine(client, ALI, ali_h, supply_id)
    assert mine["status"] == "canceled" and mine["canceledBy"] == ADMIN[0]

    # Admin cancels another user's pending deduct request.
    r = client.post("/api/stock-requests", auth=SARA, headers=sara_h,
                    json={"partId": PART_IN["id"], "qty": 1, "projectId": ""})
    assert r.status_code == 200, r.text
    sara_id = r.json()["row"]["id"]
    r = client.post("/api/stock-requests/%d/cancel" % sara_id,
                    auth=ADMIN, headers=_lock(client, admin_h))
    assert r.status_code == 200, r.text
    mine = _mine(client, SARA, sara_h, sara_id)
    assert mine["status"] == "canceled" and mine["canceledBy"] == ADMIN[0]


def test_admin_named_approver_goes_straight_to_desk(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.patch("/api/users/" + ALI[0], auth=ADMIN, headers=admin_h,
                     json={"approver": ADMIN[0]})
    assert r.status_code == 200, r.text
    ali_h = _session(client, ALI)
    r = client.post("/api/supply-requests", auth=ALI, headers=ali_h,
                    json={"partId": PART_OUT["id"], "qty": 1, "projectId": ""})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "pending"
    assert not r.json()["row"]["currentApprover"]
    feed = client.get("/api/stock-requests/new?after=0",
                      auth=ADMIN, headers=admin_h)
    assert r.json()["row"]["id"] in [x["id"] for x in feed.json()["rows"]]


def test_edit_rechecks_stock_premise(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    sara_h = _session(client, SARA)
    r = client.post("/api/supply-requests", auth=SARA, headers=sara_h,
                    json={"partId": PART_OUT["id"], "qty": 2, "projectId": ""})
    assert r.status_code == 200, r.text
    supply_id = r.json()["row"]["id"]
    # Stock arrives; editing the supply request must now be refused.
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        for p in data["parts"]:
            if p["id"] == PART_OUT["id"]:
                p["qty"] = 5
        row.data = json.dumps(data)
        db.commit()
    r = client.patch("/api/stock-requests/%d" % supply_id,
                     auth=SARA, headers=sara_h,
                     json={"qty": 3, "projectId": "", "note": ""})
    assert r.status_code == 400, r.text

    r = client.post("/api/stock-requests", auth=SARA, headers=sara_h,
                    json={"partId": PART_IN["id"], "qty": 2, "projectId": ""})
    assert r.status_code == 200, r.text
    deduct_id = r.json()["row"]["id"]
    r = client.patch("/api/stock-requests/%d" % deduct_id,
                     auth=SARA, headers=sara_h,
                     json={"qty": 999, "projectId": "", "note": ""})
    assert r.status_code == 400, r.text


def test_frontend_notification_contract():
    html = (pathlib.Path(__file__).parent.parent
            / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
    # Requester pop-up reacts to the real terminal statuses.
    assert "r.status==='done'" in html
    assert "r.status==='canceled'" in html
    assert "r.status==='added_to_purchase'" in html
    assert "MYREQ._notified[key]=1" in html
    # Mixed kinds are both named in bell label and toast.
    assert "تامین: '+faNum(supplyCount)" in html
    assert "درخواست‌های کسر و تامین جدید" in html
