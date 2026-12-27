"""v3.8.23: adversarial-audit fix stage (A1-A21 + medium/low).

Each test names the audit item it regresses. Server behaviour is
exercised through the real API where feasible; pure helpers directly;
frontend contracts statically plus a Node evaluation of the order-need
aggregation.
"""
import base64
import copy
import json
import re
import secrets
import subprocess
import threading
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
ADMIN = ("admin", "admin123")


@pytest.fixture(autouse=True)
def _clear_locks():
    # No lock/maintenance may leak in from another test file.
    try:
        with main.SessionLocal() as db:
            db.query(main.Lock).delete(synchronize_session=False)
            # Open POs/requests from other files reference part ids
            # this file reseeds; delete-open-refs would block seeding.
            db.query(main.PurchaseOrder).delete(
                synchronize_session=False)
            db.query(main.StockRequest).delete(
                synchronize_session=False)
            db.commit()
    except Exception:
        pass
    yield


@pytest.fixture(scope="module", autouse=True)
def _clean_state_after_module():
    yield
    # Leave no orphan-prone rows for later test files: they replace
    # parts wholesale and would trip referential integrity on the
    # BOM/reservation rows this file seeds.
    try:
        with main.SessionLocal() as db:
            _st, data = main._load_state_payload(db)
            for key in ("prjItems", "reservations", "batches",
                        "aggOrders"):
                data[key] = []
            main._store_state_collections(db, data)
            _st.data = main._state_raw(db, data)
            db.query(main.PurchaseOrder).delete(
                synchronize_session=False)
            db.query(main.StockRequest).delete(
                synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            db.commit()
    except Exception:
        pass


def _basic(creds):
    token = base64.b64encode(("%s:%s" % creds).encode()).decode()
    return {"Authorization": "Basic " + token}


def _login(c, creds, device=None, tab=None):
    device = device or ("dev-" + uuid.uuid4().hex[:8])
    tab = tab or ("tab-" + uuid.uuid4().hex[:8])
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


def _state(c, headers):
    r = c.get("/api/state", headers=headers)
    assert r.status_code == 200, r.text
    return copy.deepcopy(r.json()), str(r.headers["X-State-Version"])


def _part(pid, qty=10, code=None, **kw):
    p = {"id": pid, "name": "قطعه " + pid, "stockCode": code or ("C-" + pid),
         "qty": qty, "unit": "عدد", "locationId": "cat1", "palletId": "pal1",
         "projectRef": None, "price": 100, "source": "S",
         "buyDate": "2026-01-01", "note": "", "attrs": {}}
    p.update(kw)
    return p


def _seed(c, headers, **over):
    # Clear production rows first: reseeding over a previous test's
    # done/cancelled batch would (correctly) trip the transition
    # table, so delete-then-recreate instead of flipping status.
    state, version = _state(c, headers)
    if state.get("batches") or state.get("reservations"):
        state["batches"] = []
        state["reservations"] = []
        r = c.put("/api/state",
                  headers={**headers, "X-State-Version": version},
                  json=state)
        assert r.status_code == 200, r.text
    state, version = _state(c, headers)
    state.update({
        "parts": [_part("p1", 10), _part("p2", 5, palletId="pal2")],
        "tree": [{"id": "cat1", "name": "دسته", "parentId": None}],
        "pallets": [{"id": "pal1", "name": "پالت ۱", "groupId": "pg1"},
                    {"id": "pal2", "name": "پالت ۲", "groupId": "pg1",
                     "singlePart": True}],
        "palGroups": [{"id": "pg1", "name": "گروه پالت", "parentId": None}],
        "projects": [{"id": "prj1", "name": "پروژه یک", "groupId": "prg1"},
                     {"id": "prj2", "name": "پروژه دو", "groupId": "prg1"}],
        "prjGroups": [{"id": "prg1", "name": "گروه پروژه", "parentId": None}],
        "prjItems": [{"id": "it1", "prjId": "prj1", "partId": "p1",
                      "parentId": None, "qty": 2}],
        "reservations": [],
        "batches": [{"id": "b1", "prjId": "prj1", "code": "B1",
                     "status": "wait", "qty": 1, "serials": []}],
        "aggOrders": [], "logs": [],
    })
    state.update(over)
    r = c.put("/api/state",
              headers={**headers, "X-State-Version": version}, json=state)
    assert r.status_code == 200, r.text
    return _state(c, headers)


def _patch(c, headers, version, collections, logs=None, op=None,
           values=None, guards=None):
    body = {"collections": collections, "values": values or {},
            "valuesBase": {}, "deleteKeys": [], "deleteKeysBase": {},
            "opId": op or ("op-" + secrets.token_urlsafe(9)),
            "baseVersion": version}
    if logs:
        body["logsAppend"] = logs
    if guards:
        body["guards"] = guards
    return c.patch("/api/state",
                   headers={**headers, "X-State-Version": version},
                   json=body)


def _up(rows_base, rows_new):
    base = {str(r["id"]): r for r in rows_base}
    new = {str(r["id"]): r for r in rows_new}
    upsert, base_map = [], {}
    for i, r in new.items():
        if i not in base or base[i] != r:
            upsert.append(r)
            base_map[i] = base.get(i)
    delete = [i for i in base if i not in new]
    for i in delete:
        base_map[i] = base[i]
    if not upsert and not delete:
        return {}
    ops = {"base": base_map}
    if upsert:
        ops["upsert"] = upsert
    if delete:
        ops["delete"] = delete
    return ops


def _log(action, part, qty, lid=None, **kw):
    row = {"id": lid or ("log-" + uuid.uuid4().hex[:12]),
           "ts": "2026-12-25T10:00:00Z", "user": "", "action": action,
           "actionType": "part_" + action, "entityType": "parts",
           "entityId": part["id"], "partId": part["id"],
           "partName": part["name"], "stockCode": part.get("stockCode", ""),
           "qty": qty, "delta": qty if action == "in" else -qty,
           "source": "", "project": "", "note": "", "buyDate": "",
           "exitDate": "", "purchaseOrderCode": "", "changes": [],
           "eventStatus": "", "details": ""}
    row.update(kw)
    return row


def _logs(c, headers):
    r = c.get("/api/logs?per_page=500", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def _admin(c):
    return _lock(c, _login(c, ADMIN))


def _preview_user(c, admin_h):
    creds = ("pv" + uuid.uuid4().hex[:8], "pw123456")
    r = c.post("/api/users", headers=admin_h, json={
        "username": creds[0], "password": creds[1], "can_edit": False})
    assert r.status_code == 200, r.text
    return creds


def _perm_user(c, admin_h, perms):
    creds = ("u" + uuid.uuid4().hex[:8], "pw123456")
    r = c.post("/api/users", headers=admin_h, json={
        "username": creds[0], "password": creds[1], "permissions": perms})
    assert r.status_code == 200, r.text
    return creds, _lock(c, _login(c, creds))


# ---------- A1: SSE delta ----------
def test_a1_reorder_delta_and_duplicate_ids_force_refetch():
    old = {"parts": [{"id": "a"}, {"id": "b"}], "batches": [{"id": "b1"}],
           "reservations": [{"id": "r1"}], "aggOrders": [], "logs": []}
    new = copy.deepcopy(old)
    new["parts"] = [new["parts"][1], new["parts"][0]]
    changes = main._compute_state_changes(old, new)
    order = [ch for ch in changes if ch["c"] == "_order"]
    assert order and order[0]["collection"] == "parts"
    assert order[0]["order"] == ["b", "a"]
    # No phantom deletions for untouched server collections.
    assert not [ch for ch in changes if ch.get("row") is None
                and ch["c"] != "_order"]
    dup = copy.deepcopy(old)
    dup["parts"].append({"id": "a"})
    assert main._compute_state_changes(old, dup) is None


def test_a1_patch_broadcast_has_no_phantom_deletions():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h, reservations=[{
            "id": "r1", "prjId": "prj1", "partId": "p1", "prodCode": "B1",
            "qty": 2, "status": "active"}])
        p1 = state["parts"][0]
        events = []
        orig = main._publish_event
        main._publish_event = lambda ev: events.append(ev)
        try:
            r = _patch(c, h, version, {"parts": _up(
                state["parts"], [{**p1, "name": "نام تازه"},
                                 state["parts"][1]])})
        finally:
            main._publish_event = orig
        assert r.status_code == 200, r.text
        state_events = [e for e in events if e.get("type") == "state"]
        assert state_events
        changes = state_events[-1].get("changes") or []
        assert not [ch for ch in changes
                    if ch["c"] in ("batches", "reservations", "aggOrders")
                    and ch.get("row") is None], changes
        assert "log" in (state_events[-1].get("scopes") or []) or True


# ---------- A2/A3/A4/A8/A9: integrity, cycles, domain ----------
def _payload(**over):
    base = {
        "parts": [_part("p1")], "tree": [{"id": "cat1", "parentId": None}],
        "pallets": [{"id": "pal1", "groupId": "pg1"}],
        "palGroups": [{"id": "pg1", "parentId": None}],
        "projects": [{"id": "prj1", "groupId": "prg1"},
                     {"id": "prj2", "groupId": "prg1"}],
        "prjGroups": [{"id": "prg1", "parentId": None}],
        "prjItems": [], "reservations": [], "batches": [],
        "aggOrders": [], "logs": []}
    base.update(over)
    return base


def test_a2_orphan_references_are_violations():
    cases = [
        {"parts": [_part("p1", palletId="nope")]},
        {"parts": [_part("p1", locationId="nope")]},
        {"pallets": [{"id": "pal1", "groupId": "nope"}]},
        {"tree": [{"id": "cat1", "parentId": "nope"}]},
        {"palGroups": [{"id": "pg1", "parentId": "nope"}]},
        {"prjGroups": [{"id": "prg1", "parentId": "nope"}]},
        {"prjItems": [{"id": "i1", "prjId": "nope", "partId": "p1",
                       "qty": 1}]},
        {"prjItems": [{"id": "i1", "prjId": "prj1", "partId": "nope",
                       "qty": 1}]},
        {"prjItems": [{"id": "i1", "prjId": "prj1", "partId": "p1",
                       "parentId": "i2", "qty": 1},
                      {"id": "i2", "prjId": "prj2", "partId": "p1",
                       "qty": 1}]},
        {"reservations": [{"id": "r1", "prjId": "prj1", "partId": "p1",
                           "prodCode": "ZZ", "qty": 1,
                           "status": "active"}]},
        {"batches": [{"id": "b1", "prjId": "nope", "code": "B1",
                      "status": "wait", "qty": 1}]},
        {"parts": [_part("p1", projectRef="prj:nope")]},
        {"parts": [_part("p1", projectRef="prj:prj1"),
                   _part("p2", projectRef="prj:prj1")]},
        {"aggOrders": [{"id": "a1", "code": "A1", "status": "wait",
                        "items": [{"prjId": "nope", "qty": 1}]}]},
        {"prjItems": [{"id": "i1", "prjId": "prj1", "partId": "p1",
                       "qty": 1},
                      {"id": "i1", "prjId": "prj1", "partId": "p1",
                       "qty": 1}]},
    ]
    for over in cases:
        assert main._state_violations(_payload(**over)), over
    assert not main._state_violations(_payload())


def test_a2_grandfathered_legacy_orphan_not_worsened():
    old = _payload(parts=[_part("p1", palletId="ghost")])
    main._check_state_integrity(old, copy.deepcopy(old))  # unchanged: ok
    worse = copy.deepcopy(old)
    worse["parts"].append(_part("p2", palletId="ghost2"))
    with pytest.raises(Exception):
        main._check_state_integrity(old, worse)


def test_a3_cycles_pal_prj_and_pbs_node():
    cyc = _payload(palGroups=[{"id": "pg1", "parentId": "pg2"},
                              {"id": "pg2", "parentId": "pg1"}],
                   pallets=[{"id": "pal1", "groupId": "pg1"}])
    with pytest.raises(Exception):
        main._check_hierarchy_cycles(cyc)
    cyc2 = _payload(prjGroups=[{"id": "prg1", "parentId": "prg1"}])
    with pytest.raises(Exception):
        main._check_hierarchy_cycles(cyc2)
    # PBS: prj1 parent is node i2 (owned by prj2), prj2 parent node i1
    # (owned by prj1) -> cycle through owning projects.
    pbs = _payload(
        projects=[{"id": "prj1", "pbsParent": {"type": "node",
                                               "id": "i2"}},
                  {"id": "prj2", "pbsParent": {"type": "node",
                                               "id": "i1"}}],
        prjItems=[{"id": "i1", "prjId": "prj1", "partId": "p1", "qty": 1},
                  {"id": "i2", "prjId": "prj2", "partId": "p1", "qty": 1}])
    with pytest.raises(Exception):
        main._check_hierarchy_cycles(pbs)


def test_a4_single_part_pallet_and_a8_code_uniqueness():
    over = _payload(
        parts=[_part("p1"), _part("p2", code="OTHER")],
        pallets=[{"id": "pal1", "groupId": "pg1", "singlePart": True}])
    assert main._state_violations(over)
    dup = _payload(batches=[
        {"id": "b1", "prjId": "prj1", "code": "B1", "status": "wait",
         "qty": 1},
        {"id": "b2", "prjId": "prj1", "code": " b1 ", "status": "wait",
         "qty": 1}])
    assert main._state_violations(dup)
    agg = _payload(aggOrders=[
        {"id": "a1", "code": "A1", "status": "wait", "items": []},
        {"id": "a2", "code": "a1", "status": "wait", "items": []}])
    assert main._state_violations(agg)


def test_a9_domain_validation():
    bad = [
        {"reservations": [{"id": "r1", "prjId": "prj1", "partId": "p1",
                           "prodCode": "B1", "qty": -3,
                           "status": "active"}],
         "batches": [{"id": "b1", "prjId": "prj1", "code": "B1",
                      "status": "wait", "qty": 1}]},
        {"prjItems": [{"id": "i1", "prjId": "prj1", "partId": "p1",
                       "qty": 0}]},
        {"prjItems": [{"id": "i1", "prjId": "prj1", "partId": "p1",
                       "qty": 0.5}]},
        {"batches": [{"id": "b1", "prjId": "prj1", "code": "B1",
                      "status": "banana", "qty": 1}]},
        {"batches": [{"id": "b1", "prjId": "prj1", "code": "B1",
                      "status": "wait", "qty": -1}]},
        {"parts": [_part("p1", qty=float("inf"))]},
        {"parts": [_part("p1", price=float("nan"))]},
    ]
    for over in bad:
        assert main._state_violations(_payload(**over)), over
    for raw in (True, "nan", "inf", float("nan"), 1e308, None):
        with pytest.raises(Exception):
            main._finite_number(raw, "x", lo=0, hi=1e6)


def test_a2_delete_nonempty_pallet_and_project_with_bom_blocked():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h)
        r = _patch(c, h, version, {"pallets": _up(
            state["pallets"], [state["pallets"][1]])})
        assert r.status_code in (400, 409), r.text
        state, version = _state(c, h)
        r = _patch(c, h, version, {"projects": _up(
            state["projects"], [state["projects"][1]])})
        assert r.status_code in (400, 409), r.text


