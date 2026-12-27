"""v63 (item C): duplicate project name at the same level.

Server-side rule (PUT /api/state, new/changed-only, grandfathering
pre-existing duplicates — same pattern as the pallet/stock-code checks):
- same level = same parent: both top-level (pbsParent null), or both
  children of the same parent project — resolved through pbsParent
  (type 'project' → that id; type 'node' → the project owning that BOM
  row). Two sub-projects under the same parent project are the same
  level even when their pbsParent node row ids differ (each sub-branch
  has its own incoming row);
- the same name under a DIFFERENT parent is allowed;
- comparison is normalized like the frontend searchNorm (Arabic ي/ك fold
  to Persian, ZWNJ/format chars dropped, whitespace collapses, casefold).

Uses the temp DB from tests/conftest.py; no production data is touched.
"""
import base64
import json

import pytest
from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def clean_admin():
    # Same snapshot/restore fixture as tests/test_pbs_v60.py.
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
    _drop_state_cache()


def _drop_state_cache():
    with main._STATE_CACHE_LOCK:
        main._STATE_CACHE = {"version": None, "data": None}


def _login(client):
    response = client.post("/api/login", headers=auth())
    assert response.status_code == 200, response.text
    return {**auth(), "X-Session-Id": response.json()["session_id"]}


def _put(client, headers, mutate):
    """GET state, apply mutate(state) in place, PUT with fresh edit headers."""
    base = client.get("/api/state", headers=headers).json()
    mutate(base)
    state = client.get("/api/state", headers=headers)
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    return client.put("/api/state", json=base, headers=edit)


def _add_projects(extra):
    def mutate(base):
        base["projects"] = list(base.get("projects") or []) + extra
    return mutate


def _project_names(client, headers):
    return [p.get("name") for p in client.get("/api/state", headers=headers).json()
            .get("projects") or []]


def test_same_level_top_duplicate_rejected(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects(
            [{"id": "v63-a", "name": "پروژه تکراری"}]))
        assert r.status_code == 200, r.text
        r = _put(client, headers, _add_projects(
            [{"id": "v63-b", "name": "پروژه تکراری"}]))
        assert r.status_code == 400, r.text
        assert "تکراری" in r.json().get("detail", "")
        assert "v63-b" not in [p.get("id") for p in
                               client.get("/api/state", headers=headers).json()
                               .get("projects") or []]


def test_cross_level_same_name_allowed(clean_admin):
    """A top-level «برد Main» and one under «الکترونیک» are different levels."""
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects([
            {"id": "v63-root", "name": "برد Main"},
            {"id": "v63-parent", "name": "الکترونیک"},
            {"id": "v63-child", "name": "برد Main",
             "pbsParent": {"type": "project", "id": "v63-parent"}},
        ]))
        assert r.status_code == 200, r.text
        names = _project_names(client, headers)
        assert names.count("برد Main") == 2


def test_same_parent_duplicate_rejected(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects([
            {"id": "v63-p", "name": "والد"},
            {"id": "v63-c1", "name": "زیرمجموعه",
             "pbsParent": {"type": "project", "id": "v63-p"}},
            {"id": "v63-c2", "name": "زیرمجموعه",
             "pbsParent": {"type": "project", "id": "v63-p"}},
        ]))
        assert r.status_code == 400, r.text


def test_different_parents_same_name_allowed(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects([
            {"id": "v63-p1", "name": "والد یک"},
            {"id": "v63-p2", "name": "والد دو"},
            {"id": "v63-c1", "name": "زیرمجموعه",
             "pbsParent": {"type": "project", "id": "v63-p1"}},
            {"id": "v63-c2", "name": "زیرمجموعه",
             "pbsParent": {"type": "project", "id": "v63-p2"}},
        ]))
        assert r.status_code == 200, r.text


def test_normalized_comparison_arabic_letters_and_spacing(clean_admin):
    """Arabic ي folds to Persian ی, extra whitespace collapses, case folds."""
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects(
            [{"id": "v63-n1", "name": "برد اصلی"}]))
        assert r.status_code == 200, r.text
        # Arabic Yeh (ي) instead of Persian Yeh (ی)
        r = _put(client, headers, _add_projects(
            [{"id": "v63-n2", "name": "برد اصلي"}]))
        assert r.status_code == 400, r.text
        # Double space collapses to the same name
        r = _put(client, headers, _add_projects(
            [{"id": "v63-n3", "name": "برد  اصلی"}]))
        assert r.status_code == 400, r.text
        # Latin case folds too
        r = _put(client, headers, _add_projects(
            [{"id": "v63-n4", "name": "Board A"}]))
        assert r.status_code == 200, r.text
        r = _put(client, headers, _add_projects(
            [{"id": "v63-n5", "name": "board a"}]))
        assert r.status_code == 400, r.text


