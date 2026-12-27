"""v88 state/save/restore/history regressions (FIX worker A1).

Covers A1 (missing collection wipes the warehouse), A2 (NaN/Infinity save
bricks GET /api/state forever), A3 (server-tables restore 500s on rejected /
cancelled requests), A4 (restore kills the operator's own session), A8
(duplicate part ids, grandfathered), A13 (licence + legacy history groups),
A14-minimal (failed mid-restore leaves a detectable state), A15 (restore
fabricates ~1,000 synthetic audit events), A24 (array-mode history ignores
group/q), A34 (backup from a machine with a different admin name).

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened. Every test restores the tables it touched (AppState, Log,
User, UserSession, StockRequest, Lock) so other suites' counts stay intact.
"""
import base64
import copy
import json
from datetime import datetime

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("v88-req-viewer", "viewer123")
PART = {"id": "v88-part-req", "name": "قطعه تست بازیابی", "stockCode": "V88-1",
        "qty": 40, "unit": "عدد", "value": "", "attrs": {}}


@pytest.fixture()
def client():
    # raise_server_exceptions=False: a poisoned GET must surface as a 500
    # response here, not as a re-raised server exception.
    with TestClient(main.app, raise_server_exceptions=False) as c:
        yield c


_SNAP_MODELS = (main.Log, main.User, main.UserSession, main.StockRequest, main.Lock)


def _dump(db, model):
    cols = [c.key for c in model.__table__.columns]
    return [{c: getattr(r, c) for c in cols} for r in db.query(model).all()]


@pytest.fixture(autouse=True)
def _isolate(client):
    # The log/state snapshot caches are keyed by version number only, so a
    # rewound version could otherwise serve another database's rows (the
    # same hazard test_logs_api's clean_state guards against).
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    main._STATE_CACHE = {"version": None, "data": None}
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap_state = (row.data, row.version) if row is not None else None
        snap = {m: _dump(db, m) for m in _SNAP_MODELS}
    yield
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    main._STATE_CACHE = {"version": None, "data": None}
    with main.SessionLocal() as db:
        if snap_state is not None:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            if row is not None:
                row.data, row.version = snap_state
        for m in _SNAP_MODELS:
            db.query(m).delete(synchronize_session=False)
            for d in snap[m]:
                db.add(m(**d))
        db.commit()


def _basic(creds):
    token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _login(c, creds=ADMIN):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _edit_headers(c, headers):
    state = c.get("/api/state", headers=headers)
    assert state.status_code == 200, state.text
    lock = c.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    return edit


def _full_state(c, headers):
    """A complete save payload (all _STATE_LIST_KEYS), as the client sends."""
    r = c.get("/api/state", headers=headers)
    assert r.status_code == 200, r.text
    data = r.json()
    for key in main._STATE_LIST_KEYS:
        data.setdefault(key, [])
    data["logs"] = []
    return data


def _set_stored_parts(parts):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = parts
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()


def _stored_data():
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        return json.loads(row.data), row.version


# ==== A1: a missing collection must never mean "delete everything" ====

def test_put_empty_state_is_rejected_and_changes_nothing(client):
    admin_h = _login(client)
    edit = _edit_headers(client, admin_h)
    _, version_before = _stored_data()
    r = client.put("/api/state", json={}, headers=edit)
    assert r.status_code == 400, r.text
    _, version_after = _stored_data()
    assert version_after == version_before


@pytest.mark.parametrize("missing", [k for k in main._STATE_LIST_KEYS if k != "logs"])
def test_put_missing_any_single_collection_is_rejected(client, missing):
    admin_h = _login(client)
    edit = _edit_headers(client, admin_h)
    payload = _full_state(client, admin_h)
    del payload[missing]
    r = client.put("/api/state", json=payload, headers=edit)
    assert r.status_code == 400, r.text
    assert missing in r.text or "نامعتبر" in r.text


# ==== A2: NaN / Infinity must be rejected on save, and must not poison GET ====