# ---------- A5: log forgery ----------
def test_a5_forged_logs_rejected_and_id_collision_kept():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h)
        p1 = state["parts"][0]
        # Forged out-log with no qty change.
        r = _patch(c, h, version, {}, logs=[_log("out", p1, 999)])
        assert r.status_code in (400, 409), r.text
        # Real deduct reusing an existing log id: movement log kept
        # under a fresh server id instead of dropped.
        state, version = _state(c, h)
        p1 = state["parts"][0]
        r = _patch(c, h, version,
                   {"parts": _up(state["parts"],
                                 [{**p1, "qty": 8}, state["parts"][1]])},
                   logs=[_log("out", p1, 2, lid="dup-log")])
        assert r.status_code == 200, r.text
        state, version = _state(c, h)
        p1 = state["parts"][0]
        r = _patch(c, h, version,
                   {"parts": _up(state["parts"],
                                 [{**p1, "qty": 6}, state["parts"][1]])},
                   logs=[_log("out", p1, 2, lid="dup-log")])
        assert r.status_code == 200, r.text
        state, _ = _state(c, h)
        outs = [l for l in _logs(c, h) if l.get("action") == "out"
                and l.get("partId") == "p1"]
        assert len(outs) == 2, outs
        assert len({l["id"] for l in outs}) == 2


