"""Tests for lightweight /api/state/version endpoint & scope tracking."""
import json
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")


def _login_session(client, creds=ADMIN):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=creds[0]).delete(synchronize_session=False)
        db.query(main.Lock).delete(synchronize_session=False)
        db.commit()
    r = client.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _get_state_and_lock(client, headers):
    st = client.get("/api/state", auth=ADMIN, headers=headers)
    assert st.status_code == 200, st.text
    ver = int(st.headers["X-State-Version"])
    lk = client.post("/api/lock/edit", auth=ADMIN, headers=headers)
    assert lk.status_code == 200, lk.text
    tok = lk.json()["token"]
    return st.json(), ver, {**headers, "X-Edit-Token": tok}


def test_state_version_requires_session():
    with TestClient(main.app) as client:
        r = client.get("/api/state/version", auth=ADMIN)
        assert r.status_code == 401


def test_state_version_unchanged_and_scoped_deltas():
    with TestClient(main.app) as client:
        h = _login_session(client)
        payload, ver0, edit_h = _get_state_and_lock(client, h)
        try:
            # Snapshot original data for cleanup
            orig_payload = json.loads(json.dumps(payload))

            # Unchanged check
            v_same = client.get(f"/api/state/version?since={ver0}", auth=ADMIN, headers=h)
            assert v_same.status_code == 200
            assert v_same.json() == {"version": ver0, "changed": False}

            # 1) Pallets-only edit -> scope includes 'pal', NOT 'inv' or 'prj'
            p1 = json.loads(json.dumps(payload))
            p1.setdefault("pallets", []).append({"id": "pal-ls-1", "name": "پالت لایوسینک", "groupId": None, "note": ""})
            s1 = client.put("/api/state", auth=ADMIN, headers={**edit_h, "X-State-Version": str(ver0)}, json=p1)
            assert s1.status_code == 200, s1.text
            ver1 = s1.json()["version"]

            d1 = client.get(f"/api/state/version?since={ver0}", auth=ADMIN, headers=h).json()
            assert d1["changed"] is True
            assert d1["version"] == ver1
            assert d1["by"] == "admin"
            assert d1["full"] is False
            assert "pal" in d1["scopes"]
            assert "inv" not in d1["scopes"]
            assert "prj" not in d1["scopes"]

            # 2) Parts-only edit -> scope includes 'inv' and 'pur', NOT 'pal' or 'prj'
            p2 = json.loads(json.dumps(p1))
            p2.setdefault("parts", []).append({
                "id": "part-ls-1", "name": "قطعه لایوسینک", "stockCode": "LS-001",
                "qty": 5, "unit": "عدد", "value": "", "attrs": {}
            })
            s2 = client.put("/api/state", auth=ADMIN, headers={**edit_h, "X-State-Version": str(ver1)}, json=p2)
            assert s2.status_code == 200, s2.text
            ver2 = s2.json()["version"]

            d2 = client.get(f"/api/state/version?since={ver1}", auth=ADMIN, headers=h).json()
            assert d2["changed"] is True
            assert "inv" in d2["scopes"]
            assert "prj" not in d2["scopes"]

            # Querying from ver0 aggregates both transitions ('pal' and 'inv')
            d_agg = client.get(f"/api/state/version?since={ver0}", auth=ADMIN, headers=h).json()
            assert "pal" in d_agg["scopes"] and "inv" in d_agg["scopes"]
            assert d_agg["full"] is False

            # Restore original state for cleanliness
            client.put("/api/state", auth=ADMIN, headers={**edit_h, "X-State-Version": str(ver2)}, json=orig_payload)
        finally:
            client.delete("/api/lock/edit", auth=ADMIN, headers=edit_h)
