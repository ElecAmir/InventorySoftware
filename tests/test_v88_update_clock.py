"""v88 backend fixes: update / clock / session / licence-main (worker C).

Regression tests for D-M1, D-M5, A17-A23, A30, A32, A33, A35. Every test
runs against the real app (TestClient + real licensing path with the
throwaway test keypair from conftest.py); no network is touched — the
GitHub updater is monkeypatched at _http_open like test_github_update.py.
"""
import asyncio
import hashlib
import inspect
import json
import os
import pathlib
import time
import urllib.error
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect as _sa_inspect
from sqlalchemy.exc import OperationalError
from starlette.requests import Request

import licensing
import main
from conftest import _TEST_FP, _TEST_PRIVATE_SEED

ADMIN = ("admin", "admin123")
REPO = "https://github.com/amir/inventory-releases"


# =====================================================================
# Isolation fixtures (same shapes as test_license.py / test_server_time.py)
# =====================================================================
def _clear_license():
    try:
        with main.SessionLocal() as db:
            row = db.query(main.LicenseState).filter_by(id=1).first()
            if row is not None:
                row.license_code = ""
                row.payload_json = ""
                row.activated_at = None
                row.activated_by = ""
                row.hwid_hash = ""
                row.stacked_expires_at = None
                db.commit()
    except Exception:
        pass
    for path in main._license_file_paths():
        try:
            os.remove(path)
        except OSError:
            pass
    main._license_reset_caches()


@pytest.fixture(autouse=True)
def _v88_test_isolation():
    _clear_license()
    main._LICENSE_STATUS_CALLS.clear()
    main._LICENSE_ACTIVATE_CALLS.clear()
    main._LICENSE_REVOKE_CALLS.clear()
    main._license_reset_caches()
    main._LICENSE_LAST_SEEN_MONO = time.monotonic()
    yield
    _clear_license()
    main._LICENSE_STATUS_CALLS.clear()
    main._LICENSE_ACTIVATE_CALLS.clear()
    main._LICENSE_REVOKE_CALLS.clear()
    main._license_reset_caches()
    main._LICENSE_LAST_SEEN_MONO = time.monotonic()


def _reset_server_time_row():
    if not _sa_inspect(main.engine).has_table("server_time"):
        return
    with main.SessionLocal() as db:
        main._save_time_state(db, 0.0, "system")
        main._save_provider(db, "ntp.time.ir")
        main._save_clock_source(db, "internet")
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.commit()
    with main.SessionLocal() as db:
        row = db.query(main.ServerTime).filter_by(id=1).first()
        assert row is not None
        assert row.offset_seconds == 0.0
        assert row.source == "system"
        assert row.clock_ok is True
        assert row.provider == "ntp.time.ir"
        assert row.clock_source == "internet"


@pytest.fixture(autouse=True)
def _reset_clock():
    _reset_server_time_row()
    yield
    _reset_server_time_row()


@pytest.fixture()
def client(_v88_test_isolation):
    with TestClient(main.app) as c:
        yield c


def _login(c, auth=ADMIN):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == auth[0]).delete(synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=auth)
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _clear_db_license_only():
    """Simulate a DB restore to a pre-licence backup: the row loses the
    code, the license.dat file copies stay exactly as they were."""
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        if row is not None:
            row.license_code = ""
            row.payload_json = ""
            row.activated_at = None
            row.activated_by = ""
            row.hwid_hash = ""
            row.stacked_expires_at = None
            db.commit()


