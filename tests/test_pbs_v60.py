"""PBS (v60) server-side support: BOM rows may nest under an assembly row
(prjItems.parentId / kind) and a project may sit under a project or a BOM
node (projects.pbsParent).

The state is stored as raw JSON, so these optional fields only need the
validator to let them through with proper type checks — nothing else on the
save/restore path strips fields.
"""
import base64

import pytest
from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123", session_id=None):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}"}
    if session_id is not None:
        headers["X-Session-Id"] = session_id
    return headers


@pytest.fixture()
def clean_admin():
    # Snapshot the real rows: these tests share the configured database,
    # so every side effect (including history pruning) must be undone.
    # Bootstrap migrate+seed first: unlike the full suite, a standalone run
    # of this file has no earlier TestClient lifespan to create the tables.
    main.migrate_database()
    with main.SessionLocal() as db:
        main.seed_data(db)
        db.commit()
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        db.commit()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        saved = (row.data, row.version)
        saved_hist = [(l.user, l.action_type, l.item_id, l.details, l.timestamp)
                      for l in db.query(main.Log).order_by(main.Log.id).all()]
    yield
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        row.data, row.version = saved
        db.query(main.Log).delete(synchronize_session=False)
        db.add_all([main.Log(user=u, action_type=a, item_id=i, details=d, timestamp=t)
                    for (u, a, i, d, t) in saved_hist])
        db.commit()


def _login(client):
    response = client.post("/api/login", headers=auth())
    assert response.status_code == 200, response.text
    headers = {**auth(), "X-Session-Id": response.json()["session_id"]}
    return headers


def _edit_headers(client, headers):
    state = client.get("/api/state", headers=headers)
    assert state.status_code == 200, state.text
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    return edit


def _base_state(client, headers):
    state = client.get("/api/state", headers=headers)
    assert state.status_code == 200, state.text
    return state.json()


def _by_id(rows, ident):
    return next(r for r in rows if str(r.get("id")) == ident)


def test_pbs_parentid_kind_round_trip(clean_admin):
    """An assembly row, a child part row and a plain old row survive a save."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        assembly = {"id": "pbs-node-1", "prjId": "pbs-proj-1", "name": "مجموعه موتور",
                    "qty": 1, "parentId": None, "kind": "assembly"}
        child = {"id": "pbs-part-1", "prjId": "pbs-proj-1", "name": "موتور DC",
                 "qty": 2, "parentId": "pbs-node-1", "kind": "part"}
        plain = {"id": "pbs-plain-1", "prjId": "pbs-proj-1", "name": "پیچ",
                 "qty": 10}
        base["projects"] = list(base.get("projects") or []) + [
            {"id": "pbs-proj-1", "name": "پروژه PBS"}]
        base["prjItems"] = list(base.get("prjItems") or []) + [assembly, child, plain]
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 200, response.text

        stored = _base_state(client, headers)
        assert _by_id(stored["prjItems"], "pbs-node-1") == assembly
        assert _by_id(stored["prjItems"], "pbs-part-1") == child
        assert _by_id(stored["prjItems"], "pbs-plain-1") == plain


def test_pbs_pbsparent_round_trip(clean_admin):
    """pbsParent (node / project / null) survives a save unchanged."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        under_node = {"id": "pbs-proj-2", "name": "زیرمجموعه",
                      "pbsParent": {"type": "node", "id": "pbs-node-1"}}
        under_project = {"id": "pbs-proj-3", "name": "زیرپروژه",
                         "pbsParent": {"type": "project", "id": "pbs-proj-1"}}
        root = {"id": "pbs-proj-4", "name": "ریشه", "pbsParent": None}
        base["projects"] = list(base.get("projects") or []) + [
            {"id": "pbs-proj-1", "name": "پروژه PBS"},
            under_node, under_project, root]
        base["prjItems"] = list(base.get("prjItems") or []) + [
            {"id": "pbs-node-1", "prjId": "pbs-proj-1", "name": "مجموعه موتور",
             "qty": 1, "parentId": None, "kind": "assembly"}]
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 200, response.text

        stored = _base_state(client, headers)
        assert _by_id(stored["projects"], "pbs-proj-2") == under_node
        assert _by_id(stored["projects"], "pbs-proj-3") == under_project
        assert _by_id(stored["projects"], "pbs-proj-4") == root


@pytest.mark.parametrize("field,value", [
    ("kind", "bogus"),
    ("kind", 123),
    ("parentId", 123),
    ("parentId", True),
])
def test_pbs_rejects_bad_prjitem_fields(clean_admin, field, value):
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        base["projects"] = list(base.get("projects") or []) + [
            {"id": "pbs-proj-1", "name": "پروژه PBS"}]
        row = {"id": "pbs-bad-1", "prjId": "pbs-proj-1", "name": "ردیف بد",
               "qty": 1, field: value}
        base["prjItems"] = list(base.get("prjItems") or []) + [row]
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 400, response.text

        stored = _base_state(client, headers)
        assert not any(str(r.get("id")) == "pbs-bad-1"
                       for r in stored.get("prjItems") or [])


@pytest.mark.parametrize("pbs_parent", [
    {"type": "wrong", "id": "pbs-proj-1"},
    {"type": "node"},
    {"type": "node", "id": 123},
    {"type": "project", "id": ""},
    {"type": "project", "id": "   "},
    "not-a-dict",
    ["project", "pbs-proj-1"],
])
def test_pbs_rejects_bad_pbsparent(clean_admin, pbs_parent):
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        base["projects"] = list(base.get("projects") or []) + [
            {"id": "pbs-proj-1", "name": "پروژه PBS"},
            {"id": "pbs-bad-2", "name": "پروژه بد", "pbsParent": pbs_parent}]
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 400, response.text

        stored = _base_state(client, headers)
        assert not any(str(p.get("id")) == "pbs-bad-2"
                       for p in stored.get("projects") or [])


def test_pbs_old_rows_without_fields_still_validate(clean_admin):
    """Regression guard: rows written before v60 (no new fields) still save."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        base["projects"] = list(base.get("projects") or []) + [
            {"id": "pbs-proj-1", "name": "پروژه قدیمی"}]
        base["prjItems"] = list(base.get("prjItems") or []) + [
            {"id": "pbs-old-1", "prjId": "pbs-proj-1", "name": "قطعه قدیمی",
             "qty": 3}]
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 200, response.text

        stored = _base_state(client, headers)
        assert _by_id(stored["prjItems"], "pbs-old-1") == {
            "id": "pbs-old-1", "prjId": "pbs-proj-1", "name": "قطعه قدیمی",
            "qty": 3}
        assert "pbsParent" not in _by_id(stored["projects"], "pbs-proj-1")