def test_put_nan_infinity_and_nested_nan_are_rejected(client):
    admin_h = _login(client)
    edit = _edit_headers(client, admin_h)
    _, version_before = _stored_data()
    bad_payloads = [
        [{"id": "v88-nan", "name": "x", "qty": float("nan")}],
        [{"id": "v88-inf", "name": "x", "qty": float("inf")}],
        [{"id": "v88-neginf", "name": "x", "qty": float("-inf")}],
        # Not just `qty`: a non-finite float anywhere in the payload.
        [{"id": "v88-attr", "name": "x", "qty": 1, "attrs": {"w": float("nan")}}],
    ]
    for parts in bad_payloads:
        payload = _full_state(client, admin_h)
        payload["parts"] = parts
        # Raw JSON with real NaN/Infinity tokens, as a browser would send.
        raw = json.dumps(payload)
        assert "NaN" in raw or "Infinity" in raw
        r = client.put("/api/state", content=raw, headers={
            **edit, "Content-Type": "application/json"})
        assert r.status_code == 400, (parts, r.text)
    _, version_after = _stored_data()
    assert version_after == version_before


def test_validate_state_payload_rejects_nonfinite_directly():
    base = {key: [] for key in main._STATE_LIST_KEYS}
    base["parts"] = [{"id": "x", "qty": 1e999}]  # json decodes 1e999 to inf
    with pytest.raises(HTTPException) as ei:
        main._validate_state_payload(base, {})
    assert ei.value.status_code == 400


def _poison_repair_cycle(client, admin_h, poison_qty):
    """Poison the stored JSON, GET (500), repair in place, GET (200)."""
    _set_stored_parts([{"id": "v88-poison", "name": "x", "qty": 3}])
    r = client.get("/api/state", headers=admin_h)
    assert r.status_code == 200, r.text  # primes the cache with clean data
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [{"id": "v88-poison", "name": "x", "qty": poison_qty}]
        row.data = json.dumps(data)  # emits NaN / Infinity tokens
        row.version = (row.version or 0) + 1
        db.commit()
    r = client.get("/api/state", headers=admin_h)
    assert r.status_code == 500, r.text
    # Repair the DB in place WITHOUT bumping the version: on the old code the
    # poisoned dict stayed cached and this GET kept failing forever.
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [{"id": "v88-poison", "name": "x", "qty": 3}]
        row.data = json.dumps(data)
        db.commit()
    r = client.get("/api/state", headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json()["parts"][0]["qty"] == 3


def test_get_state_recovers_after_nan_repair(client):
    admin_h = _login(client)
    _poison_repair_cycle(client, admin_h, float("nan"))


def test_get_state_recovers_after_infinity_repair(client):
    admin_h = _login(client)
    _poison_repair_cycle(client, admin_h, float("inf"))


# ==== A3: server-tables restore with rejected / cancelled / done requests ====

def _setup_requests(client, admin_h):
    _set_stored_parts([dict(PART)])
    for creds in (VIEWER,):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1],
                              "can_edit": False})
        assert r.status_code in (200, 409), r.text
    viewer_h = _login(client, VIEWER)
    ids = {}
    for label in ("reject", "cancel", "done"):
        r = client.post("/api/stock-requests", auth=VIEWER, headers=viewer_h,
                        json={"partId": PART["id"], "qty": 2, "projectId": "",
                              "note": "v88-" + label})
        assert r.status_code == 200, r.text
        ids[label] = r.json()["row"]["id"]
    # (v89: reviewer actions need the caller's own edit lock; the
    # owner's own cancel below needs none.)
    admin_lock = _edit_headers(client, admin_h)
    r = client.post("/api/stock-requests/%d/reject" % ids["reject"],
                    auth=ADMIN, headers=admin_lock)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "rejected"
    assert r.json()["row"]["rejectedAt"]
    r = client.post("/api/stock-requests/%d/cancel" % ids["cancel"],
                    auth=VIEWER, headers=viewer_h)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "canceled"
    assert r.json()["row"]["canceledAt"]
    r = client.post("/api/stock-requests/%d/fulfill" % ids["done"],
                    auth=ADMIN, headers=admin_lock)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["status"] == "done"
    return ids


