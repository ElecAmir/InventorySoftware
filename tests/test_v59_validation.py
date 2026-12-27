"""v59 validation + security tests.

Pins the v59 spec (server/frontend fixes are implemented in parallel by
other agents; these tests assert the specified behaviour, not the current
code):
- C3  PUT /api/state shape validation (top-level lists, part id, qty)
- M14 duplicate stockCode among new/changed parts (pre-existing dups OK)
- M5  password length (v62): no minimum length; only >72 bytes rejected (login/create/change)
- M6  update checksum required: manifest without a valid sha256 fails
- M7  update URL redirecting to a non-allowed host is rejected
- M8  hostile asset filenames cannot escape the _updates dir / poison .bat
- M1  GET /api/version requires a session

Uses the temp DB from tests/conftest.py; no production data is touched.
"""
import base64
import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect as _sa_inspect

import main

REPO_V59 = "https://github.com/amir/inventory-releases-v59"


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _admin_headers(client):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.commit()
    r = client.post("/api/login", headers=auth())
    assert r.status_code == 200, r.text
    return {**auth(), "X-Session-Id": r.json()["session_id"]}


def _edit_headers(client, headers):
    state = client.get("/api/state", headers=headers)
    assert state.status_code == 200, state.text
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    return edit


def _is_persian(text):
    return any("\u0600" <= ch <= "\u06FF" for ch in (text or ""))


@pytest.fixture()
def clean_env():
    """Snapshot the shared temp-DB rows these tests mutate, start from a
    confirmed clock, and restore everything afterwards."""
    # First test in the process: the lifespan has not migrated the temp DB
    # yet, so there is nothing to snapshot. Run the same migrate+seed the
    # lifespan runs instead of skipping the snapshot: skipping it once let a
    # state write leak into later files (and a stale _STATE_CACHE entry
    # served it back under the restored version).
    if not _sa_inspect(main.engine).has_table("server_time"):
        main.migrate_database()
        with main.SessionLocal() as db:
            main.seed_data(db)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        db.commit()
        srow = db.query(main.AppState).filter(main.AppState.id == 1).first()
        saved_state = (srow.data, srow.version) if srow else None
        trow = db.query(main.ServerTime).filter_by(id=1).first()
        saved_time = (trow.offset_seconds, trow.source, trow.clock_ok,
                      trow.last_error, trow.provider, trow.clock_source,
                      trow.synced_at) if trow else None
        urow = db.query(main.UpdateConfig).filter(main.UpdateConfig.id == 1).first()
        saved_cfg = ({c.name: getattr(urow, c.name)
                      for c in main.UpdateConfig.__table__.columns}
                     if urow else None)
        saved_logs = [(l.user, l.action_type, l.item_id, l.details, l.timestamp)
                      for l in db.query(main.Log).order_by(main.Log.id).all()]
        main._save_time_state(db, 0.0, "system")
        main._save_provider(db, "ntp.time.ir")
        main._save_clock_source(db, "internet")
    saved = (saved_state, saved_time, saved_cfg, saved_logs)
    _drop_state_cache()
    yield
    saved_state, saved_time, saved_cfg, saved_logs = saved
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        if saved_state is not None:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            row.data, row.version = saved_state
        if saved_time is not None:
            row = db.query(main.ServerTime).filter_by(id=1).first()
            (row.offset_seconds, row.source, row.clock_ok, row.last_error,
             row.provider, row.clock_source, row.synced_at) = saved_time
            main._TIME_OFFSET["seconds"] = saved_time[0]
        if saved_cfg is not None:
            row = db.query(main.UpdateConfig).filter(main.UpdateConfig.id == 1).first()
            if row is None:
                row = main.UpdateConfig(id=1)
                db.add(row)
            for key, value in saved_cfg.items():
                setattr(row, key, value)
        db.query(main.Log).delete(synchronize_session=False)
        db.add_all([main.Log(user=u, action_type=a, item_id=i, details=d, timestamp=t)
                    for (u, a, i, d, t) in saved_logs])
        db.commit()
    _drop_state_cache()


def _drop_state_cache():
    """GET /api/state caches the decoded payload by version only, and a PUT
    never touches it. Restoring the DB row to an older version would
    otherwise leave a cached payload for that same version serving stale
    data to the next test."""
    with main._STATE_CACHE_LOCK:
        main._STATE_CACHE = {"version": None, "data": None}