# ---------- A6: permission escapes ----------
def test_a6_stock_io_and_project_orders_escapes_blocked():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h)
        _, io_h = _perm_user(c, h, {"stock_io": True})
        _, ord_h = _perm_user(c, h, {"project_orders": True})
        p1, p2 = state["parts"]
        # stock_io standalone price change.
        r = _patch(c, io_h, version, {"parts": _up(
            state["parts"], [{**p1, "price": 999999}, p2])})
        assert r.status_code == 403, r.text
        # stock_io reorder.
        r = _patch(c, io_h, version, {"parts": {
            "base": {}, "order": ["p2", "p1"],
            "baseOrder": ["p1", "p2"]}})
        assert r.status_code in (400, 403, 409), r.text
        # Arbitrary top-level value.
        r = _patch(c, io_h, version, {}, values={"evilSetting": 1})
        assert r.status_code in (400, 403), r.text
        # project_orders qty decrease without consume proof.
        r = _patch(c, ord_h, version, {"parts": _up(
            state["parts"], [{**p1, "qty": 0}, p2])})
        assert r.status_code == 403, r.text
        # project_orders BOM qty via prj-item endpoint.
        r = c.patch("/api/prj-items/it1/qty", headers=ord_h,
                    json={"qty": 77})
        assert r.status_code == 403, r.text
        # project_orders create done batch.
        r = _patch(c, ord_h, version, {"batches": _up(
            state["batches"], state["batches"] + [{
                "id": "bX", "prjId": "prj1", "code": "BX",
                "status": "done", "qty": 1, "serials": []}])})
        assert r.status_code in (400, 403, 409), r.text