def test_server_tables_roundtrip_with_rejected_cancelled_done_requests(client):
    admin_h = _login(client)
    ids = _setup_requests(client, admin_h)
    export = client.get("/api/backup/server-tables", auth=ADMIN, headers=admin_h)
    assert export.status_code == 200, export.text
    by_id = {x["id"]: x for x in export.json()["stock_requests"]}
    assert by_id[ids["reject"]]["status"] == "rejected"
    assert by_id[ids["reject"]]["rejected_at"]
    assert by_id[ids["cancel"]]["status"] == "canceled"
    assert by_id[ids["cancel"]]["canceled_at"]
    assert by_id[ids["done"]]["status"] == "done"
    with main.SessionLocal() as db:
        db.query(main.StockRequest).filter(
            main.StockRequest.id.in_(list(ids.values()))).delete(
                synchronize_session=False)
        db.commit()
    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h,
                   json={"tables": export.json()})
    assert r.status_code == 200, r.text  # old code: 500 on rejected_at/canceled_at
    with main.SessionLocal() as db:
        rows = {x.id: x for x in db.query(main.StockRequest).filter(
            main.StockRequest.id.in_(list(ids.values()))).all()}
    assert rows[ids["reject"]].status == "rejected"
    assert rows[ids["reject"]].rejected_at is not None
    assert rows[ids["cancel"]].status == "canceled"
    assert rows[ids["cancel"]].canceled_at is not None
    assert rows[ids["done"]].status == "done"


# ==== A4: a restore must not kill the operator's own session ====

def test_server_tables_restore_preserves_caller_session(client):
    admin_h = _login(client)
    sid = admin_h["X-Session-Id"]
    export = client.get("/api/backup/server-tables", auth=ADMIN, headers=admin_h).json()
    assert any(s["id"] == sid for s in export["user_sessions"])
    tables = copy.deepcopy(export)
    # A backup exported before this session existed carries no row for it.
    tables["user_sessions"] = [s for s in export["user_sessions"] if s["id"] != sid]
    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h,
                   json={"tables": tables})
    assert r.status_code == 200, r.text
    assert r.json().get("session_preserved") is True
    # The very next call with the SAME session id must still work.
    beat = client.post("/api/session/heartbeat", auth=ADMIN, headers=admin_h)
    assert beat.status_code == 200, beat.text
    with main.SessionLocal() as db:
        assert db.query(main.UserSession).filter_by(id=sid).one_or_none() is not None
        assert db.query(main.UserSession).count() == len(export["user_sessions"])


# ==== A8: duplicate ids — grandfather stored ones, reject new ones ====

def test_duplicate_part_ids_grandfathered_but_new_ones_rejected(client):
    admin_h = _login(client)
    dup = {"id": "test-part-activity", "name": "فعالیت تست", "qty": 1}
    _set_stored_parts([dict(dup) for _ in range(12)])
    # The live DB already has these 12 identical rows: saving them again
    # must keep working.
    edit = _edit_headers(client, admin_h)
    payload = _full_state(client, admin_h)
    assert len(payload["parts"]) == 12
    r = client.put("/api/state", json=payload, headers=edit)
    assert r.status_code == 200, r.text
    # A 13th row with the same id is a NEW duplicate: reject.
    edit = _edit_headers(client, admin_h)
    payload = _full_state(client, admin_h)
    payload["parts"] = payload["parts"] + [dict(dup)]
    r = client.put("/api/state", json=payload, headers=edit)
    assert r.status_code == 400, r.text
    # A fresh id duplicated twice where the stored state has none: reject.
    edit = _edit_headers(client, admin_h)
    payload = _full_state(client, admin_h)
    payload["parts"] = payload["parts"] + [
        {"id": "v88-fresh-dup", "name": "a", "qty": 1},
        {"id": "v88-fresh-dup", "name": "b", "qty": 2},
    ]
    r = client.put("/api/state", json=payload, headers=edit)
    assert r.status_code == 400, r.text
    # Deleting one of the grandfathered rows is fine.
    edit = _edit_headers(client, admin_h)
    payload = _full_state(client, admin_h)
    payload["parts"] = payload["parts"][:-1]
    assert len(payload["parts"]) == 11
    r = client.put("/api/state", json=payload, headers=edit)
    assert r.status_code == 200, r.text