PART_A = {"id": "v59-a", "name": "Part A", "qty": 5, "stockCode": "V59-A"}
PART_B = {"id": "v59-b", "name": "Part B", "qty": 3, "stockCode": "V59-B"}


def _seed_parts(client, headers, parts):
    """Store `parts` with a valid save; returns (fresh edit headers, state)."""
    edit = _edit_headers(client, headers)
    base = client.get("/api/state", headers=headers).json()
    base["parts"] = list(parts)
    r = client.put("/api/state", json=base, headers=edit)
    assert r.status_code == 200, r.text
    return _edit_headers(client, headers), client.get("/api/state", headers=headers).json()


# ================= C3: PUT /api/state shape validation =================

def test_state_valid_save_still_succeeds(clean_env):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        _seed_parts(client, headers, [PART_A, PART_B])
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        assert len(base["parts"]) == 2
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 200, r.text


@pytest.mark.parametrize("bad", ["not-a-list", {"id": "x"}, 42])
def test_state_rejects_top_level_key_that_is_not_a_list(clean_env, bad):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        _seed_parts(client, headers, [PART_A])
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        base["parts"] = bad
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 400, r.text
        assert _is_persian(r.json().get("detail", "")), r.json()


def test_state_rejects_part_without_id(clean_env):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        _seed_parts(client, headers, [PART_A])
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        base["parts"] = [{"name": "NoIdPart", "qty": 1, "stockCode": "NOID-1"}] + base["parts"]
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 400, r.text
        assert _is_persian(r.json().get("detail", "")), r.json()


def test_state_rejects_non_numeric_quantity(clean_env):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        _seed_parts(client, headers, [PART_A])
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        bad = dict(base["parts"][0])
        bad["qty"] = "abc"
        base["parts"] = [bad] + base["parts"][1:]
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 400, r.text
        assert _is_persian(r.json().get("detail", "")), r.json()


# ================= M14: duplicate stockCode =================

def test_state_rejects_new_part_duplicating_stock_code(clean_env):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        _seed_parts(client, headers, [PART_A, PART_B])
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        base["parts"] = base["parts"] + [{"id": "v59-c", "name": "Part C",
                                          "qty": 1, "stockCode": "V59-A"}]
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 400, r.text


def test_state_rejects_changed_part_duplicating_stock_code(clean_env):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        _seed_parts(client, headers, [PART_A, PART_B])
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        changed = dict(base["parts"][1])
        changed["stockCode"] = "V59-A"
        base["parts"] = [base["parts"][0], changed]
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 400, r.text


def test_state_rejects_case_insensitive_duplicate_stock_code(clean_env):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        _seed_parts(client, headers, [PART_A])
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        base["parts"] = base["parts"] + [{"id": "v59-c", "name": "Part C",
                                          "qty": 1, "stockCode": "v59-a"}]
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 400, r.text


def test_preexisting_duplicate_stock_code_does_not_block_unrelated_save(clean_env):
    with TestClient(main.app) as client:
        headers = _admin_headers(client)
        # Written straight to the DB, as if it predates the rule: two stored
        # parts already share a code. An unrelated save must still go through.
        with main.SessionLocal() as db:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            data = json.loads(row.data)
            data["parts"] = [
                {"id": "v59-dup-1", "name": "Dup One", "qty": 2, "stockCode": "DUP-1"},
                {"id": "v59-dup-2", "name": "Dup Two", "qty": 4, "stockCode": "DUP-1"},
            ]
            row.data = json.dumps(data)
            db.commit()
        # The write bypassed the API, so any cached state payload is stale:
        # drop it so the GET below really re-reads the row (otherwise the
        # test could pass vacuously on a cached payload without the dups).
        _drop_state_cache()
        edit = _edit_headers(client, headers)
        base = client.get("/api/state", headers=headers).json()
        assert [p.get("stockCode") for p in base["parts"]].count("DUP-1") == 2
        base["parts"] = base["parts"] + [{"id": "v59-ok", "name": "Ok",
                                          "qty": 1, "stockCode": "UNIQUE-1"}]
        r = client.put("/api/state", json=base, headers=edit)
        assert r.status_code == 200, r.text


# ================= M5: password length (v62: no minimum) =================

