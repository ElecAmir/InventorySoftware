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
import urllib.error
import zipfile
from datetime import datetime, timedelta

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


class _FakeResp:
    """Minimal stand-in for the object urllib.request.urlopen returns."""

    def __init__(self, body, headers=None, status=200):
        self._body = body
        self._pos = 0
        self.headers = headers or {}
        self.status = status

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self._body) - self._pos
        chunk = self._body[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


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
    base = "https://github.com/amir/inventory-releases/releases/download/v56.0.0/"
    release = {"tag_name": "v56.0.0", "name": "نسخه ۵۶", "body": "رفع چند باگ مهم",
               "published_at": "2026-11-27T12:00:00Z",
               "assets": [
                   {"name": "inventory-v56.zip", "size": len(payload),
                    "browser_download_url": base + "inventory-v56.zip"},
                   {"name": "update-manifest.json", "size": 1,
                    "browser_download_url": base + "update-manifest.json"},
               ]}
    manifest = {"version": "56.0.0", "tag": "v56.0.0", "asset": "inventory-v56.zip",
                "sha256": sha, "notes": "رفع چند باگ مهم"}
    open_calls = []

    # Everything the updater fetches goes through _http_open, so the tests
    # never reach the network while the real _http_get / _http_download run.
    def fake_open(url, timeout=12, headers=None):
        open_calls.append({"url": url, "headers": dict(headers or {})})
        if "releases/latest" in url:
            return _FakeResp(json.dumps(release).encode("utf-8"),
                             {"ETag": '"release-v56"'})
        if url.endswith("update-manifest.json"):
            return _FakeResp(json.dumps(manifest).encode("utf-8"))
        if url.endswith("inventory-v56.zip"):
            return _FakeResp(payload, {"Content-Length": str(len(payload))})
        raise AssertionError("unexpected URL " + str(url))

    monkeypatch.setattr(main, "_http_open", fake_open)
    return {"version_file": version_file, "update_dir": update_dir, "payload": payload,
            "sha": sha, "release": release, "open_calls": open_calls}


def test_admin_only_config_and_validation(client, _session, updater_env):
    r = client.get("/api/update/config", auth=ADMIN, headers=_session)
    assert r.status_code == 200 and r.json()["currentVersion"] == "55.0.0"
    bad = client.put("/api/update/config", auth=ADMIN, headers=_session,
                     json={"repoUrl": "https://gitlab.com/a/b"})
    assert bad.status_code == 400
    good = client.put("/api/update/config", auth=ADMIN, headers=_session,
                      json={"repoUrl": REPO, "enabled": True, "intervalMinutes": 45})
    assert good.status_code == 200 and good.json()["repoUrl"] == REPO
    assert good.json()["intervalMinutes"] == 60
    too_big = client.put("/api/update/config", auth=ADMIN, headers=_session,
                         json={"repoUrl": REPO, "intervalMinutes": 5000})
    assert too_big.json()["intervalMinutes"] == 1440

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
    def offline(url, timeout=12, headers=None, meta=None):
        raise OSError("offline-simulated")
    monkeypatch.setattr(main, "_http_get", offline)
    main._UPDATE_CACHE.clear()
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200 and r.json()["lastStatus"] == "offline"
    assert "offline-simulated" in r.json()["lastError"]


def test_missing_releases_is_not_reported_as_offline(client, _session, updater_env, monkeypatch):
    """A 404 means GitHub answered: the link has no release, we are online."""
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    first = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session).json()
    assert first["available"] is True

    def not_found(url, timeout=12, headers=None, meta=None):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(main, "_http_get", not_found)
    main._UPDATE_CACHE.clear()
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "no_releases"
    assert "404" in body["lastError"]
    # The release GitHub no longer reports must not keep showing as available.
    assert body["available"] is False and body["latestVersion"] == ""


def test_rate_limit_is_not_reported_as_offline(client, _session, updater_env, monkeypatch):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})

    def limited(url, timeout=12, headers=None, meta=None):
        raise urllib.error.HTTPError(url, 403, "rate limited", {}, None)

    monkeypatch.setattr(main, "_http_get", limited)
    main._UPDATE_CACHE.clear()
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    assert r.json()["lastStatus"] == "rate_limited"


