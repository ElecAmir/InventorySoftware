"""Item 11: board serial numbers for stocked sub-branches.

A serial is globally unique forever: never equal to another board's
serial (active or retired) or another order's production code; it may
equal its own order's code. Cancelling an order does not free its
serials, correcting one retires the old value, and an order carrying
serials cannot be deleted. Also: the «بردهای مونتاژ شده» category is
seeded into every database, example boards only into an empty one.
"""

import base64
import copy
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
        db.query(main.UserSession).filter_by(username=creds[0]).delete(
            synchronize_session=False)
        db.query(main.Lock).filter_by(user=creds[0]).delete(
            synchronize_session=False)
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
            max_log_id = (db.query(main.Log.id)
                          .order_by(main.Log.id.desc()).first() or (0,))[0] or 0
            st_row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap_data = st_row.data if st_row else None
            snap_ver = st_row.version if st_row else None
            # batches/reservations/aggOrders live in state_collections
            coll_snap = [(r.collection, r.seq, r.item_id, r.payload_hash,
                          r.payload)
                         for r in db.query(main.StateCollectionItem).all()]
        yield c
        with main.SessionLocal() as db:
            db.query(main.Log).filter(main.Log.id > max_log_id).delete(
                synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            db.query(main.UserSession).delete(synchronize_session=False)
            db.query(main.StateCollectionItem).delete(synchronize_session=False)
            for coll, seq, item_id, phash, payload in coll_snap:
                db.add(main.StateCollectionItem(
                    collection=coll, seq=seq, item_id=item_id,
                    payload_hash=phash, payload=payload))
            st_row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if st_row and snap_data is not None:
                st_row.data = snap_data
                st_row.version = snap_ver
            db.commit()
        main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)


def _get_state(c, adm):
    r = c.get("/api/state", headers=adm)
    assert r.status_code == 200, r.text
    return r.json(), r.headers["X-State-Version"]


def _put(c, lock, st, ver):
    return c.put("/api/state",
                 headers={**lock, "X-State-Version": ver}, json=st)


def _serial(part_id, code, serial, unit=1):
    return {"id": uuid.uuid4().hex[:10], "partId": part_id, "stockCode": code,
            "subPrjId": "x", "subName": "برد", "path": "A / برد",
            "unit": unit, "serial": serial}


