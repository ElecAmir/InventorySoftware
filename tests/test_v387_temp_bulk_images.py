"""TEMP (v3.8.7): bulk Mouser image download — REMOVE with the tool.

The tool is temporary (filling the 2000-part test database) and will be
deleted later together with the TEMP blocks in app/main.py and
app/frontend/index.html. These tests mock the HTTP fetch: Mouser's image
host is Akamai-blocked from the sandbox, so no real download happens.
"""
import base64
import io
import json
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")


def _basic(creds):
    tok = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {tok}"}


def _login(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=creds[0]).delete(
            synchronize_session=False)
        db.query(main.Lock).filter_by(user=creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", headers=_basic(creds))
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _jpeg_bytes():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (24, 18), (200, 30, 30)).save(buf, "JPEG")
    return buf.getvalue()


def _part(pid, image_url=None):
    part = {
        "id": pid, "name": "قطعه تست 387", "stockCode": "T387-" + pid[-6:],
        "value": "", "locationId": None, "palletId": None,
        "projectRef": None, "qty": 5, "unit": "عدد", "buyDate": "",
        "source": "Mouser", "price": 1.5, "note": "", "attrs": {},
        "lowMin": None, "imgLink": "",
        "imgLink2": "https://www.mouser.com/ProductDetail/X/Y?qs=zz",
    }
    if image_url:
        part["mouser"] = {"imagePath": image_url,
                          "mouserPartNumber": "000-" + pid[-6:]}
    return part


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        with main.SessionLocal() as db:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap = (row.data, row.version) if row else None
            img_ids = {pid for (pid,) in db.query(main.PartImage.part_id).all()}
        yield c
        main._TEMP_BULK_STOP.set()
        with main.SessionLocal() as db:
            db.query(main.PartImage).filter(
                ~main.PartImage.part_id.in_(img_ids or {""})).delete(
                synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            if snap is not None:
                row = db.query(main.AppState).filter(
                    main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()
        with main._TEMP_BULK_LOCK:
            main._TEMP_BULK_STATE.update({
                "state": "idle", "total": 0, "done": 0, "ok": 0,
                "failed": 0, "existing": 0, "noUrl": 0, "upgraded": 0,
                "kept": 0, "skippedManual": 0, "upgrade": False,
                "current": "", "failures": [], "startedAt": "",
                "finishedAt": "", "message": ""})


def _seed(parts):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        ids = {p["id"] for p in parts}
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") not in ids] + parts
        row.data = json.dumps(data, ensure_ascii=False)
        db.commit()


def _wait_done(c, headers, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = c.get("/api/temp/mouser-bulk-images/status", headers=headers)
        assert r.status_code == 200, r.text
        if r.json()["state"] in ("done", "stopped", "error"):
            return r.json()
        time.sleep(0.05)
    raise AssertionError("bulk job did not finish")


def test_bulk_download_ok_blocked_and_network_failure(client, monkeypatch):
    tag = uuid.uuid4().hex[:8]
    ok_id, blocked_id, net_id, have_id, nourl_id = (
        f"t387-{tag}-{n}" for n in ("ok", "blk", "net", "have", "nourl"))
    _seed([
        _part(ok_id, "https://www.mouser.com/images/ok.jpg"),
        _part(blocked_id, "https://www.mouser.com/images/blocked.jpg"),
        _part(net_id, "https://www.mouser.com/images/net.jpg"),
        _part(have_id, "https://www.mouser.com/images/have.jpg"),
        _part(nourl_id),
    ])
    with main.SessionLocal() as db:
        main._store_part_image(db, have_id, _jpeg_bytes(), "image/jpeg",
                               "https://www.mouser.com/images/have.jpg")

    def fake_fetch(url, hd_only=False):
        if url.endswith("ok.jpg"):
            return _jpeg_bytes(), url
        if url.endswith("blocked.jpg"):
            return (b"<html><title>Access to this page has been "
                    b"denied.</title>"), url
        raise OSError("network down")

    monkeypatch.setattr(main, "_temp_bulk_fetch_image", fake_fetch)
    monkeypatch.setattr(main, "_TEMP_BULK_PACE_SECONDS", 0)
    headers = _login(client, ADMIN)
    r = client.post("/api/temp/mouser-bulk-images/start", headers=headers)
    assert r.status_code == 200, r.text
    status = _wait_done(client, headers)
    assert status["state"] == "done"
    assert status["total"] == 3
    assert status["ok"] == 1
    assert status["failed"] == 2
    assert status["existing"] >= 1
    assert status["noUrl"] >= 1
    assert len(status["failures"]) == 2
    with main.SessionLocal() as db:
        row = db.query(main.PartImage).filter_by(part_id=ok_id).first()
        assert row is not None and row.file_name and row.sha256
        assert db.query(main.PartImage).filter_by(
            part_id=blocked_id).first() is None
        assert db.query(main.PartImage).filter_by(
            part_id=net_id).first() is None


def test_bulk_download_admin_only(client):
    username = "t387-viewer-" + uuid.uuid4().hex[:6]
    with main.SessionLocal() as db:
        db.add(main.User(username=username,
                         hashed_password=main.pwd_context.hash("viewer123"),
                         is_admin=False, can_edit=False))
        db.commit()
    try:
        headers = _login(client, (username, "viewer123"))
        for method, path in (
                ("POST", "/api/temp/mouser-bulk-images/start"),
                ("GET", "/api/temp/mouser-bulk-images/status"),
                ("POST", "/api/temp/mouser-bulk-images/stop")):
            r = client.request(method, path, headers=headers)
            assert r.status_code == 403, (method, path, r.status_code)
    finally:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username=username).delete(
                synchronize_session=False)
            db.query(main.User).filter_by(username=username).delete(
                synchronize_session=False)
            db.commit()


def test_bulk_download_stop(client, monkeypatch):
    tag = uuid.uuid4().hex[:8]
    parts = [_part(f"t387-{tag}-{i:02d}",
                   f"https://www.mouser.com/images/{i}.jpg")
             for i in range(20)]
    _seed(parts)
    gate = threading.Event()

    def slow_fetch(url, hd_only=False):
        gate.wait(timeout=10)
        return _jpeg_bytes(), url

    monkeypatch.setattr(main, "_temp_bulk_fetch_image", slow_fetch)
    monkeypatch.setattr(main, "_TEMP_BULK_PACE_SECONDS", 0)
    headers = _login(client, ADMIN)
    r = client.post("/api/temp/mouser-bulk-images/start", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "running"
    # second start while running is a no-op returning current status
    r2 = client.post("/api/temp/mouser-bulk-images/start", headers=headers)
    assert r2.status_code == 200 and r2.json()["state"] == "running"
    r3 = client.post("/api/temp/mouser-bulk-images/stop", headers=headers)
    assert r3.status_code == 200, r3.text
    gate.set()  # let the in-flight download finish; loop must then stop
    status = _wait_done(client, headers)
    assert status["state"] == "stopped"
    assert status["done"] < status["total"]