def test_changing_repo_drops_the_old_repo_result(client, _session, updater_env):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    first = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session).json()
    assert first["available"] is True
    prepared = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["tag"]

    # The cache entry of the old repo must go away with it.
    main._UPDATE_CACHE[REPO.lower()] = {"at": 0, "info": {}}
    other = "https://github.com/amir/another-repo"
    body = client.put("/api/update/config", auth=ADMIN, headers=_session,
                      json={"repoUrl": other}).json()
    assert body["repoUrl"] == other
    # Nothing has been checked on the new repo yet: no stale badge, no stale
    # installer, and the auto-check timer starts from scratch.
    assert body["available"] is False
    assert body["latestVersion"] == "" and body["latestTag"] == ""
    assert body["latestNotes"] == "" and body["latestAsset"] == ""
    assert body["lastStatus"] == "" and body["lastError"] == ""
    assert body["lastCheckAt"] == ""
    assert body["preparedTag"] == "" and body["preparedFile"] == ""
    with main._UPDATE_CACHE_LOCK:
        assert REPO.lower() not in main._UPDATE_CACHE

    # Saving the same repo again must keep the result that belongs to it.
    checked = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session).json()
    assert checked["available"] is True
    kept = client.put("/api/update/config", auth=ADMIN, headers=_session,
                      json={"repoUrl": other, "enabled": False, "intervalMinutes": 180}).json()
    assert kept["enabled"] is False and kept["intervalMinutes"] == 180
    assert kept["available"] is True and kept["lastCheckAt"] != ""
    assert kept["latestVersion"] == "56.0.0"


def test_clearing_repo_marks_not_configured_and_clears_result(client, _session, updater_env):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    body = client.put("/api/update/config", auth=ADMIN, headers=_session,
                      json={"repoUrl": ""}).json()
    assert body["lastStatus"] == "not_configured"
    assert body["available"] is False
    assert body["latestVersion"] == "" and body["latestNotes"] == ""
    assert body["latestAsset"] == "" and body["lastCheckAt"] == ""
    assert body["preparedTag"] == "" and body["preparedFile"] == ""


def test_release_files_are_only_fetched_from_github(client, _session, updater_env):
    """The asset URL comes from third-party JSON: refuse it before any GET."""
    updater_env["release"]["assets"][0]["browser_download_url"] = \
        "https://evil.example/inventory-v56.zip"
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    r = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert r.status_code == 400, r.text
    assert "گیتهاب" in r.json()["detail"]
    assert not any("evil.example" in c["url"] for c in updater_env["open_calls"])


def test_manifest_from_another_host_is_ignored(client, _session, updater_env):
    updater_env["release"]["assets"][1]["browser_download_url"] = \
        "https://evil.example/update-manifest.json"
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    body = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session).json()
    # the manifest is optional: fall back to the release tag, fetch nothing else
    assert body["available"] is True and body["latestVersion"] == "v56.0.0"
    assert not any("evil.example" in c["url"] for c in updater_env["open_calls"])


def _wrap_zip_open(monkeypatch, updater_env, fake_zip):
    real_open = main._http_open

    def opened(url, timeout=12, headers=None):
        if str(url).endswith("inventory-v56.zip"):
            return fake_zip()
        return real_open(url, timeout=timeout, headers=headers)

    monkeypatch.setattr(main, "_http_open", opened)


def test_oversized_asset_is_refused_while_streaming_and_leaves_nothing(client, _session,
                                                                      updater_env, monkeypatch):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    monkeypatch.setattr(main, "UPDATE_MAX_ASSET_BYTES", 8)
    _wrap_zip_open(monkeypatch, updater_env, lambda: _FakeResp(b"0123456789abcdef"))
    r = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert r.status_code == 413, r.text
    assert list(updater_env["update_dir"].iterdir()) == []


def test_declared_content_length_over_the_cap_is_refused_before_writing(client, _session,
                                                                       updater_env, monkeypatch):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    monkeypatch.setattr(main, "UPDATE_MAX_ASSET_BYTES", 8)
    _wrap_zip_open(monkeypatch, updater_env,
                   lambda: _FakeResp(b"small", {"Content-Length": "999999"}))
    r = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert r.status_code == 413, r.text
    assert list(updater_env["update_dir"].iterdir()) == []