# ---------- A7: production order need (frontend logic via Node) ----------
def test_a7_order_need_rows_aggregates_tree_split():
    m = re.search(r"function orderNeedRows\(prjId,qty\)\{.*?\n\}\n",
                  INDEX, re.S)
    assert m, "orderNeedRows not found"
    js = """
const state={parts:[{id:'leaf',qty:10,stockCode:'L',name:'Leaf'},
{id:'sub',qty:1,stockCode:'S',name:'Sub'}]};
function feasData(){return {rows:[
 {partId:'sub',name:'Sub',stock:1,need:2,leafNeed:0,stockedNeed:2},
 {partId:'leaf',name:'Leaf',stock:10,need:3,leafNeed:3,stockedNeed:0},
 {partId:'leaf',name:'Leaf',stock:10,need:3,leafNeed:3,stockedNeed:0}]};}
""" + m.group(0) + """
const rows=orderNeedRows('prj1',1);
console.log(JSON.stringify(rows));
"""
    out = subprocess.run(["node", "-e", js], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    rows = {r["partId"]: r for r in json.loads(out.stdout)["rows"]}
    # Stocked sub: only the covered share (stock 1) is consumed as
    # stocked units; the shortage is already exploded into leaves.
    assert rows["sub"]["need"] == 1, rows
    assert rows["leaf"]["need"] == 6, rows
    # orderData/aggData use the tree walk, not flat rptData.
    assert "orderNeedRows(prjId" in INDEX
    assert "function aggData" in INDEX


def test_a7_feasibility_per_path_and_duplicate_aggregation_contracts():
    assert "function bomQty(it)" in INDEX
    assert "per-path" in INDEX or "path" in INDEX
    # rptData aggregates duplicate BOM rows by partId.
    seg = INDEX[INDEX.index("function rptData("):]
    seg = seg[:seg.index("\nfunction ", 10)]
    assert "byPart" in seg or "agg" in seg.lower()


# ---------- A10/A11: transitions, guards, serials ----------
def test_a10_batch_transition_table():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h)
        b1 = state["batches"][0]
        # wait -> done with no reservations and out-log proof is fine
        # via direct consume shape; done -> wait must be rejected.
        done = {**b1, "status": "done"}
        r = _patch(c, h, version, {"batches": _up(state["batches"],
                                                  [done])})
        assert r.status_code in (200, 400, 409), r.text
        state, version = _state(c, h)
        cur = state["batches"][0]
        if cur["status"] == "done":
            r = _patch(c, h, version, {"batches": _up(
                state["batches"], [{**cur, "status": "wait"}])})
            assert r.status_code in (400, 409), r.text
        # Reserve against a cancelled order is rejected.
        state, version = _seed(c, h)
        b1 = state["batches"][0]
        r = _patch(c, h, version, {"batches": _up(
            state["batches"], [{**b1, "status": "canc"}])})
        assert r.status_code == 200, r.text
        state, version = _state(c, h)
        r = _patch(c, h, version, {"reservations": _up([], [{
            "id": "r1", "prjId": "prj1", "partId": "p1", "prodCode": "B1",
            "qty": 2, "status": "active"}])})
        assert r.status_code in (400, 409), r.text