# ==== A13: licence + legacy history groups ====

def _seed_history_rows():
    now = datetime.utcnow()
    rows = [
        ("license_trial_start", "v88-lic-trial"),
        ("license_activate", "v88-lic-activate"),
        ("license_revoke", "v88-lic-revoke"),
        ("test_clock", "v88-legacy-clock"),
        ("user_update", "v88-legacy-user"),
        ("history_restored", "v88-legacy-history"),
        ("login", "v88-session-login"),
    ]
    with main.SessionLocal() as db:
        for action, tag in rows:
            db.add(main.Log(user="admin", action_type=action, details=tag,
                            timestamp=now))
        db.commit()
    return rows


def _v88_tags(rows):
    return {r["details"] for r in rows if (r.get("details") or "").startswith("v88-")}


def test_history_license_and_legacy_groups(client):
    admin_h = _login(client)
    _seed_history_rows()
    base = {"page": 1, "per_page": 50}
    r = client.get("/api/history", params={**base, "group": "all"},
                   headers=admin_h)
    assert r.status_code == 200, r.text
    tags = _v88_tags(r.json()["rows"])
    assert {"v88-lic-trial", "v88-lic-activate", "v88-lic-revoke",
            "v88-legacy-clock", "v88-legacy-user", "v88-legacy-history",
            "v88-session-login"} <= tags
    r = client.get("/api/history", params={**base, "group": "license"},
                   headers=admin_h)
    assert r.status_code == 200, r.text
    assert _v88_tags(r.json()["rows"]) == {
        "v88-lic-trial", "v88-lic-activate", "v88-lic-revoke"}
    r = client.get("/api/history", params={**base, "group": "legacy"},
                   headers=admin_h)
    assert r.status_code == 200, r.text
    assert _v88_tags(r.json()["rows"]) == {
        "v88-legacy-clock", "v88-legacy-user", "v88-legacy-history"}
    r = client.get("/api/history", params={**base, "group": "session"},
                   headers=admin_h)
    assert r.status_code == 200, r.text
    assert "v88-session-login" in _v88_tags(r.json()["rows"])
    assert not ({"v88-lic-trial", "v88-lic-activate", "v88-lic-revoke"}
                & _v88_tags(r.json()["rows"]))


# ==== A24: array mode must honour group/q like the paged view ====