def test_unchanged_release_is_answered_from_the_stored_result(client, _session,
                                                              updater_env, monkeypatch):
    client.put("/api/update/config", auth=ADMIN, headers=_session, json={"repoUrl": REPO})
    first = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session).json()
    assert first["available"] is True
    # nothing was known yet, so the first request carries no validator
    assert updater_env["open_calls"][0]["headers"].get("If-None-Match") is None

    seen = []

    def not_modified(url, timeout=12, headers=None, meta=None):
        seen.append(dict(headers or {}))
        return main._NOT_MODIFIED

    monkeypatch.setattr(main, "_http_get", not_modified)
    # v3.8.34: the ETag shortcut belongs to the auto-check; a forced
    # manual check reads the current release unconditionally so a
    # skipped version cannot pin the updater. Expire the cache window
    # and let the non-forced check ask GitHub conditionally.
    with main._UPDATE_CACHE_LOCK:
        main._UPDATE_CACHE[REPO.lower()]["at"] = 0
    second = client.post("/api/update/check?force=0", auth=ADMIN, headers=_session).json()
    assert second["lastStatus"] == "available" and second["latestVersion"] == "56.0.0"
    assert second["lastCheckAt"] and second["lastError"] == ""
    assert seen and seen[0].get("If-None-Match") == '"release-v56"'
    # the release details stay cached, so an install can still be prepared
    with main._UPDATE_CACHE_LOCK:
        cached = main._UPDATE_CACHE.get(REPO.lower()) or {}
    assert cached.get("info", {}).get("assetUrl")
    r = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text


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


def test_auto_check_respects_configured_interval():
    row = main.UpdateConfig(id=1, interval_minutes=60, enabled=True)
    now = main.server_now()
    row.last_check_at = now - timedelta(minutes=30)
    assert main._should_auto_check(row, now) is False
    row.last_check_at = now - timedelta(minutes=61)
    assert main._should_auto_check(row, now) is True
    row.interval_minutes = 1440
    row.last_check_at = now - timedelta(minutes=100)
    assert main._should_auto_check(row, now) is False