def test_user_creation_accepts_short_passwords_rejects_overlong(clean_env):
    created = ["v62-short", "v62-short3", "v62-long", "v62-long-fa", "v62-ok72"]
    try:
        with TestClient(main.app) as client:
            admin = _admin_headers(client)
            # Short passwords are fine now: 6 chars and even 3 chars.
            r = client.post("/api/users",
                            json={"username": "v62-short", "password": "abc123"},
                            headers=admin)
            assert r.status_code == 200, r.text
            r = client.post("/api/users",
                            json={"username": "v62-short3", "password": "abc"},
                            headers=admin)
            assert r.status_code == 200, r.text
            # Overlong is still a 400 (>72 bytes).
            assert client.post("/api/users",
                               json={"username": "v62-long", "password": "a" * 73},
                               headers=admin).status_code == 400
            # >72 BYTES, not chars: 37 Persian letters are 74 bytes.
            assert client.post("/api/users",
                               json={"username": "v62-long-fa", "password": "ا" * 37},
                               headers=admin).status_code == 400
            # Boundary is fine: exactly 72 bytes.
            r = client.post("/api/users",
                            json={"username": "v62-ok72", "password": "b" * 72},
                            headers=admin)
            assert r.status_code == 200, r.text
    finally:
        # The short-password users must not leak into later tests.
        with main.SessionLocal() as db:
            db.query(main.User).filter(
                main.User.username.in_(created)).delete(synchronize_session=False)
            db.commit()


def test_password_change_accepts_short_password_rejects_overlong(clean_env):
    # A throwaway user, never the admin: if the implementation accepts the
    # short password, only this user's password changes, and it is deleted
    # afterwards -- no other test can observe it.
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        r = client.post("/api/users",
                        json={"username": "v59-pwuser", "password": "pwuser123"},
                        headers=admin)
        assert r.status_code == 200, r.text
        try:
            with main.SessionLocal() as db:
                db.query(main.UserSession).filter_by(username="v59-pwuser").delete()
                db.commit()
            r = client.post("/api/login", headers=auth("v59-pwuser", "pwuser123"))
            assert r.status_code == 200, r.text
            user_headers = {**auth("v59-pwuser", "pwuser123"),
                            "X-Session-Id": r.json()["session_id"]}
            # A short new password is accepted now (v62).
            assert client.put("/api/password",
                              json={"old_password": "pwuser123", "new_password": "abc"},
                              headers=user_headers).status_code == 200
            # And the user can log in with the short password.
            with main.SessionLocal() as db:
                db.query(main.UserSession).filter_by(username="v59-pwuser").delete()
                db.commit()
            r = client.post("/api/login", headers=auth("v59-pwuser", "abc"))
            assert r.status_code == 200, r.text
            user_headers = {**auth("v59-pwuser", "abc"),
                            "X-Session-Id": r.json()["session_id"]}
            # Overlong is still rejected.
            assert client.put("/api/password",
                              json={"old_password": "abc", "new_password": "a" * 73},
                              headers=user_headers).status_code == 400
            # The user's password is unchanged after the rejected attempt.
            with main.SessionLocal() as db:
                db.query(main.UserSession).filter_by(username="v59-pwuser").delete()
                db.commit()
            assert client.post("/api/login",
                               headers=auth("v59-pwuser", "abc")).status_code == 200
        finally:
            with main.SessionLocal() as db:
                db.query(main.UserSession).filter_by(username="v59-pwuser").delete()
                db.query(main.User).filter_by(username="v59-pwuser").delete()
                db.commit()


# v62: no minimum length -- a wrong password of ANY length is a 401.
def test_login_wrong_short_password_is_401_overlong_is_400(clean_env):
    with TestClient(main.app) as client:
        # Wrong short passwords are 401, never 400 for length.
        assert client.post("/api/login", headers=auth(password="abc12")).status_code == 401
        assert client.post("/api/login", headers=auth(password="ab")).status_code == 401
        # Overlong is still rejected with a 400, never a 500.
        assert client.post("/api/login", headers=auth(password="a" * 73)).status_code == 400
        # A wrong password of valid length is still a plain 401.
        assert client.post("/api/login",
                           headers=auth(password="definitely-wrong")).status_code == 401
        assert client.post("/api/login", headers=auth()).status_code == 200


# ================= M1: /api/version auth =================

