"""Offline licensing (v75): middleware enforcement, activation, trial.

Runs the REAL licensing path with the throwaway test keypair from
conftest.py (no bypass of any kind). The trial markers and license files
live under the temp marker root, and the fingerprint is the fixed fake
5-component fingerprint conftest installs.
"""
import os
import py_compile
import re
import sqlite3
import subprocess
import sys
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import licensing
import main
from conftest import _TEST_FP, _TEST_PRIVATE_SEED, issue_test_license

ADMIN = ("admin", "admin123")


@pytest.fixture(autouse=True)
def _license_test_isolation():
    # Every test starts unlicensed with deterministic licensing state:
    # clear the per-IP rate limits (all TestClient requests share one
    # IP), drop the cached verdict, remove any license left by a previous
    # test, and suppress the throttled last_seen touch so crafted trial
    # markers are never rewritten mid-test.
    _clear_license()
    main._LICENSE_STATUS_CALLS.clear()
    main._LICENSE_ACTIVATE_CALLS.clear()
    main._license_reset_caches()
    main._LICENSE_LAST_SEEN_MONO = time.monotonic()
    yield
    _clear_license()
    main._LICENSE_STATUS_CALLS.clear()
    main._LICENSE_ACTIVATE_CALLS.clear()
    main._license_reset_caches()


@pytest.fixture()
def client(_license_test_isolation):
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


def _clear_license():
    # Runs before the first lifespan too, when the test DB has no
    # license_state table yet: a missing table is simply nothing to clear.
    try:
        with main.SessionLocal() as db:
            row = db.query(main.LicenseState).filter_by(id=1).first()
            if row is not None:
                row.license_code = ""
                row.payload_json = ""
                row.activated_at = None
                row.activated_by = ""
                row.hwid_hash = ""
                db.commit()
    except Exception:
        pass
    for path in main._license_file_paths():
        try:
            os.remove(path)
        except OSError:
            pass
    main._license_reset_caches()


def _trial_snapshot():
    markers = licensing.read_trial_markers()
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        db_state = None
        if row is not None:
            db_state = (row.trial_started_at, row.trial_last_seen)
    return markers, db_state


def _trial_restore(snapshot):
    markers, db_state = snapshot
    if markers:
        start = min(m["started_at"] for m in markers)
        last = max(m["last_seen"] for m in markers)
        licensing.write_trial_marker(start, last)
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        if row is not None and db_state is not None:
            row.trial_started_at, row.trial_last_seen = db_state
            db.commit()
    main._license_reset_caches()


def _set_trial(start, last_seen):
    licensing.write_trial_marker(start, last_seen)
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        if row is not None:
            row.trial_started_at = start
            row.trial_last_seen = last_seen
            db.commit()
    main._license_reset_caches()


@contextmanager
def _expired_trial():
    snap = _trial_snapshot()
    now = datetime.utcnow()
    start = now - timedelta(hours=25)
    try:
        _set_trial(start, start)
        yield
    finally:
        _trial_restore(snap)


@contextmanager
def _rolled_back_trial():
    """Trial started 23 h ago, but a marker claims last_seen 2 h in the
    future (the clock was set forward, then back). The rollback floor
    must keep the trial expired instead of handing back 3 h."""
    snap = _trial_snapshot()
    now = datetime.utcnow()
    start = now - timedelta(hours=23)
    last = now + timedelta(hours=2)
    try:
        _set_trial(start, last)
        yield start, last
    finally:
        _trial_restore(snap)


def _write_marker_at(monkeypatch, path, start, last_seen):
    """Write a trial marker to exactly one location (the public write
    path, with marker_locations narrowed to that file for the call)."""
    monkeypatch.setattr(licensing, "marker_locations",
                        lambda: [("test", str(path))])
    try:
        licensing.write_trial_marker(start, last_seen)
    finally:
        monkeypatch.undo()