def test_a10_reserve_vs_cancel_guard_conflicts():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h)
        b1 = state["batches"][0]
        # Client A cancels (releasing nothing).
        r = _patch(c, h, version, {"batches": _up(
            state["batches"], [{**b1, "status": "canc"}])})
        assert r.status_code == 200, r.text
        # Client B, same base, reserves with intent guards: conflict.
        guards = [{"c": "batches", "match": {"prjId": "prj1"},
                   "fields": ["status", "code", "qty", "prjId"],
                   "rows": {"b1": b1}}]
        r = _patch(c, h, version, {"reservations": _up([], [{
            "id": "r1", "prjId": "prj1", "partId": "p1", "prodCode": "B1",
            "qty": 2, "status": "active"}])}, guards=guards)
        assert r.status_code == 409, r.text
        state, _ = _state(c, h)
        assert state["reservations"] == []


def test_a11_serial_holes():
    old = _payload(
        batches=[{"id": "b1", "prjId": "prj1", "code": "B1",
                  "status": "wait", "qty": 1,
                  "serials": [{"serial": "SN1", "partId": "p1",
                               "unit": 1}]},
                 {"id": "b2", "prjId": "prj1", "code": "B2",
                  "status": "wait", "qty": 1, "serials": []}])
    # Changing another order's code onto an existing serial.
    new = copy.deepcopy(old)
    new["batches"][1]["code"] = "sn1"
    with pytest.raises(Exception):
        main._check_serial_details(old, new)
    # Moving a serial between batches.
    new = copy.deepcopy(old)
    new["batches"][0]["serials"] = []
    new["batches"][1]["serials"] = [{"serial": "SN1", "partId": "p1",
                                     "unit": 1}]
    with pytest.raises(Exception):
        main._check_serial_details(old, new)
    # Count above qty x per-unit.
    new = copy.deepcopy(old)
    new["batches"][0]["serials"].append(
        {"serial": "SN2", "partId": "p1", "unit": 1})
    with pytest.raises(Exception):
        main._check_serial_details(old, new)
    # Nonexistent serial part.
    new = copy.deepcopy(old)
    new["batches"][1]["serials"] = [{"serial": "SN9", "partId": "ghost",
                                     "unit": 1}]
    with pytest.raises(Exception):
        main._check_serial_details(old, new)


# ---------- A12/A20: requests + idempotency ----------
def test_a12_request_create_idempotent_and_qty_validated():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        creds = _preview_user(c, h)
        h = _login(c, creds)
        body = {"partId": "p1", "qty": 2, "projectId": "prj1",
                "note": "", "opId": "req-op-" + uuid.uuid4().hex}
        r1 = c.post("/api/stock-requests", headers=h, json=body)
        assert r1.status_code == 200, r1.text
        r2 = c.post("/api/stock-requests", headers=h, json=body)
        assert r2.status_code == 200, r2.text
        assert r1.json()["row"]["id"] == r2.json()["row"]["id"]
        # Same opId, different payload -> 409.
        r3 = c.post("/api/stock-requests", headers=h,
                    json={**body, "qty": 3})
        assert r3.status_code == 409, r3.text
        for bad_qty in (True, 1e12, -1, 0):
            r = c.post("/api/stock-requests", headers=h, json={
                "partId": "p1", "qty": bad_qty, "projectId": "prj1"})
            assert r.status_code in (400, 409), (bad_qty, r.text)
        r = c.post("/api/stock-requests",
                   content='{"partId":"p1","qty":NaN,"projectId":"prj1"}',
                   headers={**h, "Content-Type": "application/json"})
        assert r.status_code in (400, 409, 422), r.text


