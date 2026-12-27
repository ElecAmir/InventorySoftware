import base64

from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_same_user_can_reacquire_edit_lock_after_reload():
    with TestClient(main.app) as client:
        # Make login deterministic if an interrupted run left a device session.
        # This touches only the database configured for the test process.
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.query(main.Lock).filter_by(resource="edit").delete()
            db.commit()

        login = client.post("/api/login", headers=auth())
        assert login.status_code == 200
        headers = {**auth(), "X-Session-Id": login.json()["session_id"]}
        first = client.post("/api/lock/edit", headers=headers)
        assert first.status_code == 200
        first_token = first.json()["token"]

        # A reload loses the in-memory token; the same active device session remains.
        second = client.post("/api/lock/edit", headers=headers)
        assert second.status_code == 200
        # v88 (A12): re-acquiring the lock as the same user returns the SAME
        # token instead of silently killing the other tab's edit session.
        assert second.json()["token"] == first_token

        with main.SessionLocal() as db:
            db.query(main.Lock).filter_by(resource="edit").delete()
            db.commit()