def test_history_array_mode_applies_group_and_search(client):
    admin_h = _login(client)
    _seed_history_rows()
    r = client.get("/api/history", params={"limit": 100, "group": "session"},
                   headers=admin_h)
    assert r.status_code == 200, r.text
    assert isinstance(r.json(), list)
    assert r.json(), "array mode returned nothing at all"
    assert all(x["action_type"] in main.HISTORY_GROUPS["session"]
               for x in r.json())
    r = client.get("/api/history",
                   params={"limit": 100, "q": "v88-lic-activate"},
                   headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json(), "array mode search returned nothing"
    assert all("v88-lic-activate" in (x["details"] or "") for x in r.json())


# ==== A15: a restore logs ONE event, not a diff storm ====

def test_restore_logs_single_event_not_diff_storm(client):
    admin_h = _login(client)
    _set_stored_parts([])
    edit = _edit_headers(client, admin_h)
    payload = _full_state(client, admin_h)
    payload["parts"] = [{"id": "v88-old-%02d" % i, "name": "قدیمی %d" % i, "qty": 1}
                        for i in range(20)]
    r = client.put("/api/state", json=payload, headers=edit)
    assert r.status_code == 200, r.text
    edit = _edit_headers(client, admin_h)
    restore = _full_state(client, admin_h)
    assert len(restore["parts"]) == 20
    restore["parts"] = [{"id": "v88-new-%02d" % i, "name": "جدید %d" % i, "qty": 1}
                        for i in range(20)]
    backup_logs = [
        {"id": "v88-bk-1", "ts": "2026-01-01T00:00:00Z", "user": "admin",
         "action": "in", "actionType": "part_add", "entityType": "parts",
         "entityId": "v88-new-00", "partId": "v88-new-00",
         "partName": "جدید 0", "details": "پشتیبان", "note": "", "qty": 1},
        {"id": "v88-bk-2", "ts": "2026-01-01T00:00:01Z", "user": "admin",
         "action": "in", "actionType": "part_add", "entityType": "parts",
         "entityId": "v88-new-01", "partId": "v88-new-01",
         "partName": "جدید 1", "details": "پشتیبان", "note": "", "qty": 1},
    ]
    restore["logsReplace"] = backup_logs
    r = client.put("/api/state", json=restore, headers=edit)
    assert r.status_code == 200, r.text
    page = client.get("/api/logs?per_page=0", headers=admin_h).json()
    assert page["total"] == 3, page["total"]  # old code: 2 + 40 diff events
    actions = [row.get("action") for row in page["rows"]]
    assert actions.count("restore") == 1
    assert not any(row.get("actionType") in ("part_add", "part_delete")
                   and (row.get("entityId") or "").startswith("v88-new")
                   and row.get("id") not in ("v88-bk-1", "v88-bk-2")
                   for row in page["rows"])
    marker = next(row for row in page["rows"] if row.get("action") == "restore")
    assert "بازیابی" in (marker.get("details") or "")


# ==== A34: a backup from a machine with a different admin name ====

def test_restore_with_foreign_admin_keeps_current_admin(client):
    admin_h = _login(client)
    # No admin at all in the file: still refused.
    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h,
                   json={"tables": {"users": [
                       {"username": "someone", "hashed_password": "x",
                        "is_admin": False, "can_edit": False}]}})
    assert r.status_code == 400, r.text
    # An admin with a different name: restore, but keep the current admin.
    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h,
                   json={"tables": {"users": [
                       {"username": "v88-other-admin", "hashed_password": "x",
                        "is_admin": True, "can_edit": True,
                        "created_at": None}]}})
    assert r.status_code == 200, r.text  # old code: 400
    assert r.json().get("admin_preserved") is True
    with main.SessionLocal() as db:
        names = {u.username: u for u in db.query(main.User).all()}
    assert "admin" in names and names["admin"].is_admin
    assert "v88-other-admin" in names and names["v88-other-admin"].is_admin
    beat = client.post("/api/session/heartbeat", auth=ADMIN, headers=admin_h)
    assert beat.status_code == 200, beat.text


# ==== A14-minimal: a failed mid-restore leaves a detectable state ====

def test_failed_mid_restore_leaves_detectable_state(client):
    admin_h = _login(client)
    export = client.get("/api/backup/server-tables", auth=ADMIN,
                        headers=admin_h).json()
    marker = {"id": 424242, "part_id": "v88-marker", "part_code": "",
              "part_name": "نشانگر", "unit": "عدد", "qty": 1,
              "project_id": "", "project_name": "", "note": "v88-mid-restore",
              "requester": "v88-marker", "created_at": None,
              "status": "pending", "approved_by": None, "approved_at": None,
              "rejected_by": None, "rejected_at": None, "canceled_at": None}
    tables = copy.deepcopy(export)
    tables["stock_requests"] = list(export.get("stock_requests") or []) + [marker]
    r = client.put("/api/backup/server-tables", auth=ADMIN, headers=admin_h,
                   json={"tables": tables})
    assert r.status_code == 200, r.text  # step 1 of the restore: server tables
    _, version_before = _stored_data()
    edit = _edit_headers(client, admin_h)
    # Step 2 of the restore fails (empty state save): the warehouse must not
    # move, while the server tables already did — that split is detectable.
    r = client.put("/api/state", json={}, headers=edit)
    assert r.status_code == 400, r.text
    _, version_after = _stored_data()
    assert version_after == version_before
    after = client.get("/api/backup/server-tables", auth=ADMIN,
                       headers=admin_h).json()
    assert any(x["id"] == 424242 for x in after["stock_requests"])
    state = client.get("/api/state", headers=admin_h).json()
    assert all(p.get("id") != "v88-marker" for p in state.get("parts", []))