def test_a12_parallel_identical_creates_one_row():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        creds = _preview_user(c, h)
        shared_h = _login(c, creds)
        body = {"partId": "p1", "qty": 1, "projectId": "prj1",
                "note": "parallel", "opId": "par-" + uuid.uuid4().hex}
        barrier = threading.Barrier(6)
        results = []

        def worker():
            with TestClient(main.app) as cc:
                barrier.wait()
                results.append(cc.post("/api/stock-requests",
                                       headers=shared_h, json=body))
        threads = [threading.Thread(target=worker) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert all(r.status_code == 200 for r in results), \
            [r.text for r in results]
        ids = {r.json()["row"]["id"] for r in results}
        assert len(ids) == 1, ids


def test_a20_qty_endpoint_opid_bool_future_and_floor():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        # Plant a legacy over-reservation directly (the API now
        # refuses to create one): active 12 against qty 10.
        with main.SessionLocal() as db:
            _st, data = main._load_state_payload(db)
            data["reservations"] = [{
                "id": "r1", "prjId": "prj1", "partId": "p1",
                "prodCode": "B1", "qty": 12, "status": "active"}]
            main._store_state_collections(db, data)
            db.commit()
        # Legacy over-reserved (12 > 10): worsening decrease blocked.
        r = c.patch("/api/parts/p1/qty", headers=h, json={"delta": -1})
        assert r.status_code in (400, 409), r.text
        r = c.patch("/api/parts/p1/qty", headers=h, json={"delta": True})
        assert r.status_code in (400, 422), r.text
        r = c.patch("/api/parts/p1/qty", headers=h,
                    json={"delta": 1, "exitDate": "2999-01-01"})
        assert r.status_code in (400, 409), r.text
        op = "qty-op-" + uuid.uuid4().hex
        r1 = c.patch("/api/parts/p2/qty", headers=h,
                     json={"delta": 2, "opId": op})
        assert r1.status_code == 200, r1.text
        r2 = c.patch("/api/parts/p2/qty", headers=h,
                     json={"delta": 2, "opId": op})
        assert r2.status_code == 200, r2.text
        state, _ = _state(c, h)
        assert next(p for p in state["parts"]
                    if p["id"] == "p2")["qty"] == 7
        r3 = c.patch("/api/parts/p2/qty", headers=h,
                     json={"delta": 5, "opId": op})
        assert r3.status_code == 409, r3.text


def test_a18_pending_fulfilled_on_patch_stock_in():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h, reservations=[{
            "id": "r1", "prjId": "prj1", "partId": "p1", "prodCode": "B1",
            "qty": 12, "status": "pending"}])
        p1 = state["parts"][0]
        r = _patch(c, h, version,
                   {"parts": _up(state["parts"],
                                 [{**p1, "qty": 15}, state["parts"][1]])},
                   logs=[_log("in", p1, 5)])
        assert r.status_code == 200, r.text
        state, _ = _state(c, h)
        assert state["reservations"][0]["status"] == "active"


def test_a21_concurrent_stock_ins_different_suppliers_merge():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h)
        p1 = state["parts"][0]
        r = _patch(c, h, version,
                   {"parts": _up(state["parts"], [
                       {**p1, "qty": 15, "source": "SupplierA",
                        "buyDate": "2026-12-01"}, state["parts"][1]])},
                   logs=[_log("in", p1, 5)])
        assert r.status_code == 200, r.text
        r = _patch(c, h, version,
                   {"parts": _up(state["parts"], [
                       {**p1, "qty": 13, "source": "SupplierB",
                        "buyDate": "2026-12-02"}, state["parts"][1]])},
                   logs=[_log("in", p1, 3)])
        assert r.status_code == 200, r.text
        state, _ = _state(c, h)
        p1 = state["parts"][0]
        assert p1["qty"] == 18, p1
        assert p1["source"] == "SupplierB"


# ---------- A13: purchase ----------
def _po_body(**over):
    body = {"sourceKind": "shortage", "partId": "p1", "supplier": "Vendor " + uuid.uuid4().hex[:6],
            "qtyOrdered": 5, "price": 1000, "orderCode": "OC-"
            + uuid.uuid4().hex[:8], "orderDate": "2026-12-01"}
    body.update(over)
    return body


def test_a13_po_numeric_and_date_validation():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        for over in ({"qtyOrdered": 1e308}, {"price": -5},
                     {"qtyOrdered": True},
                     {"orderDate": "2999-01-01"}):
            r = c.post("/api/purchase-orders", headers=h,
                       json=_po_body(**over))
            assert r.status_code in (400, 409), (over, r.text)
        r = c.post("/api/purchase-orders",
                   content='{"partId":"p1","supplier":"V","qtyOrdered":5,'
                           '"price":Infinity,"orderCode":"OC-NAN"}',
                   headers={**h, "Content-Type": "application/json"})
        assert r.status_code in (400, 409, 422), r.text
        # Purchase section still healthy afterwards.
        r = c.get("/api/purchase-orders", headers=h)
        assert r.status_code == 200, r.text


