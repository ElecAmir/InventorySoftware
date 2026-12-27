"""UTF-8 (Persian) Basic-auth credentials must work end to end.

Before the fix, starlette's HTTPBasic decoded the base64 payload as ASCII
(401 for any Persian byte) and the frontend btoa() threw on Persian input,
so an account with a Persian username or password could never sign in.
Every test cleans up its own sessions/users so the single-device rule and
later tests are not contaminated.
"""
import base64

import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _clean_own_sessions():
    # Earlier test files may leave an active admin session behind; the
    # single-device rule would then reject this file's logins with 409.
    # Clear only the users this file touches, before each test.
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username.in_(["admin", "علی", "o'connor"])
        ).delete(synchronize_session=False)
        db.commit()
    yield


def _login(client, username, password):
    return client.post("/api/login", auth=(username, password))


def _admin_login(client):
    r = _login(client, "admin", "admin123")
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


def _logout(client, username, password, sid):
    r = client.delete("/api/session", auth=(username, password),
                      headers={"X-Session-Id": sid})
    assert r.status_code == 200, r.text


def test_persian_user_full_lifecycle(client):
    admin_sid = _admin_login(client)
    ah = {"X-Session-Id": admin_sid}
    try:
        r = client.post("/api/users", auth=("admin", "admin123"), headers=ah,
                        json={"username": "علی", "password": "رمز۱۲۳۴۵", "can_edit": True})
        assert r.status_code == 200, r.text
        # httpx encodes Basic auth as UTF-8, exactly like the fixed frontend.
        r = _login(client, "علی", "رمز۱۲۳۴۵")
        assert r.status_code == 200, r.text
        sid = r.json()["session_id"]
        assert r.json()["can_edit"] is True
        r = client.get("/api/state", auth=("علی", "رمز۱۲۳۴۵"),
                       headers={"X-Session-Id": sid})
        assert r.status_code == 200
        r = client.put("/api/password", auth=("علی", "رمز۱۲۳۴۵"),
                       headers={"X-Session-Id": sid},
                       json={"old_password": "رمز۱۲۳۴۵", "new_password": "تازه۴۵۶۷"})
        assert r.status_code == 200, r.text
        # The password changed, so logout must use the NEW password; the old
        # one is already invalid (that 401 is asserted below).
        _logout(client, "علی", "تازه۴۵۶۷", sid)
        assert _login(client, "علی", "رمز۱۲۳۴۵").status_code == 401
        r = _login(client, "علی", "تازه۴۵۶۷")
        assert r.status_code == 200, r.text
        _logout(client, "علی", "تازه۴۵۶۷", r.json()["session_id"])
        r = client.delete("/api/users/علی", auth=("admin", "admin123"), headers=ah)
        assert r.status_code == 200, r.text
    finally:
        _logout(client, "admin", "admin123", admin_sid)


def test_ascii_regression_and_auth_errors(client):
    assert _login(client, "admin", "wrong-pass").status_code == 401
    assert client.post("/api/login").status_code == 401
    assert client.get("/api/state").status_code == 401
    # invalid base64 / non-UTF-8 payload must be a clean 401, not a 500
    bad = base64.b64encode(b"\xff\xfe:pass").decode()
    r = client.post("/api/login", headers={"Authorization": "Basic " + bad})
    assert r.status_code == 401
    r = client.post("/api/login", headers={"Authorization": "Basic !!!not-base64!!!"})
    assert r.status_code == 401
    sid = _admin_login(client)
    r = client.get("/api/state", auth=("admin", "admin123"),
                   headers={"X-Session-Id": sid})
    assert r.status_code == 200
    _logout(client, "admin", "admin123", sid)


def test_username_charset_guard(client):
    sid = _admin_login(client)
    ah = {"X-Session-Id": sid}
    try:
        for bad_name in ("a:b", "x\ny", "bad\x7fname"):
            r = client.post("/api/users", auth=("admin", "admin123"), headers=ah,
                            json={"username": bad_name, "password": "pass1234"})
            assert r.status_code == 400, (bad_name, r.text)
        # Persian letters and apostrophes are allowed (handlers escape them)
        r = client.post("/api/users", auth=("admin", "admin123"), headers=ah,
                        json={"username": "o'connor", "password": "pass1234"})
        assert r.status_code == 200, r.text
        r = client.delete("/api/users/o'connor", auth=("admin", "admin123"), headers=ah)
        assert r.status_code == 200, r.text
    finally:
        _logout(client, "admin", "admin123", sid)
