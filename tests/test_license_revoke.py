"""License revoke (v83): POST /api/license/revoke.

Runs the REAL licensing path with the throwaway test keypair from
conftest.py (no bypass of any kind). Revoke must clear the license
EVERYWHERE the verdict reads it (DB row + every license.dat file
copy) so it cannot be re-adopted on restart, while leaving the trial
markers and trial DB fields exactly as they were.
"""
import os
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import licensing
import main
from conftest import _TEST_FP, _TEST_PRIVATE_SEED

ADMIN = ("admin", "admin123")
# No Amir/Ali users exist in conftest (only admin is seeded), so this
# file creates them: Amir is an editor (can_edit), Ali is preview-only.
EDITOR = ("amir", "am1r-pass")
PREVIEW = ("ali", "al1-pass")
DAYS = 30


@pytest.fixture(autouse=True)
def _revoke_test_isolation(monkeypatch):
    # Same isolation as test_license.py / test_license_stacking.py,
    # plus the revoke rate-limit bucket. The SYSTEM-profile copy is real
    # machine state (the auto-start task may have written it); a test must
    # never read or delete it.
    monkeypatch.setattr(main, "_license_system_profile_paths", lambda: [])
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


@pytest.fixture()
def client(_revoke_test_isolation):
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


def _build_code(days=DAYS, iat=None, name="Revoke Customer",
                license_type=None, fingerprint=None):
    """Sign a REAL code with the throwaway test key. Returns (code,
    payload). iat/exp are second-precision datetimes."""
    now = iat or datetime.utcnow()
    payload = {
        "v": 1,
        "kid": "inv-2026-12-a",
        "type": license_type or ("perpetual" if days is None else "annual"),
        "name": name,
        "feat": ["core"],
        "hwid": dict(fingerprint) if fingerprint is not None else dict(_TEST_FP),
        "iat": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "exp": None if days is None else
        (now + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return licensing.build_license_code(payload, _TEST_PRIVATE_SEED), payload


def _activate(c, headers, code):
    return c.post("/api/license/activate", auth=ADMIN, headers=headers,
                  json={"code": code})


def _revoke(c, headers, auth=ADMIN):
    return c.post("/api/license/revoke", auth=auth, headers=headers)


def _row_snapshot():
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        if row is None:
            return None
        return (row.license_code, row.payload_json, row.activated_at,
                row.activated_by, row.hwid_hash, row.stacked_expires_at,
                row.trial_started_at, row.trial_last_seen)


def _file_blobs():
    blobs = {}
    for path in main._license_file_paths():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                blobs[path] = fh.read()
        except OSError:
            pass
    return blobs


def _trial_snapshot():
    markers = licensing.read_trial_markers()
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        db_state = None
        if row is not None:
            db_state = (row.trial_started_at, row.trial_last_seen)
    return markers, db_state


def _set_trial(start, last_seen):
    licensing.write_trial_marker(start, last_seen)
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        if row is not None:
            row.trial_started_at = start
            row.trial_last_seen = last_seen
            db.commit()
    main._license_reset_caches()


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


def _ensure_users():
    with main.SessionLocal() as db:
        for username, password, can_edit in (
                (EDITOR[0], EDITOR[1], True),
                (PREVIEW[0], PREVIEW[1], False)):
            if not db.query(main.User).filter_by(username=username).first():
                db.add(main.User(username=username,
                                 hashed_password=main.pwd_context.hash(password),
                                 can_edit=can_edit))
        db.commit()


def _drop_users():
    with main.SessionLocal() as db:
        for username, _password in (EDITOR, PREVIEW):
            db.query(main.UserSession).filter_by(username=username).delete()
            db.query(main.User).filter_by(username=username).delete()
        db.commit()


def _last_audit_row(action_type):
    with main.SessionLocal() as db:
        return (db.query(main.Log).filter_by(action_type=action_type)
                .order_by(main.Log.id.desc()).first())


def _status_trial_fields(body):
    return (body["trial_active"], body["trial_remaining_seconds"],
            body["trial_started_at"], body["trial_ends_at"])


# =====================================================================
# Admin revoke: perpetual license
# =====================================================================
def test_revoke_perpetual_license(client):
    headers = _login(client)
    with _expired_trial():
        code, _p = _build_code(days=None, name="Revoke Customer")
        r = _activate(client, headers, code)
        assert r.status_code == 200, r.text
        assert r.json()["licensed"] is True
        before_files = _file_blobs()
        assert before_files, "license.dat files must exist after activation"
        before_row = _row_snapshot()
        assert before_row[0] == code
        trial_before = _trial_snapshot()
        status_before = client.get("/api/license/status").json()
        assert status_before["licensed"] is True

        resp = _revoke(client, headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["revoked"] is True
        assert body["files_deleted"] == len(before_files)
        assert body["licensed"] is False
        assert body["license"] is None
        assert "حذف شد" in body["message"]

        # DB row: license fields cleared, trial fields untouched.
        row = _row_snapshot()
        assert row[:6] == ("", "", None, "", "", None)
        assert row[6:] == before_row[6:]
        # Both (all) license.dat file copies gone.
        assert _file_blobs() == {}
        for path in main._license_file_paths():
            assert not os.path.exists(path)
        # Trial markers + trial state UNCHANGED (trial still expired).
        assert _trial_snapshot() == trial_before
        assert _status_trial_fields(client.get("/api/license/status").json()) == \
            _status_trial_fields(status_before)
        # No re-adoption: fresh verdict reads + status still unlicensed,
        # and the middleware now locks protected endpoints.
        with main.SessionLocal() as db:
            assert main._license_db_license(
                db, main._license_fingerprint(),
                datetime.utcnow()) == (None, None, None)
        assert client.get("/api/license/status").json()["licensed"] is False
        assert client.get("/api/state", auth=ADMIN,
                          headers=headers).status_code == 402
        # Audit row written for the admin who revoked.
        audit = _last_audit_row("license_revoke")
        assert audit is not None
        assert audit.user == "admin"
        assert "مجوز باطل شد" in (audit.details or "")


def test_revoke_stacked_time_limited_license(client):
    headers = _login(client)
    t0 = datetime.utcnow().replace(microsecond=0)
    code1, _p1 = _build_code(days=DAYS, iat=t0)
    assert _activate(client, headers, code1).status_code == 200
    code2, _p2 = _build_code(days=DAYS, iat=t0, name="Revoke Customer 2")
    r2 = _activate(client, headers, code2)
    assert r2.status_code == 200, r2.text
    assert r2.json()["applied"] == "extended"
    assert r2.json()["license"]["stacked"] is True
    row = _row_snapshot()
    assert row[0] == code2
    assert row[5] == t0 + timedelta(days=2 * DAYS)  # stacked_expires_at

    resp = _revoke(client, headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["revoked"] is True
    assert body["licensed"] is False
    # Stacked expiry cleared along with the rest of the license fields.
    assert _row_snapshot()[:6] == ("", "", None, "", "", None)
    assert _file_blobs() == {}
    assert client.get("/api/license/status").json()["licensed"] is False


def test_revoke_file_only_license(client):
    """DB row already cleared (e.g. a restore) but the license.dat
    copies survive: revoke must still report revoked=true and delete
    the files, or the verdict would re-adopt them."""
    headers = _login(client)
    code, _p = _build_code(days=None, name="Revoke Customer")
    assert _activate(client, headers, code).status_code == 200
    assert client.get("/api/license/status").json()["licensed"] is True
    # Clear the DB row only, like a partial restore would.
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        row.license_code = ""
        row.payload_json = ""
        row.activated_at = None
        row.activated_by = ""
        row.hwid_hash = ""
        row.stacked_expires_at = None
        db.commit()
    main._license_reset_caches()
    # The file fallback still licenses the machine.
    assert client.get("/api/license/status").json()["licensed"] is True
    before_files = _file_blobs()
    assert before_files

    resp = _revoke(client, headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["revoked"] is True
    assert resp.json()["files_deleted"] == len(before_files)
    assert resp.json()["licensed"] is False
    assert _file_blobs() == {}
    assert client.get("/api/license/status").json()["licensed"] is False


def test_reactivate_after_revoke(client):
    headers = _login(client)
    code_perm, _pp = _build_code(days=None, name="Revoke Customer")
    assert _activate(client, headers, code_perm).status_code == 200
    resp = _revoke(client, headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["revoked"] is True
    assert resp.json()["licensed"] is False
    # A fresh 30-day code activates cleanly afterwards.
    code30, _p30 = _build_code(days=DAYS, name="Revoke Customer 2")
    r = _activate(client, headers, code30)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["licensed"] is True
    assert body["applied"] == "new"
    assert body["license"]["type"] == "time-limited"  # v85 (5): derived
    # from the effective expiry, not the code's raw "annual" label.
    assert _row_snapshot()[0] == code30
    assert _file_blobs(), "license.dat files must exist after re-activation"


# =====================================================================
# Non-admin / unauthenticated / nothing to revoke
# =====================================================================
def test_revoke_as_non_admin_is_403_and_changes_nothing(client):
    _ensure_users()
    try:
        headers = _login(client)
        code, _p = _build_code(days=None, name="Revoke Customer")
        assert _activate(client, headers, code).status_code == 200
        before_row = _row_snapshot()
        before_files = _file_blobs()
        assert before_files
        assert client.get("/api/license/status").json()["licensed"] is True
        for auth in (EDITOR, PREVIEW):
            user_headers = _login(client, auth=auth)
            r = _revoke(client, user_headers, auth=auth)
            assert r.status_code == 403, r.text
            assert _row_snapshot() == before_row
            assert _file_blobs() == before_files
            assert client.get("/api/license/status").json()["licensed"] is True
        # The admin can still revoke afterwards.
        resp = _revoke(client, headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["revoked"] is True
    finally:
        _drop_users()


def test_revoke_with_no_license(client):
    headers = _login(client)
    assert client.get("/api/license/status").json()["licensed"] is False
    before_row = _row_snapshot()
    resp = _revoke(client, headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["revoked"] is False
    assert body["files_deleted"] == 0
    assert body["licensed"] is False
    assert body["license"] is None
    assert "وجود ندارد" in body["message"]
    assert _row_snapshot() == before_row
    assert _file_blobs() == {}
    # A second revoke is the same no-op (idempotent).
    resp2 = _revoke(client, headers)
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["revoked"] is False


def test_revoke_without_session_is_401(client):
    code, _p = _build_code(days=None, name="Revoke Customer")
    r = client.post("/api/license/revoke", auth=ADMIN)
    assert r.status_code == 401, r.text
    assert _row_snapshot()[0] == ""
    assert _file_blobs() == {}