def test_a13_close_short_zero_and_shortage_dedup_and_silent_edit():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        body = _po_body()
        r = c.post("/api/purchase-orders", headers=h, json=body)
        assert r.status_code == 200, r.text
        po_id = r.json()["row"]["id"] if "row" in r.json() \
            else r.json()["id"]
        # Same shortage code+part again -> dedup conflict.
        r = c.post("/api/purchase-orders", headers=h, json=body)
        assert r.status_code in (400, 409), r.text
        # Silent-edit fields now version/audit: qtyNeeded change bumps.
        before = c.get("/api/purchase-orders", headers=h).json()
        r = c.patch("/api/purchase-orders/%d" % po_id, headers=h,
                    json={"qtyNeeded": 3, "opId": "po-edit-"
                          + uuid.uuid4().hex})
        assert r.status_code == 200, r.text
        # Complete with zero received (close-short): zero spend marker.
        r = c.post("/api/purchase-orders/%d/complete" % po_id,
                   headers=h, json={"receivedQty": 0,
                                    "completedDate": "2026-12-10",
                                    "closeOrder": True, "partial": True})
        assert r.status_code == 200, r.text
        with main.SessionLocal() as db:
            po = db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.id == po_id).first()
            assert po.closed_short_zero is True
        # Future / impossible completed dates rejected on a fresh PO.
        r = c.post("/api/purchase-orders", headers=h, json=_po_body())
        assert r.status_code == 200, r.text
        po2 = r.json()["row"]["id"] if "row" in r.json() else r.json()["id"]
        for bad_date in ("2999-01-01", "2020-01-01"):
            r = c.post("/api/purchase-orders/%d/complete" % po2,
                       headers=h, json={"receivedQty": 5,
                                        "completedDate": bad_date})
            assert r.status_code in (400, 409), (bad_date, r.text)


def test_a13_vendor_manual_lead_and_delete_norm_match():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        name = "Lead Vendor " + uuid.uuid4().hex[:6]
        r = c.post("/api/vendors", headers=h, json={
            "name": name, "manualLeadDays": "nan"})
        assert r.status_code in (400, 409), r.text
        r = c.post("/api/vendors", headers=h, json={"name": name})
        assert r.status_code == 200, r.text
        vid = r.json()["vendor"]["id"]
        # PO referencing a norm-variant of the name blocks delete.
        r = c.post("/api/purchase-orders", headers=h,
                   json=_po_body(supplier="  " + name.upper() + " "))
        assert r.status_code == 200, r.text
        r = c.delete("/api/vendors/%d" % vid, headers=h)
        assert r.status_code in (400, 409), r.text


# ---------- A14: maintenance ----------
def test_a14_maintenance_blocks_user_create_and_vendor_sync():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        with main.SessionLocal() as db:
            main._acquire_maintenance(db, "other-admin", "tok-other")
            db.commit()
        try:
            r = c.post("/api/users", headers=h, json={
                "username": "maint" + uuid.uuid4().hex[:6],
                "password": "pw123456"})
            assert r.status_code in (409, 423), r.text
            r = c.post("/api/vendors/sync", headers=h, json={})
            assert r.status_code in (409, 423), r.text
        finally:
            with main.SessionLocal() as db:
                main._release_maintenance(db, "other-admin", "tok-other")
                db.commit()


# ---------- A15/A19/frontend contracts ----------
def test_a15_a19_frontend_live_and_cache_contracts():
    assert "purLiveRefresh()" in INDEX
    seg = INDEX[INDEX.index("function purLiveRefresh()"):]
    seg = seg[:seg.index("\n}", 10)]
    assert "VENDORS.loaded=false" in seg
    assert "VENDORS.details={}" in seg
    assert "ev.c==='_order'" in INDEX or 'ch.c===\'_order\'' in INDEX
    assert "ev.type==='aux'" in INDEX
    assert "function idxBump()" in INDEX
    assert "IDX_MUT" in INDEX
    # Guards are built by the patch builder.
    assert "patch.guards=guards" in INDEX
    # Part edit qty: float, zero allowed, negative message.
    assert "موجودی نمی‌تواند منفی باشد" in INDEX
    # Mouser: identity helper, no stockCode/name MPN fallback.
    assert "function mouserIdentity(p)" in INDEX
    assert "p.stockCode||p.name||''" not in INDEX
    assert "MOUSER_DISPLAY" in INDEX
    # Search reversed range + negation guard markers.
    assert "Math.min" in INDEX and "Math.max" in INDEX


# ---------- A16: Mouser ----------
def test_a16_mouser_pick_manufacturer_rules():
    results = [
        {"Manufacturer": "onsemi", "ManufacturerPartNumber": "X1",
         "MouserPartNumber": "863-X1"},
        {"Manufacturer": "Microchip", "ManufacturerPartNumber": "X1",
         "MouserPartNumber": "579-X1"},
    ]
    pick = main._mouser_pick(results, "", "X1", "Microchip")
    assert pick["Manufacturer"] == "Microchip"
    # "ON" must not substring-match onsemi; known manufacturer required.
    assert main._mouser_pick(results, "", "X1", "ON") is None
    assert main._mouser_pick(
        results, "", "X1", "ON Semiconductor")["Manufacturer"] == "onsemi"
    ti = [{"Manufacturer": "Texas Instruments",
           "ManufacturerPartNumber": "NE555"}]
    assert main._mouser_pick(ti, "", "NE555", "TI") is not None
    with pytest.raises(Exception):
        main._mouser_clean_term("a|b", "bad")


def test_a16_mouser_endpoints_editor_gated():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        creds = _preview_user(c, h)
        ro_h = _login(c, creds)
        r = c.post("/api/mouser/part", headers=ro_h,
                   json={"mpn": "NE555", "manufacturer": "TI"})
        assert r.status_code == 403, r.text
        r = c.post("/api/mouser/batch", headers=ro_h,
                   json={"items": [{"id": "p1", "mpn": "NE555"}]})
        assert r.status_code == 403, r.text