def test_board_serials_globally_unique_forever(client):
    adm = _login(client, ADMIN)
    lock = _lock(client, adm)
    st, ver = _get_state(client, adm)
    # Category seeded by the server into the existing database.
    assert any(n.get("name") == "بردهای مونتاژ شده"
               for n in st.get("tree") or [])
    tag = uuid.uuid4().hex[:6]
    root, elec, pcb1, pcb2 = (f"ser-{k}-{tag}" for k in ("a", "e", "p1", "p2"))
    b1, b2, leaf = (f"ser-{k}-{tag}" for k in ("b1", "b2", "leaf"))
    st["projects"] = (st.get("projects") or []) + [
        {"id": root, "name": "پروژه A " + tag},
        {"id": elec, "name": "الکترونیک " + tag,
         "pbsParent": {"type": "project", "id": root, "qty": 1}},
        {"id": pcb1, "name": "PCB1 " + tag,
         "pbsParent": {"type": "project", "id": elec, "qty": 1}},
        {"id": pcb2, "name": "PCB2 " + tag,
         "pbsParent": {"type": "project", "id": elec, "qty": 2}},
    ]
    st["parts"] = (st.get("parts") or []) + [
        {"id": b1, "name": "برد PCB1", "value": "", "qty": 5, "unit": "عدد",
         "stockCode": "BRD1-" + tag, "locationId": "cat-assembled-boards",
         "projectRef": "prj:" + pcb1, "attrs": {}},
        {"id": b2, "name": "برد PCB2", "value": "", "qty": 5, "unit": "عدد",
         "stockCode": "BRD2-" + tag, "locationId": "cat-assembled-boards",
         "projectRef": "prj:" + pcb2, "attrs": {}},
        {"id": leaf, "name": "مقاومت", "value": "10k", "qty": 100,
         "unit": "عدد", "stockCode": "R-" + tag, "attrs": {}},
    ]
    st["prjItems"] = (st.get("prjItems") or []) + [
        {"id": "it-" + tag, "prjId": root, "partId": leaf, "qty": 1}]
    code1, code2 = "ORD1-" + tag, "ORD2-" + tag
    batch1 = {"id": "bat1-" + tag, "prjId": root, "code": code1, "qty": 1,
              "status": "wait", "date": "2026-12-20T12:00:00.000Z",
              "customer": "", "note": "", "logs": [],
              "serials": [_serial(b1, "BRD1-" + tag, "SN-" + tag + "-1"),
                          _serial(b2, "BRD2-" + tag, "SN-" + tag + "-2")],
              "retiredSerials": []}
    st["batches"] = (st.get("batches") or []) + [batch1]
    r = _put(client, lock, st, ver)
    assert r.status_code == 200, r.text
    ver = str(r.json()["version"])

    def attempt(mutate):
        st2, _v = _get_state(client, adm)
        mutate(st2)
        return _put(client, lock, st2, _v)

    # Duplicate serial in a second order -> 400, Persian, nothing stored.
    def dup(st2):
        st2["batches"].append({
            "id": "bat2-" + tag, "prjId": root, "code": code2, "qty": 1,
            "status": "wait", "date": "2026-12-21T12:00:00.000Z", "logs": [],
            "serials": [_serial(b1, "BRD1-" + tag, "sn-" + tag + "-1")]})
    r = attempt(dup)
    assert r.status_code == 400 and "تکراری" in r.json()["detail"], r.text

    # Persian-digit twin of an existing serial is the same serial.
    def dup_fa(st2):
        st2["batches"].append({
            "id": "bat2-" + tag, "prjId": root, "code": code2, "qty": 1,
            "status": "wait", "date": "2026-12-21T12:00:00.000Z", "logs": [],
            "serials": [_serial(b1, "BRD1-" + tag, "SN-" + tag + "-۱")]})
    r = attempt(dup_fa)
    assert r.status_code == 400, r.text

    # Serial equal to ANOTHER order's production code -> 400.
    def other_code(st2):
        st2["batches"].append({
            "id": "bat2-" + tag, "prjId": root, "code": code2, "qty": 1,
            "status": "wait", "date": "2026-12-21T12:00:00.000Z", "logs": [],
            "serials": [_serial(b1, "BRD1-" + tag, code1)]})
    r = attempt(other_code)
    assert r.status_code == 400 and "کد تولید" in r.json()["detail"], r.text

    # Removing an issued serial outright -> 400 (must retire it).
    def vanish(st2):
        for b in st2["batches"]:
            if b["id"] == "bat1-" + tag:
                b["serials"] = b["serials"][1:]
    r = attempt(vanish)
    assert r.status_code == 400 and "حذف نمی‌شود" in r.json()["detail"], r.text

    # Deleting the order that carries serials -> 400.
    def delete_batch(st2):
        st2["batches"] = [b for b in st2["batches"]
                          if b["id"] != "bat1-" + tag]
    r = attempt(delete_batch)
    assert r.status_code == 400, r.text

    # Correction: old serial moves to retiredSerials -> accepted...
    def correct(st2):
        for b in st2["batches"]:
            if b["id"] == "bat1-" + tag:
                old = b["serials"][0]
                b["retiredSerials"] = [dict(old)]
                b["serials"][0] = _serial(b1, "BRD1-" + tag, "SN-" + tag + "-9")
    r = attempt(correct)
    assert r.status_code == 200, r.text

    # ...and the retired serial can never be reused.
    def reuse_retired(st2):
        st2["batches"].append({
            "id": "bat2-" + tag, "prjId": root, "code": code2, "qty": 1,
            "status": "wait", "date": "2026-12-21T12:00:00.000Z", "logs": [],
            "serials": [_serial(b2, "BRD2-" + tag, "SN-" + tag + "-1")]})
    r = attempt(reuse_retired)
    assert r.status_code == 400, r.text

    # Cancelling the order does not free its serials.
    def cancel(st2):
        for b in st2["batches"]:
            if b["id"] == "bat1-" + tag:
                b["status"] = "canc"
    r = attempt(cancel)
    assert r.status_code == 200, r.text
    r = attempt(reuse_retired)
    assert r.status_code == 400, r.text

    # A serial equal to its OWN order's production code is allowed.
    def own_code(st2):
        st2["batches"].append({
            "id": "bat2-" + tag, "prjId": root, "code": code2, "qty": 1,
            "status": "wait", "date": "2026-12-21T12:00:00.000Z", "logs": [],
            "serials": [_serial(b1, "BRD1-" + tag, code2)]})
    r = attempt(own_code)
    assert r.status_code == 200, r.text

    # Malformed serial entry -> 400.
    def malformed(st2):
        for b in st2["batches"]:
            if b["id"] == "bat1-" + tag:
                b["serials"] = b["serials"] + [{"serial": "  "}]
    r = attempt(malformed)
    assert r.status_code == 400, r.text

    # Persisted shape survives a reload.
    st3, _ = _get_state(client, adm)
    saved = next(b for b in st3["batches"] if b["id"] == "bat1-" + tag)
    assert [s["serial"] for s in saved["serials"]] == ["SN-" + tag + "-9", "SN-" + tag + "-2"]
    assert [s["serial"] for s in saved["retiredSerials"]] == ["SN-" + tag + "-1"]
    assert saved["status"] == "canc"


def test_serial_frontend_contracts():
    html = PAGE.read_text(encoding="utf-8")
    for tok in ("openSerialsModal", "stockedBranchesForOrder",
                "serialPatternFill", "partSerialHistory",
                "بردهای مونتاژ شده", "سریال بردها", "سریال نامبر بردها"):
        assert tok in html, tok
