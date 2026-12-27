import base64
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123", session_id=None):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}"}
    if session_id is not None:
        headers["X-Session-Id"] = session_id
    return headers


def new_session(client):
    response = client.post("/api/login", headers=auth())
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def test_data_and_admin_routes_require_active_device_session():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).delete()
            db.commit()
        session_id = new_session(client)
        no_session = auth()
        valid = auth(session_id=session_id)

        for path in ("/api/state", "/api/history", "/api/users"):
            assert client.get(path, headers=no_session).status_code == 401, path
            response = client.get(path, headers=valid)
            assert response.status_code == 200, (path, response.status_code, response.text)

        assert client.post("/api/session/heartbeat", headers=no_session).status_code == 401
        assert client.post("/api/session/heartbeat", headers=valid).status_code == 200


def test_replaced_unknown_and_expired_sessions_are_rejected():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).delete()
            db.add(main.UserSession(id="active-admin-session", username="admin"))
            db.add(main.UserSession(id="expired-admin-session", username="admin",
                                    last_seen=datetime.utcnow() - timedelta(seconds=main.SESSION_TTL + 1)))
            db.commit()

        for session_id in ("unknown-session", "expired-admin-session"):
            response = client.get("/api/history", headers=auth(session_id=session_id))
            assert response.status_code == 401, (session_id, response.status_code, response.text)

        response = client.get("/api/users", headers=auth(session_id="active-admin-session"))
        assert response.status_code == 200
        with main.SessionLocal() as db:
            active = db.query(main.UserSession).filter_by(id="active-admin-session").first()
            assert active is not None
            assert active.last_seen >= datetime.utcnow() - timedelta(seconds=5)
