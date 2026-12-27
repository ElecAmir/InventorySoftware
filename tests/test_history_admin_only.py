"""The server audit trail (فعالیت‌های کاربران) is admin-only data.

Both modes of GET /api/history must refuse a non-admin account with a 403 that
explains why, because the frontend renders that reason verbatim.
"""

import base64

from fastapi.testclient import TestClient

import main

VIEWER = "tmpviewer_hist"
VIEWER_PASS = "x1y2z3a4"


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def login_headers(client, username="admin", password="admin123"):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=username).delete()
        db.commit()
    r = client.post("/api/login", headers=auth(username, password))
    assert r.status_code == 200, r.text
    return {**auth(username, password), "X-Session-Id": r.json()["session_id"]}


def ensure_viewer():
    with main.SessionLocal() as db:
        if not db.query(main.User).filter_by(username=VIEWER).first():
            db.add(main.User(username=VIEWER, hashed_password=main.pwd_context.hash(VIEWER_PASS),
                             can_edit=False))
            db.commit()


def drop_viewer():
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=VIEWER).delete()
        db.query(main.User).filter_by(username=VIEWER).delete()
        db.commit()


def test_admin_can_read_both_modes():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        page = client.get("/api/history?page=1&per_page=5", headers=admin)
        assert page.status_code == 200, page.text
        body = page.json()
        assert set(body) >= {"rows", "page", "pages", "per_page", "total"}

        plain = client.get("/api/history?limit=5", headers=admin)
        assert plain.status_code == 200, plain.text
        assert isinstance(plain.json(), list)


def test_non_admin_is_refused_with_reason():
    ensure_viewer()
    with TestClient(main.app) as client:
        viewer = login_headers(client, VIEWER, VIEWER_PASS)
        try:
            for url in ("/api/history?page=1&per_page=5", "/api/history?limit=5"):
                r = client.get(url, headers=viewer)
                assert r.status_code == 403, (url, r.text)
                detail = r.json().get("detail", "")
                assert "مدیر سیستم" in detail
                # No audit rows leak through the error response.
                assert "rows" not in r.json()
        finally:
            drop_viewer()


def test_history_requires_login():
    with TestClient(main.app) as client:
        for url in ("/api/history?page=1", "/api/history?limit=5"):
            assert client.get(url).status_code in (401, 403)
