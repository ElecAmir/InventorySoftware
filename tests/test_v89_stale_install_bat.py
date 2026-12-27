"""v89 A19 residual: clearing stale prepared-update state must also delete
the old install-<tag>.bat under _updates/.

The v88 fix cleared preparedTag/preparedFile when the release became
"current" (fresh-check and 304 paths) and when the repo link changed, but
the .bat file itself stayed on disk — still downloadable by exact tag via
/api/update/script/{tag}. These tests seed a stale prepared entry plus its
.bat and decoys (the downloaded zip and an install bat for another tag)
and assert only the stale tag's bat is removed. No network is touched —
the GitHub updater is monkeypatched at _http_open like test_github_update.py.
"""
import hashlib
import json
import os
import urllib.error

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
REPO = "https://github.com/amir/inventory-releases"
OTHER_REPO = "https://github.com/amir/other-releases"


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def _session(client):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == ADMIN[0]).delete(synchronize_session=False)
        db.commit()
    r = client.post("/api/login", auth=ADMIN)
    assert r.status_code == 200, r.text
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
    state = {"release_tag": "v56.0.0", "version": "56.0.0",
             "manifest_ok": True}

    def _release(tag, version):
        base = ("https://github.com/amir/inventory-releases/releases/download/%s/" % tag)
        return {"tag_name": tag, "name": "نسخه", "body": "notes",
                "published_at": "2026-11-27T12:00:00Z",
                "assets": [
                    {"name": "inventory-%s.zip" % tag, "size": len(payload),
                     "browser_download_url": base + "inventory-%s.zip" % tag},
                    {"name": "update-manifest.json", "size": 1,
                     "browser_download_url": base + "update-manifest.json"},
                ]}

    def _manifest(tag, version):
        return {"version": version, "tag": tag,
                "asset": "inventory-%s.zip" % tag,
                "sha256": sha, "notes": "notes"}

    def fake_open(url, timeout=12, headers=None):
        if "releases/latest" in url:
            etag = '"release-%s"' % state["release_tag"]
            if (headers or {}).get("If-None-Match") == etag:
                raise urllib.error.HTTPError(url, 304, "not modified", {}, None)
            return _FakeResp(json.dumps(
                _release(state["release_tag"], state["version"])).encode("utf-8"),
                {"ETag": etag})
        if url.endswith("update-manifest.json"):
            if not state["manifest_ok"]:
                raise urllib.error.URLError("manifest unreachable")
            return _FakeResp(json.dumps(
                _manifest(state["release_tag"], state["version"])).encode("utf-8"))
        if url.endswith(".zip"):
            return _FakeResp(payload, {"Content-Length": str(len(payload))})
        raise AssertionError("unexpected URL " + str(url))

    monkeypatch.setattr(main, "_http_open", fake_open)

    def set_local_version(version):
        version_file.write_text(json.dumps(
            {"version": version, "label": "v" + version,
             "backupVersion": 3, "shell": 63}), encoding="utf-8")

    return {"version_file": version_file, "update_dir": update_dir,
            "payload": payload, "sha": sha, "state": state,
            "set_local_version": set_local_version}


def _set_prepared(tag, filename):
    with main.SessionLocal() as db:
        row = main._update_config_row(db)
        row.prepared_tag = tag
        row.prepared_file = filename
        db.commit()


def _seed_stale_bat(update_dir, tag="v58.0.0"):
    """A stale prepared installer plus decoys that must survive."""
    stale = update_dir / ("install-%s.bat" % tag)
    stale.write_text("@echo off\r\n", encoding="utf-8")
    decoy_zip = update_dir / ("%s-inventory-%s.zip" % (tag, tag))
    decoy_zip.write_bytes(b"PK-fake-old-download")
    decoy_bat = update_dir / "install-v99.0.0.bat"
    decoy_bat.write_text("@echo off\r\n", encoding="utf-8")
    return {"stale": stale, "zip": decoy_zip, "other_bat": decoy_bat}


def _assert_stale_gone_decoys_survive(files):
    assert not files["stale"].exists(), "stale install bat must be deleted"
    assert files["zip"].exists(), "downloaded zip must survive"
    assert files["other_bat"].exists(), "another tag's install bat must survive"


# =====================================================================
# A19 residual — fresh-check path: release already current
# =====================================================================
def test_v89_stale_install_bat_deleted_when_release_is_current(
        client, _session, updater_env):
    updater_env["set_local_version"]("56.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    _set_prepared("v58.0.0", "install-v58.0.0.bat")
    files = _seed_stale_bat(updater_env["update_dir"])
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "current"
    assert body["preparedTag"] == "" and body["preparedFile"] == ""
    _assert_stale_gone_decoys_survive(files)


# =====================================================================
# A19 residual — 304 path: unchanged release, still "current"
# =====================================================================
def test_v89_stale_install_bat_deleted_on_unchanged_check(
        client, _session, updater_env):
    updater_env["set_local_version"]("56.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    assert r.json()["lastStatus"] == "current"
    _set_prepared("v58.0.0", "install-v58.0.0.bat")
    files = _seed_stale_bat(updater_env["update_dir"])
    # Unchanged release: the conditional request answers 304, and the
    # "current" verdict must still delete the stale install bat.
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "current"
    assert body["preparedTag"] == "" and body["preparedFile"] == ""
    _assert_stale_gone_decoys_survive(files)


# =====================================================================
# A live preparation must NOT be deleted: a newer release is available
# =====================================================================
def test_v89_live_prepared_bat_survives_when_release_is_newer(
        client, _session, updater_env):
    updater_env["set_local_version"]("55.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    _set_prepared("v56.0.0", "install-v56.0.0.bat")
    live = updater_env["update_dir"] / "install-v56.0.0.bat"
    live.write_text("@echo off\r\n", encoding="utf-8")
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "available"
    assert body["preparedTag"] == "v56.0.0"
    assert body["preparedFile"] == "install-v56.0.0.bat"
    assert live.exists(), "live prepared install bat must survive the check"


# =====================================================================
# A19 residual — repo-change path: _reset_update_result
# =====================================================================
def test_v89_stale_install_bat_deleted_on_repo_change(
        client, _session, updater_env):
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    _set_prepared("v58.0.0", "install-v58.0.0.bat")
    files = _seed_stale_bat(updater_env["update_dir"])
    r = client.put("/api/update/config", auth=ADMIN, headers=_session,
                   json={"repoUrl": OTHER_REPO})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["preparedTag"] == "" and body["preparedFile"] == ""
    _assert_stale_gone_decoys_survive(files)


# =====================================================================
# Best-effort: a prepared entry with no bat on disk must not fail check
# =====================================================================
def test_v89_missing_stale_bat_does_not_fail_check(
        client, _session, updater_env):
    updater_env["set_local_version"]("56.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    _set_prepared("v58.0.0", "install-v58.0.0.bat")
    # No install-v58.0.0.bat file exists under _updates/.
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "current"
    assert body["preparedTag"] == "" and body["preparedFile"] == ""


# =====================================================================
# Guard: a stored prepared_file that does not match its tag is left alone
# =====================================================================
def test_v89_mismatched_prepared_file_is_left_alone(
        client, _session, updater_env):
    updater_env["set_local_version"]("56.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    _set_prepared("v58.0.0", "something-else.bat")
    other = updater_env["update_dir"] / "install-v58.0.0.bat"
    other.write_text("@echo off\r\n", encoding="utf-8")
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "current"
    assert body["preparedTag"] == "" and body["preparedFile"] == ""
    assert other.exists(), "bat whose stored name mismatches its tag is untouched"