def _build_code_seconds(exp_seconds, iat=None, name="V88 Test"):
    """Sign a REAL code with second-precision iat/exp (the throwaway
    test key). Returns (code, payload)."""
    now = iat or datetime.utcnow()
    payload = {
        "v": 1,
        "kid": "inv-2026-12-a",
        "type": "annual",
        "name": name,
        "feat": ["core"],
        "hwid": dict(_TEST_FP),
        "iat": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "exp": (now + timedelta(seconds=exp_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return licensing.build_license_code(payload, _TEST_PRIVATE_SEED), payload


def _build_code_future_iat(now):
    """A code issued 2h in the future (past the 1h issued-at grace)."""
    payload = {
        "v": 1,
        "kid": "inv-2026-12-a",
        "type": "annual",
        "name": "V88 Future",
        "feat": ["core"],
        "hwid": dict(_TEST_FP),
        "iat": (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "exp": (now + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return licensing.build_license_code(payload, _TEST_PRIVATE_SEED), payload


# =====================================================================
# D-M1: cached licence verdict ignores time
# =====================================================================
def test_v88_cached_verdict_rechecks_expiry_fresh():
    """A 60s code verified ok must read expired 120s later in the same
    process with the cache untouched (the old cache returned the stale
    'ok' until restart)."""
    main._license_reset_caches()
    now = datetime.utcnow().replace(microsecond=0)
    code, _payload = _build_code_seconds(60, iat=now)
    ok, _pl, reason = main._license_verify_cached(code, _TEST_FP, now)
    assert ok is True and reason == "ok"
    ok, _pl, reason = main._license_verify_cached(
        code, _TEST_FP, now + timedelta(seconds=120))
    assert ok is False and reason == "expired"


def test_v88_cached_verdict_rechecks_issued_at_fresh():
    """A future-issued code rejected now must verify once its time
    arrives, with the cache untouched (the old cache pinned the
    'issued_in_future' rejection)."""
    main._license_reset_caches()
    now = datetime.utcnow().replace(microsecond=0)
    code, _payload = _build_code_future_iat(now)
    ok, _pl, reason = main._license_verify_cached(code, _TEST_FP, now)
    assert ok is False and reason == "issued_in_future"
    ok, _pl, reason = main._license_verify_cached(
        code, _TEST_FP, now + timedelta(hours=3))
    assert ok is True and reason == "ok"


def test_v88_file_only_license_expires_without_restart(client, monkeypatch):
    """Live D-M1 proof, end to end: a short-lived code is activated, the
    DB row is then cleared (restore to a pre-licence backup) so only the
    license.dat file fallback runs, and the status must flip to
    unlicensed once the code's expiry passes — same process, no restart,
    cache deliberately left populated."""
    headers = _login(client)
    now = datetime.utcnow().replace(microsecond=0)
    code, _payload = _build_code_seconds(60, iat=now)
    r = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                    json={"code": code})
    assert r.status_code == 200, r.text
    assert r.json()["licensed"] is True
    _clear_db_license_only()
    body = client.get("/api/license/status").json()
    assert body["licensed"] is True  # file fallback, still in date
    later = now + timedelta(seconds=120)
    monkeypatch.setattr(main, "_license_effective_now",
                        lambda db=None: later)
    # No _license_reset_caches() here on purpose: the stale-cache bug
    # only shows when the verdict survives the time jump.
    main._LICENSE_LAST_SEEN_MONO = time.monotonic()
    body = client.get("/api/license/status").json()
    assert body["licensed"] is False
    assert body["trial_active"] is True


# =====================================================================
# D-M5: revoke must reach the SYSTEM-profile license.dat copy
# =====================================================================
def test_v88_system_profile_paths_empty_off_windows():
    if os.name == "nt":
        pytest.skip("Windows-only path")
    assert main._license_system_profile_paths() == []


def test_v88_revoke_deletes_system_profile_copy(client, tmp_path, monkeypatch):
    """A license.dat planted at the SYSTEM-profile location (the copy a
    user-context revoke could never see via %APPDATA%) must be deleted
    by POST /api/license/revoke."""
    headers = _login(client)
    system_copy = tmp_path / "license.dat"
    system_copy.write_text("fake-blob", encoding="utf-8")
    monkeypatch.setattr(main, "_license_file_paths", lambda: [])
    monkeypatch.setattr(main, "_license_system_profile_paths",
                        lambda: [str(system_copy)])
    r = client.post("/api/license/revoke", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    assert not system_copy.exists()
    assert r.json()["files_deleted"] == 1


# =====================================================================
# Updater harness (mirrors test_github_update.py, with a switchable release)
# =====================================================================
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
def _session(client):
    return _login(client)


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


# =====================================================================
# A17: _perform_update_check "never raises" was false (413 re-raised)
# =====================================================================
def test_v88_update_check_oversized_release_is_stored_not_413(
        client, _session, updater_env, monkeypatch):
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})

    def _oversized(url, timeout=12, headers=None, meta=None):
        raise HTTPException(
            status_code=413,
            detail="پاسخ دریافتی بیش از حد مجاز است (حداکثر 10 مگابایت)")

    monkeypatch.setattr(main, "_http_get", _oversized)
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "offline"
    assert body["lastError"] != ""


# =====================================================================
# A18: unreadable manifest must surface instead of failing silently
# =====================================================================
def test_v88_unreadable_manifest_surfaces_in_last_error(
        client, _session, updater_env):
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    updater_env["state"]["manifest_ok"] = False
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True
    assert body["checksumVerified"] is False
    assert "manifest" in body["lastError"]
    r = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert r.status_code == 400, r.text
    assert "manifest" in r.json()["detail"]


# =====================================================================
# A19: a stale prepared installer must not survive "current"
# =====================================================================
def test_v88_prepared_installer_cleared_when_release_is_current(
        client, _session, updater_env):
    updater_env["set_local_version"]("56.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    _set_prepared("v58.0.0", "install-v58.0.0.bat")
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "current"
    assert body["preparedTag"] == "" and body["preparedFile"] == ""


def test_v88_prepared_installer_cleared_on_unchanged_check(
        client, _session, updater_env):
    updater_env["set_local_version"]("56.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    assert r.json()["lastStatus"] == "current"
    _set_prepared("v58.0.0", "install-v58.0.0.bat")
    # Unchanged release: the conditional request answers 304, and the
    # "current" verdict must still clear the stale prepared installer.
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lastStatus"] == "current"
    assert body["preparedTag"] == "" and body["preparedFile"] == ""


# =====================================================================
# A35: prepare must use a fresh check, not the 10-minute cache
# =====================================================================
def test_v88_prepare_uses_fresh_check_not_cache(client, _session, updater_env):
    updater_env["set_local_version"]("56.0.0")
    client.put("/api/update/config", auth=ADMIN, headers=_session,
               json={"repoUrl": REPO})
    r = client.post("/api/update/check?force=1", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    assert r.json()["lastStatus"] == "current"
    # A new release appears inside the cache window; the cached "current"
    # verdict used to make prepare answer 409 "no new version".
    updater_env["state"]["release_tag"] = "v57.0.0"
    updater_env["state"]["version"] = "57.0.0"
    r = client.post("/api/update/prepare", auth=ADMIN, headers=_session)
    assert r.status_code == 200, r.text
    assert r.json()["tag"] == "v57.0.0"
    assert os.path.isfile(os.path.join(
        str(updater_env["update_dir"]), "install-v57.0.0.bat"))


# =====================================================================
# A20: clock sync must not accept absurd offsets
# =====================================================================
def _time_row_offset():
    with main.SessionLocal() as db:
        row = db.query(main.ServerTime).filter_by(id=1).first()
        return float(row.offset_seconds or 0.0) if row else 0.0


def test_v88_internet_sync_rejects_absurd_offset(monkeypatch):
    monkeypatch.setattr(
        main, "fetch_internet_utc",
        lambda timeout=5, prefer=None: (
            datetime.utcnow() + timedelta(days=60), "ntp.time.ir"))
    with main.SessionLocal() as db:
        ok, msg = main.sync_time_from_internet(db)
    assert ok is False
    assert "نامعتبر" in msg
    assert _time_row_offset() == 0.0


def test_v88_internet_sync_accepts_broken_rtc_hours_offset(monkeypatch):
    """The legitimate case: a broken RTC hours off must still sync."""
    monkeypatch.setattr(
        main, "fetch_internet_utc",
        lambda timeout=5, prefer=None: (
            datetime.utcnow() + timedelta(hours=12), "ntp.time.ir"))
    with main.SessionLocal() as db:
        ok, _msg = main.sync_time_from_internet(db)
    assert ok is True
    assert abs(_time_row_offset() - 12 * 3600) < 5


def test_v88_internet_sync_warns_for_large_accepted_offset(monkeypatch, capsys):
    monkeypatch.setattr(
        main, "fetch_internet_utc",
        lambda timeout=5, prefer=None: (
            datetime.utcnow() + timedelta(days=2), "ntp.time.ir"))
    with main.SessionLocal() as db:
        ok, _msg = main.sync_time_from_internet(db)
    assert ok is True
    assert abs(_time_row_offset() - 2 * 86400) < 5
    assert "warning" in capsys.readouterr().out


def test_v88_admin_pc_time_rejects_absurd_offset():
    with main.SessionLocal() as db:
        far = (datetime.utcnow() + timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with pytest.raises(HTTPException) as excinfo:
            main.set_admin_pc_time(db, far)
        assert excinfo.value.status_code == 400
        assert _time_row_offset() == 0.0


def test_v88_admin_pc_time_warns_for_large_accepted_offset(capsys):
    with main.SessionLocal() as db:
        two_days = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ok, _msg = main.set_admin_pc_time(db, two_days)
    assert ok is True
    assert abs(_time_row_offset() - 2 * 86400) < 5
    assert "warning" in capsys.readouterr().out


# =====================================================================
# A21: manual sync must not silently fight admin-pc mode
# =====================================================================
def test_v88_manual_sync_blocked_in_admin_pc_mode(client, monkeypatch):
    headers = _login(client)
    now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    r = client.post("/api/time", auth=ADMIN, headers=headers,
                    json={"action": "admin-pc", "utc": now})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert r.json()["clock_source"] == "admin-pc"
    before = client.get("/api/time", auth=ADMIN, headers=headers).json()
    r = client.post("/api/time", auth=ADMIN, headers=headers,
                    json={"action": "sync"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "ادمین" in body["message"] and "اینترنت" in body["message"]
    after = client.get("/api/time", auth=ADMIN, headers=headers).json()
    assert after["offset_seconds"] == before["offset_seconds"]
    assert after["clock_source"] == "admin-pc"
    # The way back still works: action=internet switches the mode
    # explicitly instead of fighting it.
    monkeypatch.setattr(
        main, "fetch_internet_utc",
        lambda timeout=5, prefer=None: (datetime.utcnow(), "ntp.time.ir"))
    r = client.post("/api/time", auth=ADMIN, headers=headers,
                    json={"action": "internet"})
    assert r.status_code == 200, r.text
    assert r.json()["clock_source"] == "internet"


# =====================================================================
# A22: INVENTORY_NO_TIMESYNC=1 is a documented, deliberate test seam
# =====================================================================
def test_v88_no_timesync_seam_is_documented():
    src = pathlib.Path(main.__file__).read_text(encoding="utf-8")
    assert "INVENTORY_NO_TIMESYNC=1 is a DELIBERATE test seam" in src
    assert "INVENTORY_NO_TIMESYNC=1 disables the auto-sync" in src


# =====================================================================
# A23: GET /api/logs must not dump 50k rows without an export flag
# =====================================================================
@pytest.fixture()
def clean_state():
    """Snapshot/restore the shared database around a logs test (same
    shape as test_logs_api.py)."""
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        db.commit()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        saved = (row.data, row.version)
    yield
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        row.data, row.version = saved
        db.commit()


def _put_logs(client, headers, rows):
    state = client.get("/api/state", auth=ADMIN, headers=headers)
    lock = client.post("/api/lock/edit", auth=ADMIN, headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    payload = client.get("/api/state", auth=ADMIN, headers=headers).json()
    payload["logsReplace"] = rows
    response = client.put("/api/state", auth=ADMIN, json=payload, headers=edit)
    assert response.status_code == 200, response.text


def _many_rows(n):
    return [{"id": "l%d" % i, "ts": "2026-01-01T00:00:00", "user": "admin",
             "action": "in", "partName": "p", "qty": 1} for i in range(n)]


def test_v88_logs_per_page_zero_is_capped(client, clean_state):
    headers = _login(client)
    _put_logs(client, headers, _many_rows(1500))
    body = client.get("/api/logs?per_page=0", auth=ADMIN, headers=headers).json()
    assert body["total"] == 1500
    assert body["per_page"] == main.LOGS_PAGE_MAX
    assert len(body["rows"]) == main.LOGS_PAGE_MAX
    assert body["all"] is False


def test_v88_logs_export_flag_returns_all(client, clean_state):
    headers = _login(client)
    _put_logs(client, headers, _many_rows(1500))
    body = client.get("/api/logs?per_page=0&export=1",
                      auth=ADMIN, headers=headers).json()
    assert body["total"] == 1500
    assert body["per_page"] == 0
    assert len(body["rows"]) == 1500
    assert body["all"] is True


def test_v88_logs_large_per_page_is_capped(client, clean_state):
    headers = _login(client)
    _put_logs(client, headers, _many_rows(1500))
    body = client.get("/api/logs?per_page=5000",
                      auth=ADMIN, headers=headers).json()
    assert body["per_page"] == main.LOGS_PAGE_MAX
    assert len(body["rows"]) == main.LOGS_PAGE_MAX


def test_v88_logs_small_total_still_reports_all(client, clean_state):
    """'all' means the response holds every row: a 3-row log asked with
    per_page=0 still comes back whole (capped page, everything fits)."""
    headers = _login(client)
    _put_logs(client, headers, _many_rows(3))
    body = client.get("/api/logs?per_page=0", auth=ADMIN, headers=headers).json()
    assert body["total"] == 3
    assert len(body["rows"]) == 3
    assert body["all"] is True


# =====================================================================
# A30: chunked bodies must hit the 64 MB middleware cap too
# =====================================================================
def _chunked_request(chunks):
    messages = [{"type": "http.request", "body": c, "more_body": True}
                for c in chunks]
    messages.append({"type": "http.request", "body": b"", "more_body": False})
    it = iter(messages)

    async def receive():
        try:
            return next(it)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

    scope = {"type": "http", "method": "POST", "path": "/api/state",
             "headers": [], "query_string": b"", "server": ("testserver", 80),
             "scheme": "http", "client": ("testclient", 50000)}
    return Request(scope, receive)


def test_v88_chunked_body_over_cap_refused_by_middleware(monkeypatch):
    monkeypatch.setattr(main, "MAX_STATE_BYTES", 10)
    seen = {}

    async def call_next(req):
        seen["body"] = await req.body()
        return JSONResponse({"ok": True})

    resp = asyncio.run(main.limit_request_body(
        _chunked_request([b"0123456789", b"X"]), call_next))
    assert resp.status_code == 413
    assert "body" not in seen  # the handler never ran


def test_v88_chunked_body_under_cap_reaches_handler_intact(monkeypatch):
    monkeypatch.setattr(main, "MAX_STATE_BYTES", 10)
    seen = {}

    async def call_next(req):
        seen["body"] = await req.body()
        return JSONResponse({"ok": True})

    resp = asyncio.run(main.limit_request_body(
        _chunked_request([b"01234"]), call_next))
    assert resp.status_code == 200
    assert seen["body"] == b"01234"


def test_v88_chunked_empty_body_reaches_handler(monkeypatch):
    monkeypatch.setattr(main, "MAX_STATE_BYTES", 10)
    seen = {}

    async def call_next(req):
        seen["body"] = await req.body()
        return JSONResponse({"ok": True})

    resp = asyncio.run(main.limit_request_body(_chunked_request([]), call_next))
    assert resp.status_code == 200
    assert seen["body"] == b""


def test_v88_chunked_oversized_body_refused_end_to_end(client, monkeypatch):
    """The same cap through a real chunked request (generator content,
    no Content-Length)."""
    headers = _login(client)
    monkeypatch.setattr(main, "MAX_STATE_BYTES", 100)

    def _gen():
        for _ in range(4):
            yield b"x" * 64

    r = client.put("/api/update/config", auth=ADMIN, headers=headers,
                   content=_gen())
    assert r.status_code == 413, r.text


def test_v88_small_chunked_body_reaches_handler_end_to_end(client):
    """A small chunked body must still arrive intact (the middleware
    replays what it buffered)."""
    headers = _login(client)
    headers["Content-Type"] = "application/json"

    def _gen():
        yield b'{"repoUrl": "https://github.com/o/r"}'

    r = client.put("/api/update/config", auth=ADMIN, headers=headers,
                   content=_gen())
    assert r.status_code == 200, r.text
    assert r.json()["repoUrl"] == "https://github.com/o/r"
    client.put("/api/update/config", auth=ADMIN, headers=headers,
               json={"repoUrl": ""})


# =====================================================================
# A32: lock resource is whitelisted to "edit"
# =====================================================================
def test_v88_lock_unknown_resource_is_404(client):
    headers = _login(client)
    for method, url in (("POST", "/api/lock/anything"),
                        ("POST", "/api/lock/anything/renew"),
                        ("DELETE", "/api/lock/anything")):
        r = client.request(method, url, auth=ADMIN, headers=headers)
        assert r.status_code == 404, (method, url, r.text)
    with main.SessionLocal() as db:
        assert db.query(main.Lock).filter_by(resource="anything").first() is None


def test_v88_lock_edit_still_works(client):
    headers = _login(client)
    r = client.post("/api/lock/edit", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    headers_with_token = dict(headers)
    headers_with_token["X-Edit-Token"] = token
    r = client.post("/api/lock/edit/renew", auth=ADMIN,
                    headers=headers_with_token)
    assert r.status_code == 200, r.text
    r = client.delete("/api/lock/edit", auth=ADMIN,
                      headers=headers_with_token)
    assert r.status_code == 200, r.text


# =====================================================================
# A33: licence middleware must not mask DB errors as 402
# =====================================================================
def test_v88_license_middleware_db_error_is_500_not_402(client, monkeypatch):
    def _broken_session():
        raise OperationalError("select 1", None,
                               Exception("database is locked"))

    monkeypatch.setattr(main, "SessionLocal", _broken_session)
    r = client.get("/api/state", auth=ADMIN)
    assert r.status_code == 500, r.text
    assert r.json()["detail"] == "license_check_unavailable"
    # The open licence endpoint is affected the same way: a DB failure
    # is a 500 there too, not a "license_required" 402.
    r = client.get("/api/license/status")
    assert r.status_code == 500, r.text
    assert r.json()["detail"] == "license_check_unavailable"


def test_v88_license_middleware_non_db_error_stays_402(client, monkeypatch):
    def _boom(db):
        raise RuntimeError("boom")

    monkeypatch.setattr(main, "_license_status_payload", _boom)
    r = client.get("/api/state", auth=ADMIN)
    assert r.status_code == 402, r.text
    assert r.json()["detail"] == "license_required"
