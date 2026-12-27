"""v3.8.22: parallel editing — no global edit lock, 3-way merge,
race-free stock/reservation handling, idempotency, maintenance."""
import base64
import copy
import secrets
from pathlib import Path

from fastapi.testclient import TestClient
import main

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")

ADMIN = ("admin", "admin123")
EDITOR = ("v3820_editor", "editor123")
VIEWER = ("v3820_viewer", "viewer123")


def auth(user, password):
    token = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    return {"Authorization": "Basic " + token}


def login(client, creds, device, tab):
    r = client.post("/api/login", headers={
        **auth(*creds), "X-Device-Id": device, "X-Tab-Id": tab,
        "X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {**auth(*creds), "X-Session-Id": r.json()["session_id"],
            "X-Device-Id": device, "X-Tab-Id": tab}


def edit_headers(client, headers):
    r = client.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


def ensure_user(client, admin_h, creds, can_edit):
    r = client.post("/api/users", headers=admin_h, json={
        "username": creds[0], "password": creds[1], "can_edit": can_edit})
    assert r.status_code in (200, 409), r.text


def get_state(client, headers):
    r = client.get("/api/state", headers=headers)
    assert r.status_code == 200, r.text
    return r.json(), r.headers["x-state-version"]


def seed(client, headers):
    """Two parts, no reservations; returns (state, version)."""
    state, version = get_state(client, headers)
    state = copy.deepcopy(state)
    state["parts"] = [
        {"id": "v3820-p1", "name": "قطعه یک", "stockCode": "V3820-1",
         "qty": 10, "unit": "عدد", "locationId": "", "palletId": ""},
        {"id": "v3820-p2", "name": "قطعه دو", "stockCode": "V3820-2",
         "qty": 5, "unit": "عدد", "locationId": "", "palletId": ""},
    ]
    state["reservations"] = []
    state["batches"] = [{"id": "v3820-b1", "prjId": "x", "code": "B1",
                         "status": "wait", "qty": 1, "serials": []}]
    state["aggOrders"] = []
    for key in ("tree", "pallets", "palGroups", "prjItems", "prjGroups"):
        state.setdefault(key, [])
    state["projects"] = [{"id": "x", "name": "پروژهٔ تست"}]
    state["logs"] = []
    r = client.put("/api/state", headers={**headers,
                                          "X-State-Version": version},
                   json=state)
    assert r.status_code == 200, r.text
    return get_state(client, headers)


def patch(client, headers, version, collections, logs=None, op=None):
    body = {"collections": collections, "values": {}, "valuesBase": {},
            "deleteKeys": [], "deleteKeysBase": {},
            "opId": op or ("op-" + secrets.token_urlsafe(9)),
            "baseVersion": version}
    if logs:
        body["logsAppend"] = logs
    return client.patch("/api/state", headers={
        **headers, "X-State-Version": version}, json=body)


def part(state, pid):
    return next(p for p in state["parts"] if p["id"] == pid)


def setup_two_editors(client):
    admin_h = edit_headers(client, login(client, ADMIN, "dev-3820-a", "tab-a"))
    ensure_user(client, admin_h, EDITOR, can_edit=True)
    editor_h = edit_headers(client, login(client, EDITOR, "dev-3820-e", "tab-e"))
    state, version = seed(client, admin_h)
    return admin_h, editor_h, state, version


def test_disjoint_rows_and_fields_merge():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p1, p2 = part(state, "v3820-p1"), part(state, "v3820-p2")
        # A renames p1; B (same base) renames p2 AND edits p1.note.
        r = patch(client, admin_h, version, {"parts": {
            "upsert": [{**p1, "name": "نام جدید یک"}],
            "base": {"v3820-p1": p1}}})
        assert r.status_code == 200, r.text
        r = patch(client, editor_h, version, {"parts": {
            "upsert": [{**p2, "name": "نام جدید دو"},
                       {**p1, "note": "یادداشت هم‌زمان"}],
            "base": {"v3820-p2": p2, "v3820-p1": p1}}})
        assert r.status_code == 200, r.text
        assert r.json()["merged"] is True
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["name"] == "نام جدید یک"
        assert part(fresh, "v3820-p1")["note"] == "یادداشت هم‌زمان"
        assert part(fresh, "v3820-p2")["name"] == "نام جدید دو"


def test_same_field_conflict_is_409_persian_and_loses_nothing():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p1 = part(state, "v3820-p1")
        r = patch(client, admin_h, version, {"parts": {
            "upsert": [{**p1, "name": "نام الف"}], "base": {"v3820-p1": p1}}})
        assert r.status_code == 200, r.text
        r = patch(client, editor_h, version, {"parts": {
            "upsert": [{**p1, "name": "نام ب"}], "base": {"v3820-p1": p1}}})
        assert r.status_code == 409, r.text
        assert "تعارض ویرایش هم‌زمان" in r.json()["detail"]
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["name"] == "نام الف"


def _out_log(pid, qty, before):
    return {"id": "log-" + secrets.token_urlsafe(9), "action": "out",
            "partId": pid, "qty": qty, "delta": -qty,
            "qtyBefore": before, "qtyAfter": before - qty,
            "partName": "قطعه یک", "details": "خروج موجودی"}


def test_stock_deltas_merge_and_never_go_negative():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p1 = part(state, "v3820-p1")  # qty 10
        r = patch(client, admin_h, version, {"parts": {
            "upsert": [{**p1, "qty": 7}], "base": {"v3820-p1": p1}}},
            logs=[_out_log("v3820-p1", 3, 10)])
        assert r.status_code == 200, r.text
        # B deducts 4 from the same base 10 -> merged 10-3-4 = 3.
        r = patch(client, editor_h, version, {"parts": {
            "upsert": [{**p1, "qty": 6}], "base": {"v3820-p1": p1}}},
            logs=[_out_log("v3820-p1", 4, 10)])
        assert r.status_code == 200, r.text
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["qty"] == 3
        # A third deduction of 4 from base 10 would make -1: refused.
        r = patch(client, editor_h, version, {"parts": {
            "upsert": [{**p1, "qty": 6}], "base": {"v3820-p1": p1}}},
            logs=[_out_log("v3820-p1", 4, 10)])
        assert r.status_code == 409, r.text
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["qty"] == 3


def test_absolute_qty_edit_vs_deduct_conflicts():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p1 = part(state, "v3820-p1")
        r = patch(client, admin_h, version, {"parts": {
            "upsert": [{**p1, "qty": 7}], "base": {"v3820-p1": p1}}},
            logs=[_out_log("v3820-p1", 3, 10)])
        assert r.status_code == 200, r.text
        # No stock log proof -> absolute edit cannot delta-merge.
        r = patch(client, editor_h, version, {"parts": {
            "upsert": [{**p1, "qty": 99}], "base": {"v3820-p1": p1}}})
        assert r.status_code == 409, r.text


def test_reserve_vs_deduct_never_over_reserves():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p1 = part(state, "v3820-p1")  # qty 10
        rsv = {"id": "v3820-r1", "partId": "v3820-p1", "qty": 8,
               "status": "active", "prjId": "x", "prodCode": "B1"}
        r = patch(client, admin_h, version, {"reservations": {
            "upsert": [rsv], "base": {"v3820-r1": None}}})
        assert r.status_code == 200, r.text
        # B deducts 5 from base: merged qty 5 < reserved 8 -> 409.
        r = patch(client, editor_h, version, {"parts": {
            "upsert": [{**p1, "qty": 5}], "base": {"v3820-p1": p1}}},
            logs=[_out_log("v3820-p1", 5, 10)])
        assert r.status_code == 409, r.text
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["qty"] == 10
        assert len(fresh["reservations"]) == 1


def test_delete_vs_edit_conflicts():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p2 = part(state, "v3820-p2")
        r = patch(client, admin_h, version, {"parts": {
            "upsert": [{**p2, "name": "ویرایش‌شده"}],
            "base": {"v3820-p2": p2}}})
        assert r.status_code == 200, r.text
        r = patch(client, editor_h, version, {"parts": {
            "delete": ["v3820-p2"], "base": {"v3820-p2": p2}}})
        assert r.status_code == 409, r.text
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p2")["name"] == "ویرایش‌شده"


def test_patch_retry_with_same_op_id_applies_once():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p1 = part(state, "v3820-p1")
        op = "op-" + secrets.token_urlsafe(9)
        body = {"parts": {"upsert": [{**p1, "qty": 7}],
                          "base": {"v3820-p1": p1}}}
        logs = [_out_log("v3820-p1", 3, 10)]
        r1 = patch(client, admin_h, version, body, logs=logs, op=op)
        assert r1.status_code == 200, r1.text
        r2 = patch(client, admin_h, version, body, logs=logs, op=op)
        assert r2.status_code == 200, r2.text
        assert r2.json().get("idempotentReplay") is True
        assert r2.json()["version"] == r1.json()["version"]
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["qty"] == 7


def test_fulfill_preserves_collections_and_respects_reservations():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        ensure_user(client, admin_h, VIEWER, can_edit=False)
        viewer_h = login(client, VIEWER, "dev-3820-v", "tab-v")
        # Active reservation 8 of qty 10 -> available 2.
        rsv = {"id": "v3820-r9", "partId": "v3820-p1", "qty": 8,
               "status": "active", "prjId": "x", "prodCode": "B1"}
        r = patch(client, admin_h, version, {"reservations": {
            "upsert": [rsv], "base": {"v3820-r9": None}}})
        assert r.status_code == 200, r.text
        # Viewer asks for 5: fulfill must refuse (available is 2).
        r = client.post("/api/stock-requests", headers=viewer_h,
                        json={"partId": "v3820-p1", "qty": 5})
        assert r.status_code == 200, r.text
        rid = r.json()["row"]["id"]
        r = client.post("/api/stock-requests/%d/fulfill" % rid,
                        headers=admin_h)
        assert r.status_code == 409, r.text
        # Ask for 2 instead and fulfill: collections must survive.
        r = client.post("/api/stock-requests", headers=viewer_h,
                        json={"partId": "v3820-p1", "qty": 2})
        rid2 = r.json()["row"]["id"]
        r = client.post("/api/stock-requests/%d/fulfill" % rid2,
                        headers=admin_h)
        assert r.status_code == 200, r.text
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["qty"] == 8
        assert len(fresh["reservations"]) == 1
        assert len(fresh["batches"]) == 1


def test_maintenance_blocks_other_writers_not_owner():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        r = client.post("/api/maintenance", headers=admin_h, json={})
        assert r.status_code == 200, r.text
        try:
            p1 = part(state, "v3820-p1")
            r = patch(client, editor_h, version, {"parts": {
                "upsert": [{**p1, "name": "نباید ذخیره شود"}],
                "base": {"v3820-p1": p1}}})
            assert r.status_code == 423, r.text
            # Lock-free writer (request create) is blocked too.
            ensure_user(client, admin_h, VIEWER, can_edit=False)
            viewer_h = login(client, VIEWER, "dev-3820-v", "tab-v")
            r = client.post("/api/stock-requests", headers=viewer_h,
                            json={"partId": "v3820-p1", "qty": 1})
            assert r.status_code == 423, r.text
            # Owner writes fine.
            r = patch(client, admin_h, version, {"parts": {
                "upsert": [{**p1, "name": "مالک بازیابی"}],
                "base": {"v3820-p1": p1}}})
            assert r.status_code == 200, r.text
        finally:
            r = client.delete("/api/maintenance", headers=admin_h)
            assert r.status_code == 200, r.text
        fresh, version2 = get_state(client, editor_h)
        p1 = part(fresh, "v3820-p1")
        r = patch(client, editor_h, version2, {"parts": {
            "upsert": [{**p1, "name": "بعد از بازیابی"}],
            "base": {"v3820-p1": p1}}})
        assert r.status_code == 200, r.text


def test_po_complete_retry_applies_once():
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        body = {"sourceKind": "shortage", "partId": "v3820-p1",
                "qtyOrdered": 10, "qtyNeeded": 10, "price": 1000,
                "orderDate": "2026-12-20T10:00", "orderCode": "V3820-PO",
                "opId": "op-" + secrets.token_urlsafe(9)}
        r = client.post("/api/purchase-orders", headers=admin_h, json=body)
        assert r.status_code == 200, r.text
        po_id = r.json()["row"]["id"]
        r2 = client.post("/api/purchase-orders", headers=admin_h, json=body)
        assert r2.json().get("idempotentReplay") is True
        assert r2.json()["row"]["id"] == po_id
        comp = {"receivedQty": 4, "partial": True,
                "opId": "op-" + secrets.token_urlsafe(9)}
        r = client.post("/api/purchase-orders/%d/complete" % po_id,
                        headers=admin_h, json=comp)
        assert r.status_code == 200, r.text
        r2 = client.post("/api/purchase-orders/%d/complete" % po_id,
                         headers=admin_h, json=comp)
        assert r2.status_code == 200, r2.text
        assert r2.json().get("idempotentReplay") is True
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["qty"] == 14  # 10 + 4 once


def test_frontend_parallel_markers():
    assert "valuesBase" in INDEX
    assert "patch.opId=_opId()" in INDEX
    assert "_remoteRefreshPending" in INDEX
    assert "live updates apply in edit mode too" in INDEX
    assert "/api/maintenance" in INDEX
    assert "expectedQty:(parseFloat(p.qty)||0)" in INDEX


def test_identical_concurrent_deducts_both_apply():
    # Two users deducting the SAME quantity from the same base produce
    # identical rows; they are two movements, not one (a retry carries
    # the same opId and replays). Found by the parallel race pass.
    with TestClient(main.app) as client:
        admin_h, editor_h, state, version = setup_two_editors(client)
        p1 = part(state, "v3820-p1")  # qty 10
        for headers in (admin_h, editor_h):
            r = patch(client, headers, version, {"parts": {
                "upsert": [{**p1, "qty": 7}], "base": {"v3820-p1": p1}}},
                logs=[_out_log("v3820-p1", 3, 10)])
            assert r.status_code == 200, r.text
        fresh, _ = get_state(client, admin_h)
        assert part(fresh, "v3820-p1")["qty"] == 4