def test_version_requires_session(clean_env):
    with TestClient(main.app) as client:
        assert client.get("/api/version").status_code in (401, 403)
        # Basic auth alone is not a session.
        assert client.get("/api/version", headers=auth()).status_code in (401, 403)
        admin = _admin_headers(client)
        r = client.get("/api/version", headers=admin)
        assert r.status_code == 200, r.text
        assert r.json().get("version")


# ================= Update harness (M6/M7/M8) =================

class _FakeResp:
    """Minimal stand-in for the object urllib.request.urlopen returns."""

    def __init__(self, body, headers=None, status=200, url=""):
        self._body = body
        self._pos = 0
        self.headers = headers or {}
        self.status = status
        self._url = url

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self._body) - self._pos
        chunk = self._body[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def geturl(self):
        return self._url

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _setup_updater(tmp_path, monkeypatch, manifest=None, asset_name="inventory-v56.zip",
                   redirect_target=None):
    """Mirror tests/test_github_update.py's updater_env, with a configurable
    manifest / asset name. `redirect_target` serves the asset through a
    redirect: the first hop answers 302 to that host, and the real
    _CheckedRedirectHandler decides whether the opener may follow it."""
    version_file = tmp_path / "version.json"
    version_file.write_text(json.dumps({"version": "55.0.0", "label": "v55",
                                        "backupVersion": 3, "shell": 63}),
                            encoding="utf-8")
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
                   {"name": asset_name, "size": len(payload),
                    "browser_download_url": base + asset_name},
                   {"name": "update-manifest.json", "size": 1,
                    "browser_download_url": base + "update-manifest.json"},
               ]}
    if manifest is None:
        manifest = {"version": "56.0.0", "tag": "v56.0.0", "asset": asset_name,
                    "sha256": sha, "notes": "رفع چند باگ مهم"}
    open_calls = []

    def _serve(url):
        if "releases/latest" in url:
            return _FakeResp(json.dumps(release).encode("utf-8"),
                             {"ETag": '"release-v56"'}, url=url)
        if url.endswith("update-manifest.json"):
            return _FakeResp(json.dumps(manifest).encode("utf-8"), url=url)
        # Any .zip URL serves the payload: the asset itself, and also a
        # redirect target the opener followed to (e.g. objects.githubuser
        # content.com/.../inventory-v56.zip), which does not end in the
        # release asset name.
        if url.lower().endswith(".zip"):
            return _FakeResp(payload, {"Content-Length": str(len(payload))}, url=url)
        raise AssertionError("unexpected URL " + str(url))

    if redirect_target is not None:
        # Two mock levels, because the redirect check lives in _http_open
        # and its exact shape is the implementation's choice: the current
        # code calls urllib.request.urlopen and refuses the answer when
        # geturl() (the final URL after redirects) is not a GitHub host.
        # Mock urlopen as a redirect-following opener: the asset request is
        # answered with content from the redirect target. A build_opener
        # mock is installed too, in case the check moves back into a
        # redirect handler: it asks the passed handler (if any), else
        # applies the same allow-list itself.
        def fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            open_calls.append({"url": url})
            if url.endswith(asset_name):
                return _FakeResp(payload, {"Content-Length": str(len(payload))},
                                 url=redirect_target)
            return _serve(url)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

        def fake_build_opener(*handlers):
            checked = next((h for h in handlers if hasattr(h, "redirect_request")), None)

            class _Opener:
                def open(self, req, timeout=None):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    open_calls.append({"url": url})
                    if (urllib.parse.urlparse(url).hostname == "github.com"
                            and url.endswith(asset_name)):
                        if checked is not None:
                            new_req = checked.redirect_request(
                                req, _FakeResp(b""), 302, "Found",
                                {"location": redirect_target}, redirect_target)
                            return self.open(new_req, timeout)
                        if not main._allowed_update_url(redirect_target):
                            raise urllib.error.HTTPError(
                                redirect_target, 403,
                                "redirect to untrusted host blocked", {}, None)
                        return _serve(redirect_target)
                    return _serve(url)

            return _Opener()

        monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    else:
        def fake_open(url, timeout=12, headers=None):
            open_calls.append({"url": url, "headers": dict(headers or {})})
            return _serve(str(url))

        monkeypatch.setattr(main, "_http_open", fake_open)
    return {"version_file": version_file, "update_dir": update_dir, "payload": payload,
            "sha": sha, "release": release, "manifest": manifest,
            "open_calls": open_calls}