def test_rename_to_same_level_name_rejected_unchanged_allowed(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects([
            {"id": "v63-r1", "name": "الف"},
            {"id": "v63-r2", "name": "ب"},
            {"id": "v63-rp", "name": "والد"},
            {"id": "v63-rc", "name": "ب",
             "pbsParent": {"type": "project", "id": "v63-rp"}},
        ]))
        assert r.status_code == 200, r.text

        def rename_to_a(base):
            for p in base["projects"]:
                if p["id"] == "v63-r2":
                    p["name"] = "الف"
        r = _put(client, headers, rename_to_a)
        assert r.status_code == 400, r.text

        def rename_cross_level(base):
            # "ب" already exists as a child of "والد"; renaming the
            # top-level "ب" to "ب" is unchanged, and renaming it to a name
            # that only exists at another level is allowed.
            for p in base["projects"]:
                if p["id"] == "v63-r2":
                    p["name"] = "ب"
        r = _put(client, headers, rename_cross_level)
        assert r.status_code == 200, r.text


def test_preexisting_duplicate_does_not_block_unrelated_save(clean_admin):
    """Grandfathering: duplicates written before the rule still save."""
    with TestClient(main.app) as client:
        headers = _login(client)
        with main.SessionLocal() as db:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            data = json.loads(row.data)
            data["projects"] = [
                {"id": "v63-dup-1", "name": "تکراری قدیمی"},
                {"id": "v63-dup-2", "name": "تکراری قدیمی"},
            ]
            row.data = json.dumps(data)
            db.commit()
        _drop_state_cache()
        r = _put(client, headers, _add_projects(
            [{"id": "v63-ok", "name": "پروژه تازه"}]))
        assert r.status_code == 200, r.text


def test_same_name_under_different_node_rows_same_parent_rejected(clean_admin):
    """v63 fix (smoke 6a): two sub-projects with the same name under
    DIFFERENT node rows of the SAME parent project are the same level —
    both are members of one parent project — so the second is rejected.
    (The old literal type+id key let this through: each sub-branch has
    its own incoming row id.)"""
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects(
            [{"id": "v63-np", "name": "ریشه"}]))
        assert r.status_code == 200, r.text

        def add_rows(base):
            base["prjItems"] = list(base.get("prjItems") or []) + [
                {"id": "v63-row-1", "prjId": "v63-np", "name": "شاخه یک",
                 "qty": 1, "kind": "assembly"},
                {"id": "v63-row-2", "prjId": "v63-np", "name": "شاخه دو",
                 "qty": 1, "kind": "assembly"},
            ]
        r = _put(client, headers, add_rows)
        assert r.status_code == 200, r.text
        r = _put(client, headers, _add_projects([
            {"id": "v63-s1", "name": "برد فرعی",
             "pbsParent": {"type": "node", "id": "v63-row-1"}},
            {"id": "v63-s2", "name": "برد فرعی",
             "pbsParent": {"type": "node", "id": "v63-row-2"}},
        ]))
        assert r.status_code == 400, r.text
        assert "تکراری" in r.json().get("detail", "")


def test_same_name_under_node_rows_of_different_parents_allowed(clean_admin):
    """Same name under node rows belonging to DIFFERENT parent projects
    is still allowed — different parents, different levels."""
    with TestClient(main.app) as client:
        headers = _login(client)
        r = _put(client, headers, _add_projects(
            [{"id": "v63-pa", "name": "ریشه یک"},
             {"id": "v63-pb", "name": "ریشه دو"}]))
        assert r.status_code == 200, r.text

        def add_rows(base):
            base["prjItems"] = list(base.get("prjItems") or []) + [
                {"id": "v63-row-a", "prjId": "v63-pa", "name": "شاخه یک",
                 "qty": 1, "kind": "assembly"},
                {"id": "v63-row-b", "prjId": "v63-pb", "name": "شاخه یک",
                 "qty": 1, "kind": "assembly"},
            ]
        r = _put(client, headers, add_rows)
        assert r.status_code == 200, r.text
        r = _put(client, headers, _add_projects([
            {"id": "v63-sa", "name": "برد فرعی",
             "pbsParent": {"type": "node", "id": "v63-row-a"}},
            {"id": "v63-sb", "name": "برد فرعی",
             "pbsParent": {"type": "node", "id": "v63-row-b"}},
        ]))
        assert r.status_code == 200, r.text