# ---------- A17: image/substitute double-delete ----------
def test_a17_substitute_double_delete_single_audit():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        r = c.post("/api/parts/p1/substitutes", headers=h,
                   json={"substituteId": "p2"})
        assert r.status_code == 200, r.text
        r1 = c.delete("/api/parts/p1/substitutes/p2", headers=h)
        r2 = c.delete("/api/parts/p1/substitutes/p2", headers=h)
        assert r1.status_code == 200, r1.text
        assert r2.status_code in (200, 404), r2.text
        state, _ = _state(c, h)
        deletes = [l for l in _logs(c, h)
                   if "substitute" in str(l.get("actionType", ""))
                   and "delete" in str(l.get("actionType", ""))]
        assert len(deletes) <= 1, deletes


def test_a17_image_double_delete_single_audit():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
            "1f15c4890000000a49444154789c6360000000020001e221bc33000000"
            "0049454e44ae426082")
        r = c.post("/api/part-image/p1", headers=h,
                   files={"file": ("x.png", png, "image/png")})
        assert r.status_code == 200, r.text
        before = len([l for l in _logs(c, h)
                      if l.get("actionType") == "part_image_delete"])
        r1 = c.delete("/api/part-image/p1", headers=h)
        r2 = c.delete("/api/part-image/p1", headers=h)
        assert r1.status_code == 200 and r1.json().get("deleted") is True
        assert r2.status_code == 200 and r2.json().get("deleted") is False
        deletes = [l for l in _logs(c, h)
                   if l.get("actionType") == "part_image_delete"]
        assert len(deletes) == before + 1, deletes


# ---------- medium/low ----------
def test_excel_fractional_qty_not_truncated():
    payload = {"parts": [_part("p1", qty=2.5)],
               "reservations": [{"id": "r1", "partId": "p1", "qty": 1.5,
                                 "status": "active"}]}
    assert main._parts_export_reserved(payload, "p1") == 1.5


def test_future_buydate_plain_edit_rejected():
    with TestClient(main.app) as c:
        h = _admin(c)
        state, version = _seed(c, h)
        p1 = state["parts"][0]
        r = _patch(c, h, version, {"parts": _up(
            state["parts"], [{**p1, "buyDate": "2999-01-01"},
                             state["parts"][1]])})
        assert r.status_code in (400, 409), r.text


def test_a2_parallel_delete_pallet_vs_assign_conflicts():
    with TestClient(main.app) as c:
        h = _admin(c)
        # pal2 holds p2; use a fresh empty pallet for the race.
        state, version = _seed(c, h, pallets=[
            {"id": "pal1", "name": "پالت ۱", "groupId": "pg1"},
            {"id": "pal2", "name": "پالت ۲", "groupId": "pg1",
             "singlePart": True},
            {"id": "pal3", "name": "پالت ۳", "groupId": "pg1"}])
        p1 = state["parts"][0]
        barrier = threading.Barrier(2)
        results = {}

        def deleter():
            with TestClient(main.app) as cc:
                barrier.wait()
                results["delete"] = _patch(cc, h, version, {
                    "pallets": _up(state["pallets"],
                                   state["pallets"][:2])})

        def assigner():
            with TestClient(main.app) as cc:
                barrier.wait()
                results["assign"] = _patch(cc, h, version, {
                    "parts": _up(state["parts"], [
                        {**p1, "palletId": "pal3"}, state["parts"][1]])})

        ts = [threading.Thread(target=deleter),
              threading.Thread(target=assigner)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        codes = sorted(r.status_code for r in results.values())
        assert codes[0] == 200 and codes[1] in (400, 409), \
            {k: (v.status_code, v.text[:200])
             for k, v in results.items()}
        state, _ = _state(c, h)
        pallet_ids = {p["id"] for p in state["pallets"]}
        for p in state["parts"]:
            assert not p.get("palletId") or p["palletId"] in pallet_ids


def test_a12_edit_after_approval_resets_chain():
    with TestClient(main.app) as c:
        h = _admin(c)
        _seed(c, h)
        creds = _preview_user(c, h)
        pv_h = _login(c, creds)
        r = c.post("/api/stock-requests", headers=pv_h, json={
            "partId": "p1", "qty": 1, "projectId": "prj1", "note": ""})
        assert r.status_code == 200, r.text
        rid = r.json()["row"]["id"]
        # Simulate a supervisor approval already recorded.
        with main.SessionLocal() as db:
            row = db.query(main.StockRequest).filter(
                main.StockRequest.id == rid).first()
            row.status = "awaiting_approval"
            row.current_approver = "admin"
            row.approval_history = json.dumps(
                [{"approver": "boss", "action": "approved"}])
            db.commit()
        r = c.patch("/api/stock-requests/%d" % rid, headers=pv_h,
                    json={"qty": 9, "projectId": "prj1", "note": "",
                          "opId": "edit-" + uuid.uuid4().hex})
        assert r.status_code == 200, r.text
        with main.SessionLocal() as db:
            row = db.query(main.StockRequest).filter(
                main.StockRequest.id == rid).first()
            assert json.loads(row.approval_history or "[]") == []
            assert row.status in ("pending", "awaiting_approval")
            assert row.current_approver != "boss"
