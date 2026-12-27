"""PBS stock-code rule (v69): a sub-branch's stock code may never be a part
in its own subtree BOM — a product cannot be one of its own constituents.

Server guard: PUT /api/state rejects a NEW or CHANGED projectRef that
points at a leaf part of the linked sub-branch's subtree BOM (its own BOM
rows and every descendant's). An already-stored bad link is grandfathered,
so saving an unrelated edit still works.
"""
import base64
import copy
import json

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
    return {**auth(), "X-Session-Id": response.json()["session_id"]}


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


def _part(pid, code):
    return {"id": pid, "stockCode": code, "name": "قطعه " + code,
            "value": "", "locationId": None, "palletId": None,
            "projectRef": None, "qty": 10, "unit": "عدد", "buyDate": "",
            "source": "", "price": None, "note": "", "attrs": {}, "lowMin": None}


def _subtree_fixture(base):
    """Root R --assembly node-1--> sub S --assembly node-2--> child C,
    with a leaf BOM part in S and another in C, plus an unrelated part."""
    base["projects"] = list(base.get("projects") or []) + [
        {"id": "bom69-root", "name": "ریشه آزمون BOM-69"},
        {"id": "bom69-sub", "name": "زیرشاخه آزمون BOM-69",
         "pbsParent": {"type": "node", "id": "bom69-node-1"}},
        {"id": "bom69-child", "name": "زیرشاخه فرزند آزمون BOM-69",
         "pbsParent": {"type": "node", "id": "bom69-node-2"}},
    ]
    base["prjItems"] = list(base.get("prjItems") or []) + [
        {"id": "bom69-node-1", "prjId": "bom69-root", "name": "مجموعه",
         "qty": 1, "parentId": None, "kind": "assembly"},
        {"id": "bom69-leaf-s", "prjId": "bom69-sub", "partId": "bom69-part-s",
         "qty": 2, "note": ""},
        {"id": "bom69-node-2", "prjId": "bom69-sub", "name": "زیرمجموعه",
         "qty": 1, "parentId": None, "kind": "assembly"},
        {"id": "bom69-leaf-c", "prjId": "bom69-child", "partId": "bom69-part-c",
         "qty": 1, "note": ""},
    ]
    base["parts"] = list(base.get("parts") or []) + [
        _part("bom69-part-s", "BOM69-S-1"),
        _part("bom69-part-c", "BOM69-C-1"),
        _part("bom69-part-free", "BOM69-FREE-1"),
    ]
    return base


def _link(base, part_id, sub_id):
    for part in base["parts"]:
        if part["id"] == part_id:
            part["projectRef"] = "prj:" + sub_id
    return base


def test_rejects_stock_code_from_own_bom(clean_admin):
    """A part in the sub-branch's own BOM cannot become its stock code."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _link(_subtree_fixture(_base_state(client, headers)),
                     "bom69-part-s", "bom69-sub")
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 400, response.text

        stored = _base_state(client, headers)
        assert not any(p.get("projectRef") == "prj:bom69-sub"
                       for p in stored.get("parts") or [])


def test_rejects_stock_code_from_descendant_bom(clean_admin):
    """A part in a descendant's BOM cannot become the ancestor's stock code."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _link(_subtree_fixture(_base_state(client, headers)),
                     "bom69-part-c", "bom69-sub")
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 400, response.text

        stored = _base_state(client, headers)
        assert not any(p.get("projectRef") == "prj:bom69-sub"
                       for p in stored.get("parts") or [])


def test_allows_stock_code_not_in_subtree_bom(clean_admin):
    """A part that is in no subtree BOM row links fine."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _link(_subtree_fixture(_base_state(client, headers)),
                     "bom69-part-free", "bom69-sub")
        response = client.put("/api/state", json=base, headers=edit)
        assert response.status_code == 200, response.text

        stored = _base_state(client, headers)
        linked = next(p for p in stored["parts"] if p["id"] == "bom69-part-free")
        assert linked["projectRef"] == "prj:bom69-sub"


def test_grandfathered_bad_link_still_saves(clean_admin):
    """A bad link written before v69 does not block an unrelated save."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _subtree_fixture(_base_state(client, headers))
        planted = _link(copy.deepcopy(base), "bom69-part-s", "bom69-sub")
        # Plant the bad link straight into the stored state (same version).
        with main.SessionLocal() as db:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            row.data = json.dumps(planted)
            db.commit()
        # Unrelated change on top of the planted bad link: a BOM qty.
        payload = copy.deepcopy(planted)
        for row in payload["prjItems"]:
            if row["id"] == "bom69-leaf-s":
                row["qty"] = 3
        response = client.put("/api/state", json=payload, headers=edit)
        assert response.status_code == 200, response.text

        stored = _base_state(client, headers)
        linked = next(p for p in stored["parts"] if p["id"] == "bom69-part-s")
        assert linked["projectRef"] == "prj:bom69-sub"
        leaf = next(r for r in stored["prjItems"] if r["id"] == "bom69-leaf-s")
        assert leaf["qty"] == 3
