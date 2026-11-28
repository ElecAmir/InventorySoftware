"""GitHub Releases updater: admin-only, offline-safe, with a safe installer.

All network access is monkeypatched; no real GitHub request is made. The
installer is exercised against a throwaway project tree so the real
inventory.db is never touched.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("update_viewer", "viewer123")
REPO = "https://github.com/amir/inventory-releases"


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def _session(client):
    with main.SessionLocal() as db:
        for name in (ADMIN[0], VIEWER[0]):
            db.query(main.UserSession).filter(main.UserSession.username == name).delete(
                synchronize_session=False)
        db.commit()
    r = client.post("/api/login", auth=ADMIN)
    assert r.status_code == 200, r.text
    created = client.post("/api/users", auth=ADMIN,
                          headers={"X-Session-Id": r.json()["session_id"]},
                          json={"username": VIEWER[0], "password": VIEWER[1], "can_edit": False})
    assert created.status_code in (200, 409), created.text
    return {"X-Session-Id": r.json()["session_id"]}


@pytest.fixture()
def updater_env(client, tmp_path, monkeypatch):
    version_file = tmp_path / "version.json"
    version_file.write_text(json.dumps({"version": "55.0.0", "label": "v55",
                                        "backupVersion": 3, "shell": 63}), encoding="utf-8")
    update_dir = tmp_path / "_updates"
    update_dir.mkdir()
    monkeypatch.setattr(main, "_VERSION_FILE", str(version_file))
    monkeypatch.setattr(main, "_UPDATE_DIR", str(update_dir))
    monkeypatch.setattr(main, "_UPDATE_CACHE", {})
    payload = b"PK-fake-release-payload-for-checksum-test"
    sha = hashlib.sha256(payload).hexdigest()
    release = {"tag_name": "v56.0.0", "name": "نسخه ۵۶", "body": "رفع چند باگ مهم",
               "published_at": "2026-11-27T12:00:00Z",
               "assets": [
                   {"name": "inventory-v56.zip", "size": len(payload),
                    "browser_download_url": "https://assets.example/inventory-v56.zip"},
                   {"name": "update-manifest.json", "size": 1,
                    "browser_download_url": "https://assets.example/update-manifest.json"},
               ]}
    manifest = {"version": "56.0.0", "tag": "v56.0.0", "asset": "inventory-v56.zip",
                "sha256": sha, "notes": "رفع چند باگ مهم"}

    def fake_get(url, timeout=12):
        if "releases/latest" in url:
            return json.dumps(release).encode("utf-8")
        if url.endswith("update-manifest.json"):
            return json.dumps(manifest).encode("utf-8")
        if url.endswith("inventory-v56.zip"):
            return payload
        raise AssertionError("unexpected URL " + url)

    monkeypatch.setattr(main, "_http_get", fake_get)
    return {"version_file": version_file, "update_dir": update_dir, "payload": payload,
            "sha": sha, "release": release}


def test_admin_only_config_and_validation(client, _session, updater_env):
    r = client.get("/api/update/config", auth=ADMIN, headers=_session)
    assert r.status_code == 200 and r.json()["currentVersion"] == "55.0.0"
    bad = client.put("/api/update/config", auth=ADMIN, headers=_session,
                     json={"repoUrl": "https://gitlab.com/a/b"})
    assert bad.status_code == 400
    good = client.put("/api/update/config", auth=ADMIN, headers=_session,
                      json={"repoUrl": REPO, "enabled": True, "intervalMinutes": 45})
    assert good.status_code == 200 and good.json()["repoUrl"] == REPO

    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(main.UserSession.username == VIEWER[0]).delete(
            synchronize_session=False)
        db.commit()
    rv = client.post("/api/login", auth=VIEWER)
    assert rv.status_code == 200
    vh = {"X-Session-Id": rv.json()["session_id"]}
    assert client.get("/api/update/config", auth=VIEWER, headers=vh).status_code == 403
    assert client.get("/api/update/status", auth=VIEWER, headers=vh).status_code == 403
    assert client.post("/api/update/check", auth=VIEWER, headers=vh).status_code == 403
    assert client.get("/api/update/history", auth=VIEWER, headers=vh).status_code == 403


def test_check_compare_and_history(client, _session, updater_env):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True and body["latestVersion"] == "56.0.0"
    assert body["latestAsset"] == "inventory-v56.zip" and body["latestSize"] > 0
    hist = client.get("/api/update/history", auth=ADMIN, headers=_session).json()["rows"]
    assert any(x["status"] == "available" and x["toVersion"] == "56.0.0" for x in hist)

    updater_env["version_file"].write_text(json.dumps({"version": "99.0.0"}), encoding="utf-8")
    main._UPDATE_CACHE.clear()
    r2 = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r2.status_code == 200 and r2.json()["available"] is False


def test_check_is_silent_when_offline(client, _session, updater_env, monkeypatch):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    def offline(url, timeout=12):
        raise OSError("offline-simulated")
    monkeypatch.setattr(main, "_http_get", offline)
    main._UPDATE_CACHE.clear()
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200 and r.json()["lastStatus"] == "offline"
    assert "offline-simulated" in r.json()["lastError"]


def test_prepare_writes_one_click_script(client, _session, updater_env):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    r = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["checksumVerified"] is True and body["script"].endswith(".bat")
    script = os.path.join(str(updater_env["update_dir"]), body["script"])
    text = open(script, "r", encoding="utf-8").read()
    assert "installer.py" in text and "inventory-v56" in text
    assert not re.search(r"[\u4e00-\u9fff]", text)
    dl = client.get("/api/update/script/" + body["tag"], auth=ADMIN, headers=_session)
    assert dl.status_code == 200
    hist = client.get("/api/update/history", auth=ADMIN, headers=_session).json()["rows"]
    assert any(x["status"] == "prepared" and x["toVersion"] == "56.0.0" for x in hist)
    with main.SessionLocal() as db:
        tables = main._server_tables_payload(db)
    assert "update_config" in tables and "update_history" in tables


def test_installer_keeps_database_and_protected_files(tmp_path):
    root = tmp_path / "project"
    (root / "app" / "frontend").mkdir(parents=True)
    (root / "tools" / "update").mkdir(parents=True)
    (root / "app" / "main.py").write_text("OLD MAIN", encoding="utf-8")
    (root / "app" / "frontend" / "index.html").write_text("OLD HTML", encoding="utf-8")
    (root / "app" / "version.json").write_text('{"version":"55.0.0"}', encoding="utf-8")
    (root / "port.txt").write_text("8123", encoding="utf-8")
    db_path = root / "app" / "inventory.db"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE app_state (id INTEGER PRIMARY KEY, data TEXT)")
    con.execute("INSERT INTO app_state VALUES (1, 'keep-me')")
    con.commit()
    con.close()
    shutil.copy2(os.path.join(os.path.dirname(main.__file__), "..", "tools", "update", "installer.py"),
                 root / "tools" / "update" / "installer.py")

    zpath = tmp_path / "release.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("app/main.py", "NEW MAIN")
        zf.writestr("app/frontend/index.html", "NEW HTML")
        zf.writestr("app/version.json", '{"version":"56.0.0"}')
        zf.writestr("app/inventory.db", "BAD DB")

    proc = subprocess.run(
        [sys.executable, str(root / "tools" / "update" / "installer.py"), str(zpath), "v56.0.0"],
        input="\n\n", text=True, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "NEW MAIN"
    assert (root / "app" / "frontend" / "index.html").read_text(encoding="utf-8") == "NEW HTML"
    assert (root / "port.txt").read_text(encoding="utf-8") == "8123"
    con = sqlite3.connect(db_path)
    row = con.execute("SELECT data FROM app_state WHERE id=1").fetchone()
    con.close()
    assert row == ("keep-me",)
    backups = list((root / "_update_backups").glob("backup-v56.0.0-*"))
    assert len(backups) == 1 and (backups[0] / "inventory.db").is_file()
    con = sqlite3.connect(backups[0] / "inventory.db")
    assert con.execute("SELECT data FROM app_state WHERE id=1").fetchone() == ("keep-me",)
    con.close()
