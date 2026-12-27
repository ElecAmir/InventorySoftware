import base64

from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_state_requires_authentication_and_is_not_cached():
    with TestClient(main.app) as client:
        # Keep cleanup inside the test database only; stale sessions from an
        # interrupted test run must not make this login nondeterministic.
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()

        unauthenticated = client.get("/api/state")
        assert unauthenticated.status_code == 401

        login = client.post("/api/login", headers=auth())
        assert login.status_code == 200
        session_headers = {**auth(), "X-Session-Id": login.json()["session_id"]}
        basic_only = client.get("/api/state", headers=auth())
        assert basic_only.status_code == 401
        authenticated = client.get("/api/state", headers=session_headers)
        assert authenticated.status_code == 200
        assert authenticated.headers["cache-control"] == "no-store"
        assert "parts" in authenticated.json()