def test_installer_keeps_database_and_protected_files(tmp_path):
    root = tmp_path / "project"
    (root / "app" / "frontend").mkdir(parents=True)
    (root / "tools" / "update").mkdir(parents=True)
    (root / "app" / "main.py").write_text("OLD MAIN", encoding="utf-8")
    (root / "app" / "frontend" / "index.html").write_text("OLD HTML", encoding="utf-8")
    (root / "app" / "frontend" / "manifest.webmanifest").write_text("OLD MANIFEST", encoding="utf-8")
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
    # v76: validate_zip() requires the license module as source, and the
    # installer must copy it (allow-list regression test lives in
    # tests/test_license.py; this one keeps the DB-protection test green).
    lic_src = os.path.join(os.path.dirname(main.__file__), "licensing.py")
    with open(lic_src, encoding="utf-8") as _fh:
        lic_text = _fh.read()
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("app/main.py", "NEW MAIN")
        zf.writestr("app/frontend/index.html", "NEW HTML")
        zf.writestr("app/frontend/manifest.webmanifest", '{"name":"new"}')
        zf.writestr("app/version.json", '{"version":"56.0.0"}')
        zf.writestr("app/licensing.py", lic_text)
        zf.writestr("app/inventory.db", "BAD DB")

    proc = subprocess.run(
        [sys.executable, str(root / "tools" / "update" / "installer.py"), str(zpath), "v56.0.0"],
        input="\n\n", text=True, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "NEW MAIN"
    assert (root / "app" / "licensing.py").read_text(encoding="utf-8") == lic_text
    assert (root / "app" / "frontend" / "index.html").read_text(encoding="utf-8") == "NEW HTML"
    assert (root / "app" / "frontend" / "manifest.webmanifest").read_text(encoding="utf-8") == '{"name":"new"}'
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


# =====================================================================
# v84: the installer wipes the previous version's source files before
# copying the new release, so files the new release no longer ships do
# not linger next to the new code. Protected files and personal
# non-source files must survive; the wipe must never run before the
# backup that makes everything recoverable.
# =====================================================================
def _v84_release_zip(tmp_path, lic_text):
    zpath = tmp_path / "release-v84.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("app/main.py", "NEW MAIN")
        zf.writestr("app/frontend/index.html", "NEW HTML")
        zf.writestr("app/licensing.py", lic_text)
        zf.writestr("app/version.json", '{"version":"56.0.0"}')
    return zpath


def _v84_tree(tmp_path, corrupt_db=False):
    """Throwaway old tree: stale source files + everything that must survive.

    Returns (root, wal_conn): in the healthy case the DB is in real WAL mode
    and wal_conn is the still-open connection that keeps the genuine
    inventory.db-wal / -shm files on disk (SQLite deletes them when the last
    connection closes, so a planted fake -wal would vanish on first open).
    """
    root = tmp_path / "project"
    (root / "app" / "frontend").mkdir(parents=True)
    (root / "tools" / "update").mkdir(parents=True)
    # --- stale source files the new release no longer ships ---
    (root / "tools" / "update" / "stale_old_module.py").write_text("STALE", encoding="utf-8")
    (root / "app" / "frontend" / "stale-old.html").write_text("STALE", encoding="utf-8")
    (root / "app" / "old-subdir").mkdir(parents=True)
    (root / "app" / "old-subdir" / "stale.py").write_text("STALE", encoding="utf-8")
    # --- old files the new release DOES still ship (wiped, then re-copied) ---
    (root / "app" / "main.py").write_text("OLD MAIN", encoding="utf-8")
    (root / "app" / "frontend" / "index.html").write_text("OLD HTML", encoding="utf-8")
    (root / "app" / "version.json").write_text('{"version":"55.0.0"}', encoding="utf-8")
    # --- protected: must survive untouched ---
    (root / "port.txt").write_text("8123", encoding="utf-8")
    db_path = root / "app" / "inventory.db"
    wal_conn = None
    if corrupt_db:
        db_path.write_bytes(b"this is not a sqlite database at all")
    else:
        wal_conn = sqlite3.connect(db_path)
        wal_conn.execute("PRAGMA journal_mode=WAL")
        wal_conn.execute("CREATE TABLE app_state (id INTEGER PRIMARY KEY, data TEXT)")
        wal_conn.execute("INSERT INTO app_state VALUES (1, 'keep-me')")
        wal_conn.commit()
        assert (root / "app" / "inventory.db-wal").is_file()
        assert (root / "app" / "inventory.db-shm").is_file()
    (root / "venv").mkdir()
    (root / "venv" / "pyvenv.cfg").write_text("home = C:\\Python314\n", encoding="utf-8")
    (root / "venv" / "keep.py").write_text("VENV KEEP", encoding="utf-8")
    (root / "_updates").mkdir()
    (root / "_updates" / "inventory-v56.zip").write_bytes(b"downloaded-release")
    (root / "app" / "__pycache__").mkdir()
    (root / "app" / "__pycache__" / "old.pyc").write_bytes(b"\x00" * 16)
    # --- personal files: non-source stays, source-extension is wiped ---
    (root / "my-notes.xyz").write_text("PERSONAL", encoding="utf-8")
    (root / "my-notes.txt").write_text("PERSONAL TXT", encoding="utf-8")
    shutil.copy2(os.path.join(os.path.dirname(main.__file__), "..", "tools", "update", "installer.py"),
                 root / "tools" / "update" / "installer.py")
    return root, wal_conn


def test_installer_wipes_stale_source_files_but_keeps_protected(tmp_path):
    root, wal_conn = _v84_tree(tmp_path)
    lic_src = os.path.join(os.path.dirname(main.__file__), "licensing.py")
    with open(lic_src, encoding="utf-8") as fh:
        lic_text = fh.read()
    zpath = _v84_release_zip(tmp_path, lic_text)

    try:
        proc = subprocess.run(
            [sys.executable, str(root / "tools" / "update" / "installer.py"), str(zpath), "v56.0.0"],
            input="\n\n", text=True, capture_output=True, timeout=60)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "Step 3/5" in proc.stdout and "Step 5/5" in proc.stdout

        # stale files are gone, and the dir that held only a stale file is gone
        assert not (root / "tools" / "update" / "stale_old_module.py").exists()
        assert not (root / "app" / "frontend" / "stale-old.html").exists()
        assert not (root / "app" / "old-subdir" / "stale.py").exists()
        assert not (root / "app" / "old-subdir").exists()
        # the running installer itself survives the wipe
        assert (root / "tools" / "update" / "installer.py").is_file()
        # new files are present, version updated, marker written
        assert (root / "app" / "main.py").read_text(encoding="utf-8") == "NEW MAIN"
        assert (root / "app" / "frontend" / "index.html").read_text(encoding="utf-8") == "NEW HTML"
        assert (root / "app" / "licensing.py").read_text(encoding="utf-8") == lic_text
        assert json.loads((root / "app" / "version.json").read_text(encoding="utf-8"))["version"] == "56.0.0"
        marker = json.loads((root / "_update_backups" / "last-install.json").read_text(encoding="utf-8"))
        assert marker["to"] == "v56.0.0" and marker["from"] == "55.0.0"
        # protected files intact (the WAL sidecars are still live: wal_conn open)
        assert (root / "port.txt").read_text(encoding="utf-8") == "8123"
        assert (root / "app" / "inventory.db-wal").is_file()
        assert (root / "app" / "inventory.db-wal").stat().st_size > 0
        assert (root / "app" / "inventory.db-shm").is_file()
        assert (root / "venv" / "pyvenv.cfg").read_text(encoding="utf-8").startswith("home = ")
        assert (root / "venv" / "keep.py").read_text(encoding="utf-8") == "VENV KEEP"
        assert (root / "_updates" / "inventory-v56.zip").read_bytes() == b"downloaded-release"
        assert (root / "app" / "__pycache__" / "old.pyc").read_bytes() == b"\x00" * 16
        assert (root / "my-notes.xyz").read_text(encoding="utf-8") == "PERSONAL"
        # DB rows intact
        con = sqlite3.connect(root / "app" / "inventory.db")
        assert con.execute("SELECT data FROM app_state WHERE id=1").fetchone() == ("keep-me",)
        con.close()
        # a personal .txt IS a source extension, so the wipe removes it — but it
        # is recoverable from the backup made seconds earlier
        assert not (root / "my-notes.txt").exists()
        backups = list((root / "_update_backups").glob("backup-v56.0.0-*"))
        assert len(backups) == 1
        with zipfile.ZipFile(backups[0] / "previous-source.zip") as zf:
            names = zf.namelist()
        assert "my-notes.txt" in names
        assert "tools/update/stale_old_module.py" in names
        assert "app/frontend/stale-old.html" in names
        assert "app/old-subdir/stale.py" in names
    finally:
        wal_conn.close()


def test_installer_wipe_never_runs_before_backup(tmp_path):
    root, _wal_conn = _v84_tree(tmp_path, corrupt_db=True)
    lic_src = os.path.join(os.path.dirname(main.__file__), "licensing.py")
    with open(lic_src, encoding="utf-8") as fh:
        lic_text = fh.read()
    zpath = _v84_release_zip(tmp_path, lic_text)
    before = {str(p.relative_to(root)) for p in root.rglob("*")
              if p.is_file() and "_update_backups" not in p.parts}

    proc = subprocess.run(
        [sys.executable, str(root / "tools" / "update" / "installer.py"), str(zpath), "v56.0.0"],
        input="\n\n", text=True, capture_output=True, timeout=60)
    assert proc.returncode != 0
    assert "Database backup FAILED" in proc.stdout + proc.stderr
    assert "Step 3/5" not in proc.stdout
    after = {str(p.relative_to(root)) for p in root.rglob("*")
             if p.is_file() and "_update_backups" not in p.parts}
    assert after == before
    # the stale files in particular are all still there
    assert (root / "tools" / "update" / "stale_old_module.py").is_file()
    assert (root / "app" / "frontend" / "stale-old.html").is_file()
    assert (root / "app" / "old-subdir" / "stale.py").is_file()
    assert (root / "my-notes.txt").is_file()
    assert not (root / "_update_backups" / "last-install.json").exists()
