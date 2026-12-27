"""Substitute parts (v3.5.0 Stage B): batch map endpoint + qty in details.

Stage B needs substitutes + their stock for EVERY shortage row at once,
without one HTTP request per row. The batch endpoint returns the whole
substitutes map in a single call; the single-part endpoint's details now
also carry each substitute's raw warehouse qty so the frontend can show
available stock next to a suggestion.

Runs against the hermetic DB from conftest.py; production inventory.db
is never opened.
"""
import json

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("v350b_viewer", "viewer123")    # preview-only

PARTS = [
    {"id": "sb-short", "name": "مقاومت ۱۰ کیلو تست", "stockCode": "T350-SHORT",
     "qty": 1, "unit": "عدد", "value": "10k", "attrs": {"توان": "۰٫۲۵ وات"}},
    {"id": "sb-sub1", "name": "مقاومت ۱۰ کیلو جایگزین تست",
     "stockCode": "T350-SUB1", "qty": 8, "unit": "عدد", "value": "10k",
     "attrs": {}},
    {"id": "sb-sub2", "name": "مقاومت ۱۰ کیلو جایگزین خالی",
     "stockCode": "T350-SUB2", "qty": 0, "unit": "عدد", "value": "10k",
     "attrs": {}},
    {"id": "sb-short2", "name": "خازن ۱۰۰ نانو تست", "stockCode": "T350-SHORT2",
     "qty": 0, "unit": "عدد", "value": "100nF", "attrs": {}},
    {"id": "sb-sub3", "name": "خازن ۱۰۰ نانو جایگزین خالی",
     "stockCode": "T350-SUB3", "qty": 0, "unit": "عدد", "value": "100nF",
     "attrs": {}},
    {"id": "sb-ok", "name": "قطعه بدون جایگزین", "stockCode": "T350-OK",
     "qty": 50, "unit": "عدد", "value": "", "attrs": {}},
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

    def clean():
        with main.SessionLocal() as db:
            db.query(main.PartSubstitute).delete(synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username == VIEWER[0]).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username == VIEWER[0]).delete(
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
    r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                    json={"username": VIEWER[0], "password": VIEWER[1],
                          "can_edit": False})
    assert r.status_code in (200, 409), r.text
    # sb-short <-> sb-sub1 (stocked), sb-short <-> sb-sub2 (out of stock),
    # sb-short2 <-> sb-sub3 (out of stock). sb-ok has no substitutes.
    for a, b in (("sb-short", "sb-sub1"), ("sb-short", "sb-sub2"),
                 ("sb-short2", "sb-sub3")):
        r = client.post("/api/parts/%s/substitutes" % a, headers=admin_h,
                        json={"substituteId": b})
        assert r.status_code == 200, r.text


# ---------- batch map endpoint ----------

def test_map_returns_both_directions_with_qty(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.get("/api/parts/substitutes/map", headers=admin_h)
    assert r.status_code == 200, r.text
    m = r.json()["map"]
    # The shorted part lists both substitutes, with raw warehouse qty.
    by_id = {s["id"]: s for s in m["sb-short"]}
    assert set(by_id) == {"sb-sub1", "sb-sub2"}
    assert by_id["sb-sub1"]["qty"] == 8
    assert by_id["sb-sub1"]["stockCode"] == "T350-SUB1"
    assert by_id["sb-sub1"]["name"] == "مقاومت ۱۰ کیلو جایگزین تست"
    assert by_id["sb-sub1"]["value"] == "10k"
    assert by_id["sb-sub2"]["qty"] == 0
    # Symmetry: the substitute side lists the shorted part back.
    assert [s["id"] for s in m["sb-sub1"]] == ["sb-short"]
    assert m["sb-sub1"][0]["qty"] == 1
    # The all-out pair is present too, so the UI can say so plainly.
    assert [s["id"] for s in m["sb-short2"]] == ["sb-sub3"]
    assert m["sb-short2"][0]["qty"] == 0
    assert [s["id"] for s in m["sb-sub3"]] == ["sb-short2"]


def test_map_excludes_parts_without_substitutes(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.get("/api/parts/substitutes/map", headers=admin_h)
    assert r.status_code == 200, r.text
    assert "sb-ok" not in r.json()["map"]


def test_map_empty_when_no_pairs(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    with main.SessionLocal() as db:
        db.query(main.PartSubstitute).delete(synchronize_session=False)
        db.commit()
    r = client.get("/api/parts/substitutes/map", headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json() == {"map": {}}


def test_map_requires_session_and_preview_can_read(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.get("/api/parts/substitutes/map")
    assert r.status_code in (401, 403), r.text
    viewer_h = _session(client, VIEWER)
    r = client.get("/api/parts/substitutes/map", headers=viewer_h)
    assert r.status_code == 200, r.text
    assert "sb-short" in r.json()["map"]


# ---------- qty in the single-part endpoint (Stage A response) ----------

def test_single_endpoint_details_include_qty(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    r = client.get("/api/parts/sb-short/substitutes", headers=admin_h)
    assert r.status_code == 200, r.text
    by_id = {s["id"]: s for s in r.json()["substitutes"]}
    assert by_id["sb-sub1"]["qty"] == 8
    assert by_id["sb-sub2"]["qty"] == 0


def test_map_skips_orphan_rows(client):
    """A pair naming a deleted part must not leak into the map."""
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") != "sb-sub2"]
        row.data = json.dumps(data)
        db.commit()
    r = client.get("/api/parts/substitutes/map", headers=admin_h)
    assert r.status_code == 200, r.text
    assert [s["id"] for s in r.json()["map"]["sb-short"]] == ["sb-sub1"]
