import base64

from fastapi.testclient import TestClient

import main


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


def teardown_function():
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.commit()


def test_network_info_admin_sees_port_ips_urls():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        r = client.get("/api/network", headers=admin)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["port"] == main.PORT
        assert isinstance(body["ips"], list) and len(body["ips"]) > 0
        assert body["urls"] == [f"http://{ip}:{main.PORT}" for ip in body["ips"]]


def test_network_info_forbidden_for_non_admin():
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            from main import User, pwd_context
            if not db.query(User).filter_by(username="tmpviewer2").first():
                db.add(User(username="tmpviewer2", hashed_password=pwd_context.hash("x1y2z3a4"),
                            can_edit=False))
                db.commit()
            db.query(main.UserSession).filter_by(username="tmpviewer2").delete()
            db.commit()
        r = client.post("/api/login", headers=auth("tmpviewer2", "x1y2z3a4"))
        assert r.status_code == 200, r.text
        viewer = {**auth("tmpviewer2", "x1y2z3a4"), "X-Session-Id": r.json()["session_id"]}
        try:
            assert client.get("/api/network", headers=viewer).status_code == 403
        finally:
            with main.SessionLocal() as db:
                db.query(main.UserSession).filter_by(username="tmpviewer2").delete()
                db.query(main.User).filter_by(username="tmpviewer2").delete()
                db.commit()


def test_network_info_requires_login():
    with TestClient(main.app) as client:
        assert client.get("/api/network").status_code in (401, 403)
