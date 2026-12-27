"""Granular user permissions: DB, API enforcement, backup/restore, and UI contracts."""

import base64
import copy
import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
PAGE = Path(__file__).parents[1] / "app" / "frontend" / "index.html"


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _basic(creds):
    token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _login(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.query(main.Lock).filter(main.Lock.user == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", headers=_basic(creds))
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}, r.json()


def _lock(c, headers):
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return {**headers, "X-Edit-Token": token}, token


def _unlock(c, headers, token):
    c.delete("/api/lock/edit", headers={**headers, "X-Edit-Token": token})


def _get_state(c, headers):
    r = c.get("/api/state", headers=headers)
    assert r.status_code == 200, r.text
    return copy.deepcopy(r.json()), str(r.headers["X-State-Version"])


def _put_state(c, edit_headers, ver, payload):
    return c.put("/api/state", headers={**edit_headers, "X-State-Version": str(ver)}, json=payload)


def _create_perm_user(c, admin_h, prefix, perms):
    uname = f"{prefix}_{uuid.uuid4().hex[:6]}"
    pw = "pw123456"
    r = c.post("/api/users", headers=admin_h, json={"username": uname, "password": pw, "permissions": perms})
    assert r.status_code == 200, r.text
    return (uname, pw), r.json()


def test_admin_cannot_be_assigned_and_granular_flags_persist(client):
    admin_h, admin_login = _login(client, ADMIN)
    assert admin_login["is_admin"] is True

    # Level 1 (admin) cannot be assigned through permissions payload
    r_bad = client.post(
        "/api/users",
        headers=admin_h,
        json={"username": f"bad_{uuid.uuid4().hex[:6]}", "password": "pw123", "permissions": {"admin": True}},
    )
    assert r_bad.status_code == 400

    # Hierarchical normalization: warehouse_full -> stock_io, projects_full -> project_orders
    u_creds, created = _create_perm_user(client, admin_h, "whfull", {"warehouse_full": True})
    assert created["can_edit"] is True
    assert created["permissions"] == {
        "read_only": False,
        "stock_io": True,
        "warehouse_full": True,
        "project_orders": False,
        "projects_full": False,
    }

    # Check /api/me & login & heartbeat for non-admin user
    u_h, u_login = _login(client, u_creds)
    assert u_login["permissions"] == created["permissions"]
    me = client.get("/api/me", headers=u_h)
    assert me.status_code == 200
    assert me.json()["permissions"] == created["permissions"]

    hb = client.post("/api/session/heartbeat", headers=u_h)
    assert hb.status_code == 200
    assert hb.json()["permissions"] == created["permissions"]

    # Update user permissions to read_only -> read_only=True, can_edit=False
    r_patch = client.patch(
        f"/api/users/{u_creds[0]}",
        headers=admin_h,
        json={"permissions": {"read_only": True}},
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["can_edit"] is False
    assert r_patch.json()["permissions"]["read_only"] is True

    # Admin's own permission cannot be mutated via PATCH
    r_adm = client.patch("/api/users/admin", headers=admin_h, json={"permissions": {"read_only": True}})
    assert r_adm.status_code == 400


def test_read_only_user_blocked_from_edit_mode_and_writes(client):
    admin_h, _ = _login(client, ADMIN)
    ro_creds, _ = _create_perm_user(client, admin_h, "ro", {"read_only": True})
    ro_h, ro_login = _login(client, ro_creds)
    assert ro_login["can_edit"] is False
    assert ro_login["permissions"]["read_only"] is True

    # Cannot acquire edit lock (enter edit mode)
    assert client.post("/api/lock/edit", headers=ro_h).status_code == 403

    # Cannot PUT /api/state directly
    st, ver = _get_state(client, ro_h)
    assert client.put("/api/state", headers={**ro_h, "X-State-Version": ver}, json=st).status_code == 403


def test_stock_io_permission_boundaries(client):
    sfx = uuid.uuid4().hex[:6]
    pid = f"p_io_1_{sfx}"
    pid2 = f"p_io_2_{sfx}"
    palid = f"pal_io_1_{sfx}"
    palid2 = f"pal_io_2_{sfx}"
    prjid = f"prj_io_1_{sfx}"
    prjid2 = f"prj_io_2_{sfx}"
    rsvid = f"rsv_pend_1_{sfx}"
    bid = f"b_io_1_{sfx}"

    admin_h, _ = _login(client, ADMIN)
    admin_eh, admin_tok = _lock(client, admin_h)
    st, ver = _get_state(client, admin_h)
    part = {"id": pid, "stockCode": f"SC-IO-1-{sfx}", "name": f"Res 10k {sfx}", "value": "10k",
            "qty": 20, "unit": "عدد", "locationId": None, "palletId": palid}
    pal = {"id": palid, "name": f"Pal IO {sfx}", "groupId": None, "note": ""}
    prj = {"id": prjid, "name": f"Prj IO {sfx}", "groupId": None, "desc": ""}
    st["pallets"].append(pal)
    st["parts"].append(part)
    st["projects"].append(prj)
    st["batches"].append({"id": bid, "prjId": prjid,
                          "code": f"ORD-IO-{sfx}", "qty": 1,
                          "status": "wait"})
    st["reservations"].append({
        "id": rsvid, "prjId": prjid, "partId": pid,
        "qty": 5, "prodCode": f"ORD-IO-{sfx}", "status": "pending",
    })
    assert _put_state(client, admin_eh, ver, st).status_code == 200
    _unlock(client, admin_h, admin_tok)

    io_creds, _ = _create_perm_user(client, admin_h, "io", {"stock_io": True})
    io_h, _ = _login(client, io_creds)
    io_eh, io_tok = _lock(client, io_h)

    try:
        # 1) Allowed: Stock IN/OUT (qty + buy metadata + pending->active reservation auto-fulfil)
        cur, ver = _get_state(client, io_h)
        my_part = next(p for p in cur["parts"] if p["id"] == pid)
        my_part["qty"] = 30
        my_part["source"] = "فروشگاه تست"
        cur["logsAppend"] = [{"id": f"log-io-{sfx}", "action": "in",
                              "partId": pid, "qty": 10, "delta": 10}]
        next(r for r in cur["reservations"] if r["id"] == rsvid)["status"] = "active"
        assert _put_state(client, io_eh, ver, cur).status_code == 200

        # 2) Allowed: review & reject/fulfill deduction request
        ro_creds, _ = _create_perm_user(client, admin_h, "reqro", {"read_only": True})
        ro_h, _ = _login(client, ro_creds)
        req_r = client.post("/api/stock-requests", headers=ro_h, json={"partId": pid, "qty": 2, "projectId": prjid})
        assert req_r.status_code == 200, req_r.text
        rid = req_r.json()["row"]["id"]
        assert client.post(f"/api/stock-requests/{rid}/fulfill", headers=io_eh).status_code == 200

        # 3) Forbidden: editing part name/stockCode, adding parts, adding categories/pallets/projects/orders, images/substitutes
        cur, ver = _get_state(client, io_h)
        bad_spec = copy.deepcopy(cur)
        next(p for p in bad_spec["parts"] if p["id"] == pid)["name"] = f"Hacked {sfx}"
        assert _put_state(client, io_eh, ver, bad_spec).status_code == 403

        bad_add = copy.deepcopy(cur)
        bad_add["parts"].append({"id": pid2, "stockCode": f"SC-IO-2-{sfx}", "name": f"NewPart {sfx}", "qty": 1, "palletId": palid})
        assert _put_state(client, io_eh, ver, bad_add).status_code == 403

        bad_pal = copy.deepcopy(cur)
        bad_pal["pallets"].append({"id": palid2, "name": f"NewPal {sfx}"})
        assert _put_state(client, io_eh, ver, bad_pal).status_code == 403

        bad_prj = copy.deepcopy(cur)
        bad_prj["projects"].append({"id": prjid2, "name": f"NewPrj {sfx}"})
        assert _put_state(client, io_eh, ver, bad_prj).status_code == 403

        bad_ord = copy.deepcopy(cur)
        bad_ord["batches"].append({"id": bid, "prjId": prjid, "code": f"ORD-NEW-{sfx}", "qty": 1, "status": "wait"})
        assert _put_state(client, io_eh, ver, bad_ord).status_code == 403

        assert client.delete(f"/api/part-image/{pid}", headers=io_h).status_code == 403
        assert client.post(f"/api/parts/{pid}/substitutes", headers=io_h, json={"substituteId": "x"}).status_code == 403
    finally:
        _unlock(client, io_h, io_tok)


def test_warehouse_full_vs_projects_permissions(client):
    sfx = uuid.uuid4().hex[:6]
    cat1, cat2 = f"cat1_{sfx}", f"cat2_{sfx}"
    pal1 = f"pal1_{sfx}"
    p1 = f"p1_{sfx}"
    prj1, prj2 = f"prj1_{sfx}", f"prj2_{sfx}"
    bom1, bom2 = f"bom1_{sfx}", f"bom2_{sfx}"
    b1, b2 = f"b1_{sfx}", f"b2_{sfx}"
    r1 = f"r1_{sfx}"
    agg1 = f"agg1_{sfx}"

    admin_h, _ = _login(client, ADMIN)
    wh_creds, _ = _create_perm_user(client, admin_h, "whu", {"warehouse_full": True})
    ord_creds, _ = _create_perm_user(client, admin_h, "ordu", {"project_orders": True})
    prj_creds, _ = _create_perm_user(client, admin_h, "prju", {"projects_full": True})

    # --- Warehouse Full ---
    wh_h, _ = _login(client, wh_creds)
    wh_eh, wh_tok = _lock(client, wh_h)
    cur, ver = _get_state(client, wh_h)
    cur["tree"].append({"id": cat1, "name": f"Cat1_{sfx}", "parentId": None})
    cur["pallets"].append({"id": pal1, "name": f"Pal1_{sfx}", "groupId": None, "note": ""})
    cur["parts"].append({"id": p1, "stockCode": f"SC-W1-{sfx}", "name": f"Part W1 {sfx}", "qty": 50, "locationId": cat1, "palletId": pal1})
    assert _put_state(client, wh_eh, ver, cur).status_code == 200

    # Forbidden for warehouse_full: project & order writes
    cur, ver = _get_state(client, wh_h)
    bad_p = copy.deepcopy(cur)
    bad_p["projects"].append({"id": prj1, "name": f"NoProj_{sfx}"})
    assert _put_state(client, wh_eh, ver, bad_p).status_code == 403
    bad_b = copy.deepcopy(cur)
    bad_b["batches"].append({"id": b1, "prjId": prj1, "code": f"B1-{sfx}", "qty": 1, "status": "wait"})
    assert _put_state(client, wh_eh, ver, bad_b).status_code == 403
    _unlock(client, wh_h, wh_tok)

    # Admin seeds one project so project_orders can place orders on it
    admin_h, _ = _login(client, ADMIN)
    adm_eh, adm_tok = _lock(client, admin_h)
    cur, ver = _get_state(client, admin_h)
    cur["projects"].append({"id": prj1, "name": f"Prj Seed {sfx}", "groupId": None, "desc": ""})
    cur["prjItems"].append({"id": bom1, "prjId": prj1, "partId": p1, "qty": 2})
    assert _put_state(client, adm_eh, ver, cur).status_code == 200
    _unlock(client, admin_h, adm_tok)

    # --- Project Orders Only ---
    ord_h, _ = _login(client, ord_creds)
    ord_eh, ord_tok = _lock(client, ord_h)
    cur, ver = _get_state(client, ord_h)
    # Allowed: add/edit batch & reserve & deduct part.qty during order consume & aggOrder
    cur["batches"].append({"id": b1, "prjId": prj1, "code": f"ORD-1-{sfx}", "qty": 2, "status": "done"})
    cur["aggOrders"].append({"id": agg1, "code": f"AGG-1-{sfx}", "status": "wait", "items": [{"prjId": prj1, "qty": 1, "done": 0}]})
    next(p for p in cur["parts"] if p["id"] == p1)["qty"] = 46  # deducted by order consumption
    cur["logsAppend"] = [{"id": f"log-ord-{sfx}", "action": "out",
                          "partId": p1, "qty": 4, "delta": -4}]
    assert _put_state(client, ord_eh, ver, cur).status_code == 200

    # Forbidden for project_orders: adding/changing projects or BOM, increasing part qty, reviewing deduct requests
    cur, ver = _get_state(client, ord_h)
    bad_bom = copy.deepcopy(cur)
    bad_bom["prjItems"].append({"id": bom2, "prjId": prj1, "partId": p1, "qty": 1})
    assert _put_state(client, ord_eh, ver, bad_bom).status_code == 403

    bad_np = copy.deepcopy(cur)
    bad_np["projects"].append({"id": prj2, "name": f"NotAllowed_{sfx}"})
    assert _put_state(client, ord_eh, ver, bad_np).status_code == 403

    bad_in = copy.deepcopy(cur)
    next(p for p in bad_in["parts"] if p["id"] == p1)["qty"] = 100  # stock IN requires stock_io
    assert _put_state(client, ord_eh, ver, bad_in).status_code == 403

    ro_creds2, _ = _create_perm_user(client, admin_h, "reqro2", {"read_only": True})
    ro_h2, _ = _login(client, ro_creds2)
    req2 = client.post("/api/stock-requests", headers=ro_h2, json={"partId": p1, "qty": 1, "projectId": prj1}).json()["row"]["id"]
    assert client.post(f"/api/stock-requests/{req2}/fulfill", headers=ord_eh).status_code == 403
    _unlock(client, ord_h, ord_tok)

    # --- Projects Full ---
    prj_h, _ = _login(client, prj_creds)
    prj_eh, prj_tok = _lock(client, prj_h)
    cur, ver = _get_state(client, prj_h)
    cur["projects"].append({"id": prj2, "name": f"Full Prj {sfx}", "groupId": None, "desc": ""})
    cur["prjItems"].append({"id": bom2, "prjId": prj2, "partId": p1, "qty": 3})
    cur["batches"].append({"id": b2, "prjId": prj2, "code": f"ORD-2-{sfx}", "qty": 1, "status": "wait"})
    assert _put_state(client, prj_eh, ver, cur).status_code == 200

    # Still cannot edit warehouse tree/parts specs
    cur, ver = _get_state(client, prj_h)
    bad_cat = copy.deepcopy(cur)
    bad_cat["tree"].append({"id": cat2, "name": f"Nope_{sfx}", "parentId": None})
    assert _put_state(client, prj_eh, ver, bad_cat).status_code == 403
    _unlock(client, prj_h, prj_tok)


def test_frontend_permissions_popups_and_option_exclusion():
    html = PAGE.read_text(encoding="utf-8")
    assert "function openUserPermsModal(username)" in html
    assert "function openMyPermissionsModal()" in html
    assert "<span>دسترسی‌ها</span>" in html
    assert "مشاهدهٔ دسترسی‌ها" in html
    # Admin level must never appear inside PERM_LEVELS selectable options
    m = html.split("const PERM_LEVELS=[", 1)[1].split("];", 1)[0]
    assert "key:'admin'" not in m and 'key:"admin"' not in m
    for k in ("read_only", "stock_io", "warehouse_full", "project_orders", "projects_full"):
        assert f"key:'{k}'" in m
    # Pop-ups support backdrop left-click & ESC
    assert "onclick=\"if(event.target===this)closeUserPermsModal()\"" in html
    assert "document.addEventListener('keydown',userPermsEsc,true);" in html
    assert "onclick=\"if(event.target===this)closeModal()\"" in html


def test_supply_requests_allowed_for_non_warehouse_project_users(client):
    sfx = uuid.uuid4().hex[:6]
    p_out = f"p_out_{sfx}"
    pal_id = f"pal_s_{sfx}"
    admin_h, _ = _login(client, ADMIN)
    adm_eh, adm_tok = _lock(client, admin_h)
    cur, ver = _get_state(client, admin_h)
    cur["pallets"].append({"id": pal_id, "name": f"PalSup_{sfx}", "groupId": None, "note": ""})
    cur["parts"].append({"id": p_out, "stockCode": f"SC-OUT-{sfx}", "name": f"OutPart {sfx}", "qty": 0, "palletId": pal_id})
    assert _put_state(client, adm_eh, ver, cur).status_code == 200
    _unlock(client, admin_h, adm_tok)

    ord_creds, _ = _create_perm_user(client, admin_h, "sup_ord", {"project_orders": True})
    prj_creds, _ = _create_perm_user(client, admin_h, "sup_prj", {"projects_full": True})
    io_creds, _ = _create_perm_user(client, admin_h, "sup_io", {"stock_io": True})

    ord_h, _ = _login(client, ord_creds)
    prj_h, _ = _login(client, prj_creds)
    io_h, _ = _login(client, io_creds)

    # Project-only users without stock_io can file supply requests when available == 0
    r1 = client.post("/api/supply-requests", headers=ord_h, json={"partId": p_out, "qty": 3, "projectId": ""})
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/supply-requests", headers=prj_h, json={"partId": p_out, "qty": 2, "projectId": ""})
    assert r2.status_code == 200, r2.text

    # Users with stock_io / warehouse_full / admin still cannot file supply requests
    assert client.post("/api/supply-requests", headers=io_h, json={"partId": p_out, "qty": 1, "projectId": ""}).status_code == 403
    assert client.post("/api/supply-requests", headers=admin_h, json={"partId": p_out, "qty": 1, "projectId": ""}).status_code == 403
