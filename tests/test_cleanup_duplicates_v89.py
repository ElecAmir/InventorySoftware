"""v89 duplicate cleanup: startup migration + cleaning script contract.

Seeds a DB with the exact duplicate rows from the live v88 database
(12 `test-part-activity` / `T-ACT-1` parts and 8 prjItems rows for part
`d3d4997aa34` in project `59gju2bzo69`), then asserts the startup
migration in main.migrate_database() removes exactly those rows — and
nothing else — and that a second start deletes nothing further.

Runs against the hermetic DB from conftest.py; production inventory.db
is never opened. The AppState row is restored after each test so other
suites' counts stay intact.
"""
import copy
import json

import pytest
from fastapi.testclient import TestClient

import main

TEST_PART = {"id": "test-part-activity", "name": "قطعهٔ آزمایشی",
             "stockCode": "T-ACT-1", "qty": 3, "unit": "عدد",
             "value": "تغییر مقدار", "attrs": {}}
REAL_PART = {"id": "d3d4997aa34", "name": "مقاومت 150kΩ 1206 — RC1206J-154L",
             "stockCode": "R-1206-154", "qty": 80, "unit": "عدد", "attrs": {}}
DUP_PROJECT = "59gju2bzo69"


def _dup_bom_row(i):
    return {"id": "dup-bom-%d" % i, "prjId": DUP_PROJECT,
            "partId": "d3d4997aa34", "qty": 1, "note": "", "manual": False}


def _seed_dirty(db):
    """Inject the v88 duplicates plus the rows that must survive."""
    row = db.query(main.AppState).filter(main.AppState.id == 1).first()
    assert row is not None
    data = json.loads(row.data)
    data.setdefault("parts", []).extend(copy.deepcopy(TEST_PART) for _ in range(12))
    data["parts"].append(copy.deepcopy(REAL_PART))
    data.setdefault("prjItems", []).extend(_dup_bom_row(i) for i in range(8))
    # Same part, other projects: must survive.
    for i, prj in enumerate(("other-prj-1", "other-prj-2")):
        data["prjItems"].append({"id": "keep-bom-%d" % i, "prjId": prj,
                                 "partId": "d3d4997aa34", "qty": 5})
    # Active reservation on the real part: references the part, not the
    # deleted BOM rows, so it must survive untouched.
    data.setdefault("reservations", []).append(
        {"id": "keep-res-1", "prjId": DUP_PROJECT, "partId": "d3d4997aa34",
         "qty": 8, "purpose": "تولید ۱× تست", "status": "active"})
    # Historical log entries naming the test part: audit history, keep.
    data.setdefault("logs", []).append(
        {"id": "keep-log-1", "action": "add", "entityId": "test-part-activity",
         "partId": "test-part-activity", "details": "افزودن قطعه — قطعه: قطعهٔ آزمایشی"})
    row.data = json.dumps(data, ensure_ascii=False)
    db.commit()
    main._STATE_CACHE = {"version": None, "data": None}
    return data


def _read_state(db):
    row = db.query(main.AppState).filter(main.AppState.id == 1).first()
    return json.loads(row.data)


@pytest.fixture(autouse=True)
def _isolate():
    main._STATE_CACHE = {"version": None, "data": None}
    main.migrate_database()
    with main.SessionLocal() as db:
        main.seed_data(db)
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row is not None else None
    yield
    main._STATE_CACHE = {"version": None, "data": None}
    with main.SessionLocal() as db:
        if snap is not None:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if row is not None:
                row.data, row.version = snap
        db.commit()


def test_migration_removes_only_the_duplicates():
    with main.SessionLocal() as db:
        before = _seed_dirty(db)
        n_parts = len(before["parts"])
        n_items = len(before["prjItems"])
    main.migrate_database()
    with main.SessionLocal() as db:
        after = _read_state(db)
    assert len(after["parts"]) == n_parts - 12
    assert len(after["prjItems"]) == n_items - 8
    assert not [p for p in after["parts"]
                if p.get("id") == "test-part-activity"
                and p.get("stockCode") == "T-ACT-1"]
    assert not [r for r in after["prjItems"]
                if r.get("partId") == "d3d4997aa34" and r.get("prjId") == DUP_PROJECT]
    # The real part, its other-project BOM rows, the reservation and the
    # historical log entry all survive.
    assert [p for p in after["parts"] if p.get("id") == "d3d4997aa34"]
    assert len([r for r in after["prjItems"]
                if r.get("partId") == "d3d4997aa34"]) == 2
    assert [r for r in after["reservations"] if r.get("id") == "keep-res-1"]
    with main.SessionLocal() as db:
        assert [l for l in main._warehouse_log_payloads(db)
                if l.get("id") == "keep-log-1"]
    # The restore rule now passes: no duplicate / empty stock code.
    codes = [str(p.get("stockCode") or "").strip() for p in after["parts"]]
    assert all(codes) and len(set(codes)) == len(codes)


def test_migration_is_idempotent():
    with main.SessionLocal() as db:
        _seed_dirty(db)
    main.migrate_database()
    with main.SessionLocal() as db:
        first = _read_state(db)
    main.migrate_database()
    with main.SessionLocal() as db:
        second = _read_state(db)
    assert second == first  # second start deletes nothing further


def _login(client):
    import base64
    token = base64.b64encode(b"admin:admin123").decode("ascii")
    headers = {"Authorization": "Basic " + token,
               "X-Takeover": "true"}
    r = client.post("/api/login", headers=headers, json={})
    assert r.status_code == 200, r.text
    headers["X-Session-Id"] = r.json()["session_id"]
    return headers


def test_migration_runs_on_server_start():
    # Bootstrap once so a state row exists, then plant the duplicates and
    # start the app: the lifespan migration must clean them before the
    # first request is served. A second boot must change nothing.
    with TestClient(main.app):
        pass
    with main.SessionLocal() as db:
        _seed_dirty(db)
    with TestClient(main.app) as client:
        headers = _login(client)
        r = client.get("/api/state", headers=headers)
        assert r.status_code == 200, r.text
        state = r.json()
        assert not [p for p in state["parts"]
                    if p.get("id") == "test-part-activity"]
        assert not [x for x in state["prjItems"]
                    if x.get("partId") == "d3d4997aa34"
                    and x.get("prjId") == DUP_PROJECT]
        assert [p for p in state["parts"] if p.get("id") == "d3d4997aa34"]
        snap = json.dumps(state, ensure_ascii=False, sort_keys=True)
    with TestClient(main.app) as client:
        headers = _login(client)
        r = client.get("/api/state", headers=headers)
        assert r.status_code == 200, r.text
        assert json.dumps(r.json(), ensure_ascii=False, sort_keys=True) == snap
