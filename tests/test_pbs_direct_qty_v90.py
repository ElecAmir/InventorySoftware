"""Direct-link (type 'project') sub-branch quantity (v90 W8).

The quantity lives on pbsParent.qty. The server only validates it: when
present it must be an integer >= 1, and a legacy link without qty must
still save (missing qty = 1 on the frontend). The multiplication itself
(need = link qty x order qty, stocked check, descent into the BOM) is
frontend logic in rptDataTree / feasNodeStatus and is covered by the
browser smoke, not here.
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
    # Same snapshot/restore harness as test_pbs_v60.py: these tests share
    # the configured database, so every side effect must be undone.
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


def _by_id(rows, ident):
    return next(r for r in rows if str(r.get("id")) == ident)


def _put(client, edit, base):
    return client.put("/api/state", json=base, headers=edit)


def _projects_with_direct_link(qty_present=True, qty=2):
    parent = {"type": "project", "id": "w8-parent"}
    if qty_present:
        parent["qty"] = qty
    return [
        {"id": "w8-parent", "name": "W8 Parent"},
        {"id": "w8-direct", "name": "W8 Direct", "pbsParent": parent},
    ]


def test_direct_link_qty_round_trip(clean_admin):
    """A direct link with qty=2 survives a save unchanged."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        base["projects"] = list(base.get("projects") or []) + \
            _projects_with_direct_link(qty=2)
        response = _put(client, edit, base)
        assert response.status_code == 200, response.text

        stored = _base_state(client, headers)
        assert _by_id(stored["projects"], "w8-direct")["pbsParent"] == \
            {"type": "project", "id": "w8-parent", "qty": 2}


def test_direct_link_without_qty_still_valid(clean_admin):
    """Regression guard: a legacy direct link with no qty still saves."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        base["projects"] = list(base.get("projects") or []) + \
            _projects_with_direct_link(qty_present=False)
        response = _put(client, edit, base)
        assert response.status_code == 200, response.text

        stored = _base_state(client, headers)
        assert _by_id(stored["projects"], "w8-direct")["pbsParent"] == \
            {"type": "project", "id": "w8-parent"}


def test_direct_link_null_qty_still_valid(clean_admin):
    """qty:null is treated like a missing qty (legacy data)."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        base["projects"] = list(base.get("projects") or []) + \
            _projects_with_direct_link(qty=None)
        response = _put(client, edit, base)
        assert response.status_code == 200, response.text


@pytest.mark.parametrize("qty", [0, -1, 1.5, "2", True])
def test_direct_link_bad_qty_rejected(clean_admin, qty):
    """A non-integer or < 1 link quantity is rejected with 400."""
    with TestClient(main.app) as client:
        headers = _login(client)
        edit = _edit_headers(client, headers)
        base = _base_state(client, headers)
        base["projects"] = list(base.get("projects") or []) + \
            _projects_with_direct_link(qty=qty)
        response = _put(client, edit, base)
        assert response.status_code == 400, response.text

        stored = _base_state(client, headers)
        assert not any(str(p.get("id")) == "w8-direct"
                       for p in stored.get("projects") or [])
