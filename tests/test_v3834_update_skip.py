"""v3.8.34: skipping a release must not pin the updater to it.

Scenario reported by Amirhosein: installed 3.8.31, update check found
3.8.32 and its installer was prepared/downloaded but not installed;
3.8.33 was then released, yet every script download still gave the
3.8.32 installer and no download button for 3.8.33 appeared.

Root cause: a prepared installer was only cleared when the release
stopped being newer than the installed version. When a *newer* release
superseded the prepared one, prepared_tag stayed on the old tag, and
the UI shows the download button only when nothing is prepared.
"""
import hashlib
import json
import os

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
REPO = "https://github.com/amir/inventory-releases"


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
def skip_env(client, _session, tmp_path, monkeypatch):
    """Installed 3.8.31; the 'latest' release can be swapped 32 -> 33."""
    version_file = tmp_path / "version.json"
    version_file.write_text(json.dumps(
        {"version": "3.8.31", "label": "3.8.31", "backupVersion": 4, "shell": 111}),
        encoding="utf-8")
    update_dir = tmp_path / "_updates"
    update_dir.mkdir()
    monkeypatch.setattr(main, "_VERSION_FILE", str(version_file))
    monkeypatch.setattr(main, "_UPDATE_DIR", str(update_dir))
    monkeypatch.setattr(main, "_UPDATE_CACHE", {})

    state = {"version": "3.8.32"}
    payloads = {v: ("PK-release-" + v).encode()
                for v in ("3.8.32", "3.8.33", "3.8.34")}
    calls = []

    def release_json(version):
        base = ("https://github.com/amir/inventory-releases/releases/download/v%s/"
                % version)
        return {"tag_name": "v" + version, "name": "نسخه " + version,
                "body": "notes " + version,
                "published_at": "2026-12-28T12:00:00Z",
                "assets": [
                    {"name": "Inventory_Project_v%s_codeonly.zip" % version,
                     "size": len(payloads[version]),
                     "browser_download_url":
                         base + "Inventory_Project_v%s_codeonly.zip" % version},
                    {"name": "update-manifest.json", "size": 1,
                     "browser_download_url": base + "update-manifest.json"},
                ]}

    def fake_open(url, timeout=12, headers=None):
        calls.append({"url": url, "headers": dict(headers or {})})
        if "releases/latest" in url:
            # Honour conditional requests like GitHub: an ETag matching
            # the current release answers 304, anything else 200.
            etag = '"release-%s"' % state["version"]
            if (headers or {}).get("If-None-Match") == etag:
                return _FakeResp(b"", {"ETag": etag}, status=304)
            return _FakeResp(json.dumps(release_json(state["version"])).encode(),
                             {"ETag": etag})
        for version, payload in payloads.items():
            if url.endswith("v%s/update-manifest.json" % version):
                manifest = {"version": version, "tag": "v" + version,
                            "asset": "Inventory_Project_v%s_codeonly.zip" % version,
                            "sha256": hashlib.sha256(payload).hexdigest()}
                return _FakeResp(json.dumps(manifest).encode())
            if url.endswith("Inventory_Project_v%s_codeonly.zip" % version):
                return _FakeResp(payload, {"Content-Length": str(len(payload))})
        raise AssertionError("unexpected URL " + str(url))

    monkeypatch.setattr(main, "_http_open", fake_open)
    with main.SessionLocal() as db:
        row = main._update_config_row(db)
        main._reset_update_result(row)
        db.commit()
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO, "enabled": True, "intervalMinutes": 60})
    return {"state": state, "update_dir": update_dir, "calls": calls,
            "version_file": version_file}



def test_skipped_release_is_superseded_by_newer_one(client, _session, skip_env):
    # 3.8.31 installed, 3.8.32 found and prepared, not installed.
    body = client.post("/api/update/check?force=1", auth=ADMIN,
                       headers=_session).json()
    assert body["available"] is True and body["latestVersion"] == "3.8.32"
    prepared = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["script"] == "install-v3.8.32.bat"
    assert (skip_env["update_dir"] / "install-v3.8.32.bat").is_file()

    # 3.8.33 is released; a fresh check must offer 33, not pin 32.
    skip_env["state"]["version"] = "3.8.33"
    body = client.post("/api/update/check?force=1", auth=ADMIN,
                       headers=_session).json()
    assert body["available"] is True and body["latestVersion"] == "3.8.33"
    assert body["latestTag"] == "v3.8.33"
    # The stale prepared installer is superseded and removed.
    assert body["preparedTag"] == "" and body["preparedFile"] == ""
    assert not (skip_env["update_dir"] / "install-v3.8.32.bat").exists()
    stale = client.get("/api/update/script/v3.8.32", auth=ADMIN, headers=_session)
    assert stale.status_code == 404

    # Downloading now prepares 33 with its own script and checksum.
    prepared = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["tag"] == "v3.8.33"
    assert prepared.json()["script"] == "install-v3.8.33.bat"
    assert prepared.json()["checksumVerified"] is True
    script = client.get("/api/update/script/v3.8.33", auth=ADMIN, headers=_session)
    assert script.status_code == 200
    assert "v3.8.33" in script.text


def test_detected_but_not_prepared_release_moves_on(client, _session, skip_env):
    body = client.post("/api/update/check?force=1", auth=ADMIN,
                       headers=_session).json()
    assert body["latestVersion"] == "3.8.32" and body["preparedTag"] == ""
    skip_env["state"]["version"] = "3.8.33"
    body = client.post("/api/update/check?force=1", auth=ADMIN,
                       headers=_session).json()
    assert body["latestVersion"] == "3.8.33"
    prepared = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert prepared.json()["script"] == "install-v3.8.33.bat"


def test_force_check_never_answers_from_conditional_cache(client, _session, skip_env):
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    skip_env["calls"].clear()
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    latest_calls = [c for c in skip_env["calls"] if "releases/latest" in c["url"]]
    assert latest_calls, "force check must ask GitHub again"
    for call in latest_calls:
        assert "If-None-Match" not in call["headers"]
        assert "If-Modified-Since" not in call["headers"]


def test_auto_check_also_supersedes_prepared(client, _session, skip_env):
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    skip_env["state"]["version"] = "3.8.33"
    main._UPDATE_CACHE.clear()  # cache window elapsed, as in the auto loop
    body = client.post("/api/update/check?force=0", auth=ADMIN,
                       headers=_session).json()
    assert body["latestVersion"] == "3.8.33"
    assert body["preparedTag"] == ""


def test_up_to_date_after_skip(client, _session, skip_env):
    client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    # User installed 3.8.33 manually; release is no longer newer.
    skip_env["state"]["version"] = "3.8.33"
    skip_env["version_file"].write_text(json.dumps(
        {"version": "3.8.33", "label": "3.8.33", "backupVersion": 4, "shell": 113}),
        encoding="utf-8")
    body = client.post("/api/update/check?force=1", auth=ADMIN,
                       headers=_session).json()
    assert body["available"] is False and body["lastStatus"] == "current"
    assert body["preparedTag"] == "" and body["preparedFile"] == ""


def test_frontend_offers_download_when_prepared_is_stale():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "app", "frontend", "index.html"),
              encoding="utf-8") as fh:
        html = fh.read()
    # Download button must not be hidden merely because *something* is
    # prepared; only a prepared installer for the latest tag counts.
    assert "st.preparedTag===st.latestTag" in html
    assert "st.available&&!st.preparedTag" not in html