def _configure_repo(client, admin):
    r = client.put("/api/update/config", json={"repoUrl": REPO_V59, "enabled": True},
                   headers=admin)
    assert r.status_code == 200, r.text


def _check(client, admin):
    r = client.post("/api/update/check?force=1", headers=admin)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True, body
    return body


# ================= M6: update checksum required =================

def test_prepare_fails_when_manifest_has_no_sha256(clean_env, tmp_path, monkeypatch):
    env = _setup_updater(tmp_path, monkeypatch,
                         manifest={"version": "56.0.0", "tag": "v56.0.0",
                                   "asset": "inventory-v56.zip",
                                   "notes": "no checksum published"})
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        _configure_repo(client, admin)
        body = _check(client, admin)
        assert body.get("checksumVerified") is False, body
        r = client.post("/api/update/prepare", headers=admin)
        assert r.status_code == 400, r.text
        assert list(env["update_dir"].iterdir()) == []


def test_prepare_fails_when_manifest_sha256_is_invalid(clean_env, tmp_path, monkeypatch):
    env = _setup_updater(tmp_path, monkeypatch,
                         manifest={"version": "56.0.0", "tag": "v56.0.0",
                                   "asset": "inventory-v56.zip",
                                   "sha256": "deadbeef",
                                   "notes": "bad checksum"})
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        _configure_repo(client, admin)
        body = _check(client, admin)
        assert body.get("checksumVerified") is False, body
        r = client.post("/api/update/prepare", headers=admin)
        assert r.status_code == 400, r.text
        assert list(env["update_dir"].iterdir()) == []


def test_prepare_succeeds_with_valid_manifest_sha256(clean_env, tmp_path, monkeypatch):
    env = _setup_updater(tmp_path, monkeypatch)
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        _configure_repo(client, admin)
        body = _check(client, admin)
        assert body.get("checksumVerified") is True, body
        r = client.post("/api/update/prepare", headers=admin)
        assert r.status_code == 200, r.text
        assert r.json()["checksumVerified"] is True
        assert r.json()["script"].endswith(".bat")
        assert (env["update_dir"] / r.json()["script"]).is_file()


# ================= M7: redirect rejection =================

def test_update_asset_redirect_to_untrusted_host_is_rejected(clean_env, tmp_path, monkeypatch):
    env = _setup_updater(tmp_path, monkeypatch,
                         redirect_target="https://evil.example/inventory-v56.zip")
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        _configure_repo(client, admin)
        # The release + manifest came from the mocked opener: if this is not
        # available, the mock was bypassed and the test would prove nothing.
        _check(client, admin)
        r = client.post("/api/update/prepare", headers=admin)
        assert r.status_code >= 400, r.text
        assert list(env["update_dir"].iterdir()) == []
        assert not any("evil.example" in c["url"] for c in env["open_calls"])


def test_update_asset_redirect_to_github_host_is_allowed(clean_env, tmp_path, monkeypatch):
    # Positive control: github.com -> objects.githubusercontent.com is the
    # legitimate redirect GitHub serves, and prepare must still succeed.
    env = _setup_updater(tmp_path, monkeypatch,
                         redirect_target="https://objects.githubusercontent.com/amir/inventory-v56.zip")
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        _configure_repo(client, admin)
        _check(client, admin)
        r = client.post("/api/update/prepare", headers=admin)
        assert r.status_code == 200, r.text
        assert r.json()["checksumVerified"] is True
        assert (env["update_dir"] / r.json()["script"]).is_file()


# ================= M8: filename sanitization =================

@pytest.mark.parametrize("hostile", ["../../evil.zip", "..\\..\\evil.zip", 'a"b.zip'])
def test_prepare_sanitizes_hostile_asset_filename(clean_env, tmp_path, monkeypatch, hostile):
    env = _setup_updater(tmp_path, monkeypatch, asset_name=hostile)
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        _configure_repo(client, admin)
        _check(client, admin)
        r = client.post("/api/update/prepare", headers=admin)
        assert r.status_code == 200, r.text
        body = r.json()
        asset = body["asset"]
        # The name must be a single safe path component: no separators, no
        # quote that could break out of the .bat quoting. (".." alone is
        # fine once it is inside one component, e.g. ".._.._evil.zip".)
        assert "/" not in asset and "\\" not in asset and '"' not in asset, asset
        assert asset == os.path.basename(asset), asset
        # Nothing escaped the _updates dir (version.json is the only file
        # allowed outside it).
        outside = [p for p in tmp_path.rglob("*") if p.is_file()
                   and p.name != "version.json" and "_updates" not in p.parts]
        assert outside == [], outside
        # The downloaded file lives inside _updates under the sanitized name.
        assert (env["update_dir"] / ("v56.0.0-" + asset)).is_file()
        # The generated installer is safe: no traversal segment, no injected
        # quote, and it invokes the installer on the sanitized file.
        bat = (env["update_dir"] / body["script"]).read_text(encoding="utf-8")
        assert hostile not in bat
        assert "../" not in bat and "..\\" not in bat
        assert asset in bat