# =====================================================================
# Status + trial
# =====================================================================
def test_status_is_public_and_reports_trial(client):
    r = client.get("/api/license/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["licensed"] is False
    assert body["trial_active"] is True
    assert 0 < body["trial_remaining_seconds"] <= 24 * 3600
    assert body["trial_started_at"] and body["trial_ends_at"]
    assert body["hwid"] == licensing.collect_fingerprint()
    assert body["hwid"] == _TEST_FP
    assert body["hwid_short"] == licensing.hwid_short(_TEST_FP)
    assert body["license"] is None
    assert body["clock_ok"] is True  # INVENTORY_NO_TIMESYNC=1 in tests
    assert body["server_time_iso"]
    assert body["app_version"] == main._local_version_info()["version"]


def test_state_allowed_during_trial(client):
    headers = _login(client)
    r = client.get("/api/state", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text


def test_trial_start_is_logged(client):
    with main.SessionLocal() as db:
        rows = db.query(main.Log).filter(
            main.Log.action_type == "license_trial_start").all()
    assert rows, "lifespan should have logged the trial start"


def test_rfc8032_vectors_through_shipped_ed25519():
    passed, failed, messages = licensing.run_selftest()
    assert failed == 0, messages
    assert passed > 0


def test_fingerprint_match_rule():
    stored = {"machineguid": "a", "sysuuid": "b", "board": "c",
              "disk": "d", "cpu": "e"}
    disk_changed = dict(stored, disk="D2")
    assert licensing.fingerprint_matches(stored, disk_changed) is True
    board_disk_changed = dict(stored, board="C2", sysuuid="B2", disk="D2")
    assert licensing.fingerprint_matches(stored, board_disk_changed) is False
    other_machine = {k: k.upper() + "x" for k in stored}
    assert licensing.fingerprint_matches(stored, other_machine) is False
    two = {"machineguid": "a", "sysuuid": "b"}
    assert licensing.fingerprint_matches(two, dict(two)) is True
    assert licensing.fingerprint_matches(two, {"machineguid": "a",
                                               "sysuuid": "B2"}) is False
    assert licensing.fingerprint_matches({"machineguid": "a"}, dict(two)) is False


# =====================================================================
# Locked behaviour (trial expired, no license)
# =====================================================================
def test_middleware_refuses_state_when_locked(client):
    with _expired_trial():
        headers = _login(client)
        r = client.get("/api/state", auth=ADMIN, headers=headers)
        assert r.status_code == 402, r.text
        body = r.json()
        assert body["detail"] == "license_required"
        status = body["license_status"]
        assert status["licensed"] is False
        assert status["trial_active"] is False
        assert status["trial_remaining_seconds"] == 0
        # Static files are never gated: the lock screen still loads.
        assert client.get("/").status_code == 200
        # The status endpoint stays public while locked.
        assert client.get("/api/license/status").status_code == 200


def test_login_and_open_endpoints_work_when_locked(client):
    with _expired_trial():
        # Login is how a locked user reaches activation (the helper
        # asserts the 200 itself; it first drops any stale session).
        headers = _login(client)
        # GET /api/time stays open (read-only clock state).
        assert client.get("/api/time", auth=ADMIN, headers=headers).status_code == 200
        # Session lifecycle stays open.
        assert client.post("/api/session/heartbeat", auth=ADMIN,
                           headers=headers).status_code == 200
        # Update endpoints are admin-gated and NOT license-gated.
        assert client.get("/api/update/config", auth=ADMIN,
                          headers=headers).status_code == 200
        assert client.get("/api/update/status", auth=ADMIN,
                          headers=headers).status_code == 200
        # /api/version is NOT in the open list: it stays gated.
        assert client.get("/api/version", auth=ADMIN,
                          headers=headers).status_code == 402


def test_update_check_and_prepare_reachable_when_locked(client, monkeypatch):
    """The lock screen's update button (v78) calls these while locked:
    the check must run (never 402) and prepare must reach its business
    rule (409, no newer version -- never 402). The network is stubbed
    to raise so the outcome does not depend on the live repo: the real
    latest release (v58) is older than the local version, so a live
    check would report "current" instead of "offline"."""
    def _boom(*args, **kwargs):
        raise Exception("offline in tests")
    monkeypatch.setattr(main, "_http_get", _boom)
    with _expired_trial():
        headers = _login(client)
        cfg = client.put("/api/update/config", auth=ADMIN, headers=headers,
                         json={"repoUrl": "https://github.com/ElecAmir/InventorySoftware",
                               "enabled": True, "intervalMinutes": 60})
        assert cfg.status_code == 200, cfg.text
        r = client.post("/api/update/check?force=1", auth=ADMIN, headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["lastStatus"] == "offline"
        r = client.post("/api/update/prepare", auth=ADMIN, headers=headers)
        assert r.status_code == 409, r.text
        r = client.get("/api/update/script/v99.0.0", auth=ADMIN, headers=headers)
        assert r.status_code == 404, r.text


# =====================================================================
# Activation
# =====================================================================
def test_activation_happy_path(client):
    headers = _login(client)
    try:
        resp, _h, code = issue_test_license(client, headers=headers,
                                            name="Test Customer")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["licensed"] is True
        assert body["trial_active"] is False
        assert body["license"]["type"] == "perpetual"
        assert body["license"]["licensee"] == "Test Customer"
        assert body["license"]["key_id"] == "inv-2026-12-a"
        assert body["license"]["expires_at"] is None
        # The app works immediately (cache invalidated on activation).
        assert client.get("/api/state", auth=ADMIN, headers=headers).status_code == 200
        # Stored in the DB with the activating user.
        with main.SessionLocal() as db:
            row = db.query(main.LicenseState).filter_by(id=1).first()
            assert row is not None and row.license_code == code
            assert row.activated_by == "admin"
            assert row.hwid_hash == licensing.hwid_short(_TEST_FP)
            assert row.payload_json
        # Stored in both license.dat files (same blob format as markers).
        paths = main._license_file_paths()
        assert len(paths) >= 2
        found = 0
        for path in paths:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as fh:
                    assert main._license_blob_decode(fh.read()) == code
                found += 1
        assert found >= 2
        # Audit row for the activation.
        with main.SessionLocal() as db:
            rows = db.query(main.Log).filter(
                main.Log.action_type == "license_activate",
                main.Log.user == "admin").all()
        assert rows
    finally:
        _clear_license()


def test_activation_wrong_machine(client):
    headers = _login(client)
    other_fp = {"machine_id": "99" * 32, "sysuuid": "88" * 32,
                "board": "77" * 32, "disk": "66" * 32, "cpu": "55" * 32}
    resp, _h, _code = issue_test_license(client, headers=headers,
                                         fingerprint=other_fp)
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == "wrong_machine"
    assert resp.json()["message"]
    assert client.get("/api/license/status").json()["licensed"] is False


def test_activation_expired(client):
    headers = _login(client)
    resp, _h, _code = issue_test_license(client, headers=headers, days=-1)
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == "expired"
    assert resp.json()["message"]


def test_activation_bad_signature_and_bad_format(client):
    headers = _login(client)
    resp, _h, code = issue_test_license(client, headers=headers)
    assert resp.status_code == 200, resp.text
    # A license that verifies must not survive a one-character change in
    # the signature (raw dotted form, so the change is unambiguous).
    raw = licensing._ungroup_code(code)
    payload_b64, sig_b64 = raw.split(".")
    tampered_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
    bad = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                      json={"code": "LIC1." + payload_b64 + "." + tampered_sig})
    assert bad.status_code == 400, bad.text
    assert bad.json()["detail"] == "bad_signature"
    _clear_license()
    # Unknown key id.
    from datetime import datetime as _dt
    payload = {"v": 1, "kid": "inv-9999-x", "type": "perpetual",
               "name": "Nobody", "feat": ["core"], "hwid": _TEST_FP,
               "iat": _dt.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "exp": None}
    from conftest import _TEST_PRIVATE_SEED
    unknown = licensing.build_license_code(payload, _TEST_PRIVATE_SEED)
    r = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                    json={"code": unknown})
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "unknown_key"
    # Not a license at all.
    garbage = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                          json={"code": "not-a-license"})
    assert garbage.status_code == 400, garbage.text
    assert garbage.json()["detail"] == "bad_format"
    assert garbage.json()["message"]


