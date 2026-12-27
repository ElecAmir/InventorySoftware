import base64
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_second_device_login_is_rejected_without_invalidating_first():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()

        first = client.post("/api/login", headers=auth())
        assert first.status_code == 200
        first_id = first.json()["session_id"]
        first_headers = {**auth(), "X-Session-Id": first_id}
        assert client.get("/api/state", headers=first_headers).status_code == 200
        assert client.get("/api/state", headers=auth()).status_code == 401

        second = client.post("/api/login", headers=auth())
        assert second.status_code == 409
        assert "روی دستگاه دیگری" in second.json()["detail"]

        # Explicit takeover with the password ends the other session and logs
        # in here (recovery when an unload beacon never arrived).
        takeover = client.post("/api/login", headers={**auth(), "X-Takeover": "true"})
        assert takeover.status_code == 200, takeover.text
        assert takeover.json()["session_id"] != first_id
        assert client.post("/api/session/heartbeat", headers=first_headers).status_code == 401
        with main.SessionLocal() as db:
            rows = db.query(main.UserSession).filter_by(username="admin").all()
            assert len(rows) == 1
            assert rows[0].id == takeover.json()["session_id"]
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()


def test_expired_session_does_not_block_new_device():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.add(main.UserSession(id="expired-test-session", username="admin",
                                    last_seen=datetime.utcnow() - timedelta(seconds=main.SESSION_TTL + 1)))
            db.commit()

        response = client.post("/api/login", headers=auth())
        assert response.status_code == 200
        with main.SessionLocal() as db:
            rows = db.query(main.UserSession).filter_by(username="admin").all()
            assert len(rows) == 1
            assert rows[0].id == response.json()["session_id"]


def test_session_ttl_is_generous_enough_for_background_tabs():
    # Regression: a 90s TTL kicked users out of edit mode whenever a tab was
    # throttled or the machine slept, forcing a manual re-login. The frontend
    # now self-heals with silent re-login, but the backstop must still
    # tolerate multi-minute gaps without expiring live users.
    assert main.SESSION_TTL >= 600


def test_unload_beacon_ends_session_so_reload_can_log_in_again():
    # Reload == logged out: the pagehide beacon (no auth headers possible)
    # must delete the session row and the edit lock, otherwise the next
    # login is wrongly rejected as "already active on another device".
    # text/plain proves the endpoint does not depend on the content type.
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()

        first = client.post("/api/login", headers=auth())
        assert first.status_code == 200
        first_id = first.json()["session_id"]
        first_headers = {**auth(), "X-Session-Id": first_id}
        lock = client.post("/api/lock/edit", headers=first_headers)
        assert lock.status_code == 200

        bye = client.post("/api/session/bye", content='{"session_id": "%s"}' % first_id,
                          headers={"Content-Type": "text/plain"})
        assert bye.status_code == 200, bye.text
        with main.SessionLocal() as db:
            assert db.query(main.UserSession).filter_by(username="admin").count() == 0
            assert db.query(main.Lock).filter_by(resource="edit").count() == 0

        second = client.post("/api/login", headers=auth())
        assert second.status_code == 200, second.text
        assert second.json()["session_id"] != first_id
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()


def test_unload_beacon_is_idempotent_and_needs_an_id():
    with TestClient(main.app) as client:
        assert client.post("/api/session/bye", json={"session_id": "no-such-session"}).status_code == 200
        assert client.post("/api/session/bye", json={}).status_code == 400


def test_logout_removes_session_and_same_account_can_log_in_again():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()

        first = client.post("/api/login", headers=auth())
        assert first.status_code == 200
        first_id = first.json()["session_id"]
        logged_out = client.delete("/api/session", headers={**auth(), "X-Session-Id": first_id})
        assert logged_out.status_code == 200
        with main.SessionLocal() as db:
            assert db.query(main.UserSession).filter_by(username="admin").count() == 0

        second = client.post("/api/login", headers=auth())
        assert second.status_code == 200, second.text
        assert second.json()["session_id"] != first_id


def test_logout_without_session_id_clears_only_authenticated_users_sessions():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.query(main.UserSession).filter_by(username="Amir").delete()
            db.add(main.UserSession(id="admin-session", username="admin"))
            db.add(main.UserSession(id="amir-session", username="Amir"))
            db.commit()

        response = client.delete("/api/session", headers=auth())
        assert response.status_code == 200
        with main.SessionLocal() as db:
            assert db.query(main.UserSession).filter_by(username="admin").count() == 0
            assert db.query(main.UserSession).filter_by(username="Amir").count() == 1


def test_login_returns_created_at_and_seed_backfills_missing():
    # Uses a throwaway account so the real users' dates are never touched.
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()
        r = client.post("/api/login", headers=auth())
        assert r.status_code == 200
        with main.SessionLocal() as db:
            row = db.query(main.User).filter_by(username="admin").first()
            assert r.json()["created_at"] == row.created_at.isoformat()
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()

        with main.SessionLocal() as db:
            db.query(main.User).filter_by(username="tmpdate").delete()
            db.add(main.User(username="tmpdate",
                             hashed_password=main.pwd_context.hash("x1234567"),
                             created_at=None))
            db.commit()

        import base64
        tok = base64.b64encode(b"tmpdate:x1234567").decode()
        r = client.post("/api/login", headers={"Authorization": f"Basic {tok}"})
        assert r.status_code == 200
        # NULL date is returned as-is here; the backfill below covers display.
        assert "created_at" in r.json()

        with main.SessionLocal() as db:
            main.seed_data(db)
            row = db.query(main.User).filter_by(username="tmpdate").first()
            assert row.created_at is not None
            db.query(main.UserSession).filter_by(username="tmpdate").delete()
            db.query(main.User).filter_by(username="tmpdate").delete()
            db.commit()
