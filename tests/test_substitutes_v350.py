"""Substitute parts (v3.5.0 Stage A): storage, API, migration.

Storage: one canonical row per unordered pair (part_id < substitute_id)
in `part_substitutes` — the relation is symmetric, so one row is both
directions. Tests cover symmetry, self/duplicate/max-10 refusal, delete
removing both sides, auth (preview 403, editor OK), Persian error
messages, and migration on a COPY of the snapshot DB (never the live DB).

Runs against the hermetic DB from conftest.py; production inventory.db
is never opened.
"""
import json
import os
import shutil
import sqlite3
import tempfile

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("v350_viewer", "viewer123")    # preview-only
EDITOR = ("v350_editor", "editor123")    # non-admin, can_edit=True

PARTS = [
    {"id": "sub-a", "name": "مقاومت ۱۰ کیلو", "stockCode": "R-350-A",
     "qty": 10, "unit": "عدد", "value": "10k", "attrs": {"توان": "۰٫۲۵ وات"}},
    {"id": "sub-b", "name": "مقاومت ۱۰ کیلو جایگزین", "stockCode": "R-350-B",
     "qty": 5, "unit": "عدد", "value": "10k", "attrs": {}},
    {"id": "sub-c", "name": "خازن ۱۰۰ نانو", "stockCode": "C-350-C",
     "qty": 8, "unit": "عدد", "value": "100nF", "attrs": {}},
]


def _basic(creds):
    import base64
    token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None
    names = (VIEWER[0], EDITOR[0])

    def clean():
        with main.SessionLocal() as db:
            db.query(main.PartSubstitute).delete(synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username.in_(names)).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username.in_(names)).delete(
                synchronize_session=False)
            time_row = db.query(main.ServerTime).filter(
                main.ServerTime.id == 1).first()
            if time_row is not None:
                time_row.clock_ok = True
            if snap is not None:
                row = db.query(main.AppState).filter(
                    main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()

    clean()
    yield
    clean()


def _setup(client, admin_h):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        ids = {p["id"] for p in PARTS}
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") not in ids] + [dict(p) for p in PARTS]
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    for creds, can_edit in ((VIEWER, False), (EDITOR, True)):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1],
                              "can_edit": can_edit})
        assert r.status_code in (200, 409), r.text


def _add_extra_parts(n, prefix="sub-x"):
    """Add n more parts (ids sub-x0..) for the max-10 test."""
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        for i in range(n):
            pid = "%s%d" % (prefix, i)
            if not any(p.get("id") == pid for p in data.get("parts", [])):
                data["parts"].append(
                    {"id": pid, "name": "قطعه %d" % i,
                     "stockCode": "X-350-%d" % i, "qty": 1, "unit": "عدد",
                     "value": "", "attrs": {}})
        row.data = json.dumps(data)
        db.commit()
    return ["%s%d" % (prefix, i) for i in range(n)]


# ---------- storage / model ----------

def test_symmetry_add_b_to_a_shows_a_on_b(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                    json={"substituteId": "sub-b"})
    assert r.status_code == 200, r.text
    assert [s["id"] for s in r.json()["substitutes"]] == ["sub-b"]
    # The reverse read must show A as a substitute of B — one row, both sides.
    r = client.get("/api/parts/sub-b/substitutes", headers=admin_h)
    assert r.status_code == 200, r.text
    assert [s["id"] for s in r.json()["substitutes"]] == ["sub-a"]
    with main.SessionLocal() as db:
        assert db.query(main.PartSubstitute).count() == 1


def test_self_substitute_refused(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                    json={"substituteId": "sub-a"})
    assert r.status_code == 400, r.text
    assert "خودش" in r.json()["detail"]


def test_duplicate_refused_either_direction(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                    json={"substituteId": "sub-b"})
    assert r.status_code == 200, r.text
    r = client.post("/api/parts/sub-b/substitutes", headers=admin_h,
                    json={"substituteId": "sub-a"})
    assert r.status_code == 400, r.text
    assert "قبلاً" in r.json()["detail"]
    r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                    json={"substituteId": "sub-b"})
    assert r.status_code == 400, r.text


def test_max_10_enforced(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    extra = _add_extra_parts(11)
    for pid in extra[:10]:
        r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                        json={"substituteId": pid})
        assert r.status_code == 200, r.text
    r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                    json={"substituteId": extra[10]})
    assert r.status_code == 400, r.text
    assert "10" in r.json()["detail"]
    r = client.get("/api/parts/sub-a/substitutes", headers=admin_h)
    assert r.json()["count"] == 10


