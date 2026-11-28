"""Regression test: a merged 'id, id' X-Session-Id header (caused by setting
the same XHR header twice) must still match the stored session, so logout
really deletes it and the user can log in again. It must also not break the
heartbeat validation."""
import base64

from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123", session_id=None):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}"}
    if session_id is not None:
        headers["X-Session-Id"] = session_id
    return headers


def test_merged_session_header_still_matches_on_logout_and_heartbeat():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()

        first = client.post("/api/login", headers=auth())
        assert first.status_code == 200, first.text
        session_id = first.json()["session_id"]
        merged = f"{session_id}, {session_id}"

        # Heartbeat with the merged header must validate the session.
        heartbeat = client.post("/api/session/heartbeat", headers=auth(session_id=merged))
        assert heartbeat.status_code == 200, heartbeat.text

        # Logout with the merged header must delete the session row.
        logged_out = client.delete("/api/session", headers=auth(session_id=merged))
        assert logged_out.status_code == 200, logged_out.text
        with main.SessionLocal() as db:
            assert db.query(main.UserSession).filter_by(username="admin").count() == 0

        # Same account can log in again afterwards.
        second = client.post("/api/login", headers=auth())
        assert second.status_code == 200, second.text
        assert second.json()["session_id"] != session_id