def test_activation_keeps_data_dashes_intact(client):
    """Regression (worker A): base64url contains "-", so the code must
    never be dash-stripped — only whitespace is stripped on entry."""
    from conftest import _TEST_PRIVATE_SEED
    headers = _login(client)
    now = datetime.utcnow()
    code = None
    for i in range(20):
        payload = {"v": 1, "kid": "inv-2026-12-a", "type": "perpetual",
                   "name": "Dash %d" % i, "feat": ["core"], "hwid": _TEST_FP,
                   "iat": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "exp": None}
        candidate = licensing.build_license_code(payload, _TEST_PRIVATE_SEED)
        raw = licensing._ungroup_code(candidate)
        payload_b64, sig_b64 = raw.split(".")
        if "-" in payload_b64 or "-" in sig_b64:
            code = candidate
            break
    assert code is not None, "no data dash found in 20 generated codes"
    # Dash-stripping the code (the old §2.1 instruction) must NOT verify.
    stripped = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                           json={"code": re.sub(r"[\s-]+", "", code)})
    assert stripped.status_code == 400, stripped.text
    assert stripped.json()["detail"] == "bad_format"
    # The same code pasted with whitespace/newlines activates fine.
    pasted = "\n".join(code[i:i + 40] for i in range(0, len(code), 40))
    try:
        ok = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                         json={"code": pasted})
        assert ok.status_code == 200, ok.text
        assert ok.json()["licensed"] is True
    finally:
        _clear_license()