def test_delete_removes_both_sides(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                json={"substituteId": "sub-b"})
    r = client.delete("/api/parts/sub-a/substitutes/sub-b", headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json()["substitutes"] == []
    r = client.get("/api/parts/sub-b/substitutes", headers=admin_h)
    assert r.json()["substitutes"] == []
    with main.SessionLocal() as db:
        assert db.query(main.PartSubstitute).count() == 0
    # Deleting again is a 404 with a Persian message.
    r = client.delete("/api/parts/sub-a/substitutes/sub-b", headers=admin_h)
    assert r.status_code == 404, r.text


def test_list_shows_identifying_specs(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                json={"substituteId": "sub-b"})
    r = client.get("/api/parts/sub-a/substitutes", headers=admin_h)
    assert r.status_code == 200, r.text
    sub = r.json()["substitutes"][0]
    assert sub["stockCode"] == "R-350-B"
    assert sub["name"] == "مقاومت ۱۰ کیلو جایگزین"
    assert sub["value"] == "10k"
    assert sub["unit"] == "عدد"


# ---------- API validation / auth ----------

def test_preview_user_cannot_add_or_remove(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    r = client.post("/api/parts/sub-a/substitutes", headers=viewer_h,
                    json={"substituteId": "sub-b"})
    assert r.status_code == 403, r.text
    # The preview user CAN read.
    r = client.get("/api/parts/sub-a/substitutes", headers=viewer_h)
    assert r.status_code == 200, r.text
    # Seed one pair as admin, then the preview delete must also fail.
    client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                json={"substituteId": "sub-b"})
    r = client.delete("/api/parts/sub-a/substitutes/sub-b", headers=viewer_h)
    assert r.status_code == 403, r.text
    r = client.get("/api/parts/sub-a/substitutes", headers=admin_h)
    assert [s["id"] for s in r.json()["substitutes"]] == ["sub-b"]


def test_editor_user_can_add_and_remove(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    editor_h = _session(client, EDITOR)
    r = client.post("/api/parts/sub-a/substitutes", headers=editor_h,
                    json={"substituteId": "sub-b"})
    assert r.status_code == 200, r.text
    r = client.delete("/api/parts/sub-a/substitutes/sub-b", headers=editor_h)
    assert r.status_code == 200, r.text


def test_invalid_inputs_refused_with_persian_messages(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    # Unknown part.
    r = client.get("/api/parts/no-such-part/substitutes", headers=admin_h)
    assert r.status_code == 404, r.text
    assert "پیدا نشد" in r.json()["detail"]
    r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                    json={"substituteId": "no-such-part"})
    assert r.status_code == 404, r.text
    # Missing substitute id.
    r = client.post("/api/parts/sub-a/substitutes", headers=admin_h,
                    json={})
    assert r.status_code == 400, r.text
    assert "لازم است" in r.json()["detail"]
    # Unauthenticated read.
    r = client.get("/api/parts/sub-a/substitutes")
    assert r.status_code in (401, 403), r.text


def test_empty_list_returns_empty_not_404(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.get("/api/parts/sub-c/substitutes", headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json() == {"partId": "sub-c", "substitutes": [],
                        "count": 0, "max": 10}


# ---------- migration on a COPY of the snapshot DB ----------

def test_migration_creates_table_on_snapshot_copy():
    src = os.path.join(os.path.dirname(__file__), "..", "app", "inventory.db")
    if not os.path.exists(src):
        pytest.skip("developer snapshot DB missing (app/inventory.db)")
    tmp = tempfile.mkdtemp(prefix="subs-migrate-")
    try:
        dst = os.path.join(tmp, "inventory.db")
        shutil.copy2(src, dst)
        for suffix in ("-wal", "-shm"):
            if os.path.exists(src + suffix):
                shutil.copy2(src + suffix, dst + suffix)
        before = sqlite3.connect(dst)
        # The working snapshot is the developer's live DB and may already
        # contain the 3.5.0 table. Go back to the pre-3.5.0 shape this test
        # is about, so it never depends on when the snapshot was taken.
        before.execute("DROP TABLE IF EXISTS part_substitutes")
        before.commit()
        parts_before = before.execute(
            "SELECT COUNT(*) FROM app_state").fetchone()
        state_row = before.execute(
            "SELECT data FROM app_state WHERE id = 1").fetchone()
        parts_count = (len(json.loads(state_row[0]).get("parts", []))
                       if state_row else 0)
        tables_before = {r[0] for r in before.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        before.close()
        assert "part_substitutes" not in tables_before
        # Point the module at the copy and run the real migration.
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        url = "sqlite:///" + dst.replace("\\", "/")
        eng = create_engine(url, connect_args={"check_same_thread": False})
        old_engine, old_session, old_path, old_url = (
            main.engine, main.SessionLocal, main.DB_PATH, main.DATABASE_URL)
        main.engine = eng
        main.SessionLocal = sessionmaker(autocommit=False, autoflush=False,
                                         bind=eng)
        main.DB_PATH = dst
        main.DATABASE_URL = url
        try:
            main.migrate_database()
        finally:
            main.engine, main.SessionLocal = old_engine, old_session
            main.DB_PATH, main.DATABASE_URL = old_path, old_url
            eng.dispose()
        after = sqlite3.connect(dst)
        tables_after = {r[0] for r in after.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "part_substitutes" in tables_after
        # Parts / state survive the migration untouched.
        parts_after = after.execute(
            "SELECT COUNT(*) FROM app_state").fetchone()
        assert parts_after == parts_before
        row = after.execute(
            "SELECT data FROM app_state WHERE id = 1").fetchone()
        data = json.loads(row[0])
        assert len(data.get("parts", [])) == parts_count
        # The migrated table accepts a canonical pair.
        after.execute(
            "INSERT INTO part_substitutes (part_id, substitute_id) "
            "VALUES ('sub-a', 'sub-b')")
        after.commit()
        assert after.execute(
            "SELECT COUNT(*) FROM part_substitutes").fetchone()[0] == 1
        after.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