# ================= v62: 8-char minimum removed =================

def _delete_user(username):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=username).delete()
        db.query(main.User).filter_by(username=username).delete()
        db.commit()


def test_v62_short_password_user_can_be_created_and_logs_in(clean_env):
    # (a) A 4-char password -- and even a 3-char one -- must work end to end.
    try:
        with TestClient(main.app) as client:
            admin = _admin_headers(client)
            r = client.post("/api/users",
                            json={"username": "v62-short4", "password": "ab12"},
                            headers=admin)
            assert r.status_code == 200, r.text
            r = client.post("/api/users",
                            json={"username": "v62-short3", "password": "xyz"},
                            headers=admin)
            assert r.status_code == 200, r.text
            assert client.post("/api/login",
                               headers=auth("v62-short4", "ab12")).status_code == 200
            assert client.post("/api/login",
                               headers=auth("v62-short3", "xyz")).status_code == 200
    finally:
        _delete_user("v62-short4")
        _delete_user("v62-short3")


def test_v62_wrong_short_password_login_is_401_not_400(clean_env):
    # (b) Any wrong password is a 401, whatever its length.
    with TestClient(main.app) as client:
        for wrong in ("x", "ab", "nope", "wrong1"):
            r = client.post("/api/login", headers=auth(password=wrong))
            assert r.status_code == 401, (wrong, r.status_code, r.text)


def test_v62_admin123_still_logs_in_on_fresh_seed(clean_env):
    # (c) The seeded admin account (admin/admin123) still works.
    with TestClient(main.app) as client:
        r = client.post("/api/login", headers=auth())
        assert r.status_code == 200, r.text
        assert r.json()["username"] == "admin"


def test_v62_overlong_password_is_rejected_gracefully_everywhere(clean_env):
    # (d) >72 bytes is still a 400 on every path -- never a 500.
    overlong = "a" * 73
    overlong_fa = "ا" * 37  # 74 bytes in UTF-8
    try:
        with TestClient(main.app) as client:
            admin = _admin_headers(client)
            r = client.post("/api/users",
                            json={"username": "v62-long", "password": overlong},
                            headers=admin)
            assert r.status_code == 400, r.text
            r = client.post("/api/login", headers=auth(password=overlong))
            assert r.status_code == 400, r.text
            r = client.post("/api/login", headers=auth(password=overlong_fa))
            assert r.status_code == 400, r.text
            # ... and on password change, too.
            r = client.post("/api/users",
                            json={"username": "v62-longuser", "password": "ok123"},
                            headers=admin)
            assert r.status_code == 200, r.text
            with main.SessionLocal() as db:
                db.query(main.UserSession).filter_by(username="v62-longuser").delete()
                db.commit()
            r = client.post("/api/login", headers=auth("v62-longuser", "ok123"))
            assert r.status_code == 200, r.text
            user_headers = {**auth("v62-longuser", "ok123"),
                            "X-Session-Id": r.json()["session_id"]}
            r = client.put("/api/password",
                           json={"old_password": "ok123", "new_password": overlong},
                           headers=user_headers)
            assert r.status_code == 400, r.text
    finally:
        _delete_user("v62-long")
        _delete_user("v62-longuser")


def test_v62_empty_password_still_rejected(clean_env):
    # The non-empty check was not touched by removing the minimum.
    with TestClient(main.app) as client:
        admin = _admin_headers(client)
        r = client.post("/api/users",
                        json={"username": "v62-empty", "password": ""},
                        headers=admin)
        assert r.status_code == 400, r.text
        # Empty password at login is a 401 (wrong credentials), never a 500.
        r = client.post("/api/login", headers=auth(password=""))
        assert r.status_code == 401, (r.status_code, r.text)