def test_activation_requires_session(client):
    resp, _h, _code = issue_test_license(client)
    assert resp.status_code == 200, resp.text
    _clear_license()
    # No session at all: 401, not a license error.
    r = client.post("/api/license/activate", auth=ADMIN,
                    json={"code": "LIC1.abc.def"})
    assert r.status_code == 401, r.text


# =====================================================================
# Trial markers
# =====================================================================
def _marker_machine_user_paths():
    """Pick the machine-wide and per-user file marker paths from
    licensing.marker_locations() (a list of (kind, location) tuples).
    Machine-wide is the %ProgramData% path, per-user the %APPDATA% one
    (under the test marker root: programdata/ vs localshare/)."""
    files = [loc for _kind, loc in licensing.marker_locations()
             if loc.endswith("trial.dat")]
    assert len(files) >= 2, files
    machine = next((p for p in files if "programdata" in p.lower()), files[0])
    user = next((p for p in files
                 if "localshare" in p.lower() or "appdata" in p.lower()),
                files[-1])
    assert machine != user, files
    return machine, user

def test_trial_earliest_wins_across_markers(client, monkeypatch):
    snap = _trial_snapshot()
    try:
        markers = licensing.read_trial_markers()
        assert markers
        start0 = min(m["started_at"] for m in markers)
        last0 = max(m["last_seen"] for m in markers)
        machine_path, user_path = _marker_machine_user_paths()
        # Machine marker 2 h earlier, user marker 1 h later: the earliest
        # (machine) start must win, and the DB row (start0) must not win.
        _write_marker_at(monkeypatch, machine_path,
                         start0 - timedelta(hours=2), last0)
        _write_marker_at(monkeypatch, user_path,
                         start0 + timedelta(hours=1), last0)
        main._license_reset_caches()
        body = client.get("/api/license/status").json()
        assert body["trial_started_at"] == \
            (start0 - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert body["trial_active"] is True
    finally:
        _trial_restore(snap)


def test_tampered_marker_ignored(client):
    snap = _trial_snapshot()
    try:
        markers = licensing.read_trial_markers()
        assert markers
        start0 = min(m["started_at"] for m in markers)
        _machine_path, user_path = _marker_machine_user_paths()
        with open(user_path, "r", encoding="utf-8") as fh:
            blob = fh.read()
        dot = blob.index(".")
        pos = 5  # inside the payload segment, before the signature
        replacement = "A" if blob[pos] != "A" else "B"
        tampered = blob[:pos] + replacement + blob[pos + 1:]
        assert tampered != blob
        with open(user_path, "w", encoding="utf-8") as fh:
            fh.write(tampered)
        # The tampered marker is ignored, not an error: the surviving
        # valid markers still define the trial.
        survivors = licensing.read_trial_markers()
        assert survivors
        assert all(m["started_at"] == start0 for m in survivors)
        assert len(survivors) == len(markers) - 1
        body = client.get("/api/license/status").json()
        assert body["trial_active"] is True
        assert body["trial_started_at"] == start0.strftime("%Y-%m-%dT%H:%M:%SZ")
    finally:
        _trial_restore(snap)


def test_clock_rollback_floor(client):
    with _rolled_back_trial() as (start, last):
        now = datetime.utcnow()
        with main.SessionLocal() as db:
            effective = licensing.effective_now(db)
        # The floor lifts effective time to the recorded last_seen,
        # so the wall clock going backwards cannot add trial hours.
        assert effective >= last - timedelta(seconds=5)
        assert effective > now
        state = licensing.get_trial_state(effective)
        assert state["status"] == "expired"
        assert state["remaining_seconds"] == 0
        body = client.get("/api/license/status").json()
        assert body["trial_active"] is False
        assert body["trial_remaining_seconds"] == 0
        headers = _login(client)
        assert client.get("/api/state", auth=ADMIN,
                          headers=headers).status_code == 402


# =====================================================================
# License survives a DB restore (file copy re-adoption)
# =====================================================================
def test_license_survives_db_restore_via_file_copy(client):
    headers = _login(client)
    resp, _h, code = issue_test_license(client, headers=headers)
    assert resp.status_code == 200, resp.text
    # Simulate restoring an old DB backup: the license row is gone.
    with main.SessionLocal() as db:
        db.query(main.LicenseState).filter_by(id=1).delete()
        db.commit()
    # The file copy serves the verdict immediately — no restart needed.
    assert client.get("/api/license/status").json()["licensed"] is True
    # And a fresh server start re-adopts the license back into the DB.
    try:
        with TestClient(main.app) as fresh:
            body = fresh.get("/api/license/status").json()
            assert body["licensed"] is True
            assert body["license"]["key_id"] == "inv-2026-12-a"
        with main.SessionLocal() as db:
            row = db.query(main.LicenseState).filter_by(id=1).first()
            assert row is not None and row.license_code == code
    finally:
        _clear_license()


# =====================================================================
# GitHub update: licensing.py must survive the installer allow-list
# (v76: the license module ships as source, not compiled .pyc)
# =====================================================================
def _fake_release_tree(tmp_path):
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
    import shutil
    shutil.copy2(os.path.join(os.path.dirname(main.__file__), "..", "tools",
                              "update", "installer.py"),
                 root / "tools" / "update" / "installer.py")
    return root


def test_github_update_copies_licensing_py(tmp_path):
    root = _fake_release_tree(tmp_path)
    lic_src = os.path.join(os.path.dirname(main.__file__), "licensing.py")
    with open(lic_src, encoding="utf-8") as fh:
        lic_text = fh.read()
    zpath = tmp_path / "release.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("app/main.py", "NEW MAIN")
        zf.writestr("app/frontend/index.html", "NEW HTML")
        zf.writestr("app/version.json", '{"version":"76.0.0"}')
        zf.writestr("app/licensing.py", lic_text)
        zf.writestr("app/inventory.db", "BAD DB")
    proc = subprocess.run(
        [sys.executable, str(root / "tools" / "update" / "installer.py"),
         str(zpath), "v76.0.0"],
        input="\n\n", text=True, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "NEW MAIN"
    assert (root / "app" / "licensing.py").read_text(encoding="utf-8") == lic_text
    con = sqlite3.connect(root / "app" / "inventory.db")
    assert con.execute("SELECT data FROM app_state WHERE id=1").fetchone() == ("keep-me",)
    con.close()


def test_github_update_refuses_release_without_licensing_py(tmp_path):
    root = _fake_release_tree(tmp_path)
    zpath = tmp_path / "release.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("app/main.py", "NEW MAIN")
        zf.writestr("app/frontend/index.html", "NEW HTML")
        zf.writestr("app/version.json", '{"version":"76.0.0"}')
    proc = subprocess.run(
        [sys.executable, str(root / "tools" / "update" / "installer.py"),
         str(zpath), "v76.0.0"],
        input="\n\n", text=True, capture_output=True, timeout=60)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "licensing.py" in proc.stdout + proc.stderr
    # Nothing was installed: the old files are untouched.
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "OLD MAIN"


# =====================================================================
# Rate limits
# =====================================================================
def test_license_status_rate_limit(client):
    for _ in range(60):
        assert client.get("/api/license/status").status_code == 200
    r = client.get("/api/license/status")
    assert r.status_code == 429, r.text


def test_license_activate_rate_limit(client):
    headers = _login(client)
    for _ in range(10):
        r = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                        json={"code": "not-a-license"})
        assert r.status_code == 400, r.text
    r = client.post("/api/license/activate", auth=ADMIN, headers=headers,
                    json={"code": "not-a-license"})
    assert r.status_code == 429, r.text


# =====================================================================
# Python-version gate: server.bat must accept future releases (v77)
# =====================================================================
def test_check_python_gate():
    """The v76 findstr pattern capped acceptance at 3.19; the v77 gate
    compares sys.version_info, so 3.20+ and 4.x are accepted too."""
    tools_dir = os.path.join(os.path.dirname(main.__file__), "..", "tools")
    script = os.path.join(tools_dir, "check_python.py")
    sys.path.insert(0, tools_dir)
    try:
        import check_python
        assert check_python.check((3, 9, 13)) == 1
        assert check_python.check((3, 10, 0)) == 0
        assert check_python.check((3, 14, 7)) == 0
        assert check_python.check((3, 20, 0)) == 0
        assert check_python.check((4, 0, 0)) == 0
    finally:
        sys.path.remove(tools_dir)
        sys.modules.pop("check_python", None)
    proc = subprocess.run([sys.executable, script],
                          capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    with open(os.path.join(os.path.dirname(main.__file__), "..", "server.bat"),
              encoding="utf-8") as fh:
        bat = fh.read()
    assert "check_python.py" in bat
    assert "Python 3.12" not in bat
    assert "3.1[0-9]" not in bat


def test_server_bat_py_launcher_fallback():
    """v79: fresh setup must try the `py` launcher when `python` is not
    on PATH (the usual case: Python installed without "Add to PATH").
    Static check only -- server.bat is a Windows batch file and cannot
    run in this sandbox."""
    with open(os.path.join(os.path.dirname(main.__file__), "..", "server.bat"),
              encoding="utf-8") as fh:
        bat = fh.read()
    assert "py -3 --version" in bat
    assert "SETUP_CMD=py -3" in bat
    assert "%SETUP_CMD% -m venv" in bat
    assert "%SETUP_CMD%" in bat and "check_python.py" in bat
    # `python` is still tried first; the launcher is only the fallback.
    assert bat.index("python --version") < bat.index("py -3 --version")
    # The not-installed error survives for the case where neither exists.
    assert "Python is not installed or not on PATH" in bat

    # v80: when both PATH lookups fail, setup searches the standard
    # install folders and gates each candidate with check_python.py.
    assert 'Programs\\Python' in bat
    assert 'ProgramFiles%\\Python*' in bat
    # v3.4.3 fix (6): SETUP_CMD stores the path QUOTED -- a path under
    # Program Files (with a space) would break %SETUP_CMD% expansion
    # unquoted. The pre-3.4.3 form was SETUP_CMD=%%D\python.exe.
    assert 'SETUP_CMD="%%D\\python.exe"' in bat
    assert bat.index("py -3 --version") < bat.index('Programs\\Python')
    assert bat.index('Programs\\Python') < bat.index(
        "echo ERROR: Python is not installed or not on PATH.")


def test_generate_license_accepts_request_code(tmp_path):
    """v81: generate_license.py --hwid accepts a REQ1 request code (the
    one code the customer copies from the lock screen). The issued
    license verifies ok for that machine."""
    import base64 as _b64
    key_file = tmp_path / "test_vendor_key.txt"
    key_file.write_text(_b64.b64encode(_TEST_PRIVATE_SEED).decode("ascii"))
    req = licensing.make_request_code(_TEST_FP)
    assert req.startswith("REQ1.")
    gen = os.path.join(os.path.dirname(main.__file__), "..", "tools",
                       "licensing", "generate_license.py")
    proc = subprocess.run(
        [sys.executable, gen, "--private-key", str(key_file),
         "--hwid", req, "--name", "Test Customer", "--perpetual"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    code = next((ln.strip() for ln in proc.stdout.splitlines()
                 if ln.strip().startswith("LIC1")), "")
    assert code, proc.stdout
    ok, payload, reason = licensing.verify_license(
        code, _TEST_FP, datetime.utcnow())
    assert ok, reason
    assert payload["name"] == "Test Customer"
    assert payload["exp"] is None
