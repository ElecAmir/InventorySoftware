"""License stacking (v82): a second time-limited code EXTENDS the first.

Runs the REAL licensing path with the throwaway test keypair from
conftest.py (no bypass of any kind). Time travel to day 40 is done by
monkeypatching main._license_effective_now -- the single place the
license code reads "now" -- so verify/status/activate all see the
simulated time while sessions and the wall clock stay real.
"""
import json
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
EDITOR = ("stackeditor", "ed1t0r-pass")
DAYS = 30


@pytest.fixture(autouse=True)
def _stacking_test_isolation():
    # Same isolation as test_license.py, plus the stacked column.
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
def client(_stacking_test_isolation):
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


def _iso(value):
    """Parse an ISO+Z string (or None) to a naive datetime."""
    if value is None:
        return None
    s = str(value).strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    moment = datetime.fromisoformat(s)
    if moment.tzinfo is not None:
        moment = (moment - moment.utcoffset()).replace(tzinfo=None)
    return moment


def _build_code(days=DAYS, iat=None, name="Stack Customer",
                license_type=None, fingerprint=None):
    """Sign a REAL code with the throwaway test key. Returns (code,
    payload). iat/exp are second-precision datetimes so durations are
    exact: a 30-day code has exp - iat == exactly 30 days."""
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


def _row_snapshot():
    with main.SessionLocal() as db:
        row = db.query(main.LicenseState).filter_by(id=1).first()
        if row is None:
            return None
        return (row.license_code, row.payload_json, row.activated_at,
                row.activated_by, row.hwid_hash, row.stacked_expires_at)


def _file_blobs():
    blobs = {}
    for path in main._license_file_paths():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                blobs[path] = fh.read()
        except OSError:
            pass
    return blobs


@contextmanager
def _at_time(monkeypatch, when):
    """Run the block with the license clock at `when` (a datetime).

    The patch is undone on exit: leaving a future clock active would
    make every later activation look expired (and a last_seen touch
    under the future clock would write a day-61 trial marker that
    floors effective_now for every later test in the process)."""
    monkeypatch.setattr(main, "_license_effective_now",
                        lambda db=None: when)
    main._license_reset_caches()
    main._LICENSE_LAST_SEEN_MONO = time.monotonic()
    try:
        yield
    finally:
        monkeypatch.undo()
        main._license_reset_caches()
        main._LICENSE_LAST_SEEN_MONO = time.monotonic()


def _ensure_editor():
    with main.SessionLocal() as db:
        if not db.query(main.User).filter_by(username=EDITOR[0]).first():
            db.add(main.User(username=EDITOR[0],
                             hashed_password=main.pwd_context.hash(EDITOR[1]),
                             can_edit=False))
            db.commit()


def _drop_editor():
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=EDITOR[0]).delete()
        db.query(main.User).filter_by(username=EDITOR[0]).delete()
        db.commit()


# =====================================================================
# verify_license check_expiry flag (unit level)
# =====================================================================
def test_verify_license_check_expiry_flag():
    now = datetime.utcnow()
    code, _payload = _build_code(days=-1, iat=now)
    # Normal check: the expired code is refused.
    ok, payload, reason = licensing.verify_license(code, _TEST_FP, now)
    assert ok is False and reason == "expired" and payload is not None
    # No-expiry check: signature + fingerprint still verify, so the
    # code is accepted (the caller applies its own expiry rule).
    ok, payload, reason = licensing.verify_license(
        code, _TEST_FP, now, check_expiry=False)
    assert ok is True and reason == "ok" and payload is not None
    # The issued-in-future check still applies with the flag off.
    future = now + timedelta(hours=2)
    code2, _p2 = _build_code(days=30, iat=future)
    ok, _p, reason = licensing.verify_license(
        code2, _TEST_FP, now, check_expiry=False)
    assert ok is False and reason == "issued_in_future"


def test_verify_cache_key_includes_check_expiry_flag():
    now = datetime.utcnow()
    code, _payload = _build_code(days=-1, iat=now)
    # No-expiry verdict first: ok. The normal verdict after it must
    # NOT reuse that cached "ok".
    ok, _p, reason = main._license_verify_cached(code, _TEST_FP, now,
                                                 check_expiry=False)
    assert ok is True and reason == "ok"
    ok, _p, reason = main._license_verify_cached(code, _TEST_FP, now,
                                                 check_expiry=True)
    assert ok is False and reason == "expired"
    # And the no-expiry verdict still reads back as ok afterwards.
    ok, _p, reason = main._license_verify_cached(code, _TEST_FP, now,
                                                 check_expiry=False)
    assert ok is True and reason == "ok"


# =====================================================================
# Fresh activation + stacking
# =====================================================================
def test_fresh_time_limited_activation(client):
    headers = _login(client)
    t0 = datetime.utcnow().replace(microsecond=0)  # codes are second-precision
    code, payload = _build_code(days=DAYS, iat=t0)
    r = _activate(client, headers, code)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["licensed"] is True
    assert body["applied"] == "new"
    assert body["previous_expires_at"] is None
    assert _iso(body["new_expires_at"]) == t0 + timedelta(days=DAYS)
    assert body["added_days"] is None
    assert body["message"]
    lic = body["license"]
    # v85 (5): the status type is derived from the effective expiry, not
    # the code's raw label -- this code's payload says "annual" but the
    # status reports the canonical "time-limited".
    assert lic["type"] == "time-limited"
    assert _iso(lic["expires_at"]) == t0 + timedelta(days=DAYS)
    # Fresh activation stores stacked_expires_at == the code's own exp:
    # no extra time was accumulated, so it is NOT stacked (v82 fix).
    assert lic["stacked"] is False
    assert _iso(lic["iat"]) == t0
    assert lic["activated_at"] is not None
    assert lic["licensee"] == "Stack Customer"
    # The DB row carries the stacked expiry (== the code's own exp on
    # a fresh activation) and the activating user.
    row = _row_snapshot()
    assert row[0] == code
    assert row[2] is not None  # activated_at
    assert row[3] == "admin"  # activated_by
    assert row[5] == t0 + timedelta(days=DAYS)  # stacked_expires_at


def test_second_code_extends_first(client):
    headers = _login(client)
    t0 = datetime.utcnow().replace(microsecond=0)  # codes are second-precision
    code1, _p1 = _build_code(days=DAYS, iat=t0, name="Stack Customer")
    r1 = _activate(client, headers, code1)
    assert r1.status_code == 200, r1.text
    assert r1.json()["applied"] == "new"
    # A distinct second code (different name => different signed
    # payload); same 30-day duration, same issue time.
    code2, _p2 = _build_code(days=DAYS, iat=t0, name="Stack Customer 2")
    assert code2 != code1
    r2 = _activate(client, headers, code2)
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert body["applied"] == "extended"
    assert body["added_days"] == 30.0
    assert _iso(body["previous_expires_at"]) == t0 + timedelta(days=DAYS)
    assert _iso(body["new_expires_at"]) == t0 + timedelta(days=2 * DAYS)
    assert "30" in body["message"]  # «اعتبار 30 روز افزایش یافت»
    lic = body["license"]
    assert _iso(lic["expires_at"]) == t0 + timedelta(days=2 * DAYS)
    assert lic["stacked"] is True
    # The stored code is the SECOND one, stacked to day 60.
    row = _row_snapshot()
    assert row[0] == code2
    assert row[5] == t0 + timedelta(days=2 * DAYS)


def test_day_40_still_licensed_after_two_30_day_codes(client, monkeypatch):
    """The stored (second) code's own exp is day 30, but the stacked
    expiry is day 60: at day 40 the machine must still be licensed."""
    headers = _login(client)
    t0 = datetime.utcnow().replace(microsecond=0)  # codes are second-precision
    code1, _p1 = _build_code(days=DAYS, iat=t0)
    assert _activate(client, headers, code1).status_code == 200
    code2, _p2 = _build_code(days=DAYS, iat=t0, name="Stack Customer 2")
    assert _activate(client, headers, code2).status_code == 200
    # The stored code's own exp is already past at day 40.
    stored = json.loads(_row_snapshot()[1])
    assert _iso(stored["exp"]) == t0 + timedelta(days=DAYS)
    with _at_time(monkeypatch, t0 + timedelta(days=40)):
        assert t0 + timedelta(days=40) > _iso(stored["exp"])
        body = client.get("/api/license/status").json()
        assert body["licensed"] is True
        assert body["trial_active"] is False
        assert _iso(body["license"]["expires_at"]) == t0 + timedelta(days=2 * DAYS)
        assert body["license"]["stacked"] is True
        # A protected endpoint works too (the middleware uses the same
        # stacking-aware verdict).
        assert client.get("/api/state", auth=ADMIN,
                          headers=headers).status_code == 200


def test_stacked_expiry_passed_means_not_licensed(client, monkeypatch):
    """At day 61 the stacked expiry has passed: not licensed, and a
    code issued at day 61 starts over (applied='new') instead of
    extending the expired license."""
    headers = _login(client)
    t0 = datetime.utcnow().replace(microsecond=0)  # codes are second-precision
    code1, _p1 = _build_code(days=DAYS, iat=t0)
    assert _activate(client, headers, code1).status_code == 200
    code2, _p2 = _build_code(days=DAYS, iat=t0, name="Stack Customer 2")
    assert _activate(client, headers, code2).status_code == 200
    day61 = t0 + timedelta(days=61)
    with _at_time(monkeypatch, day61):
        body = client.get("/api/license/status").json()
        assert body["licensed"] is False
        assert body["license"] is None
        # A fresh code issued at day 61 starts over: the expired
        # stacked license does not extend.
        code3, _p3 = _build_code(days=DAYS, iat=day61,
                                 name="Stack Customer 3")
        r = _activate(client, headers, code3)
        assert r.status_code == 200, r.text
        assert r.json()["applied"] == "new"
        assert _iso(r.json()["new_expires_at"]) == day61 + timedelta(days=DAYS)
        assert client.get("/api/license/status").json()["licensed"] is True


# =====================================================================
# Perpetual
# =====================================================================
def test_perpetual_replaces_time_limited(client):
    headers = _login(client)
    t0 = datetime.utcnow().replace(microsecond=0)  # codes are second-precision
    code1, _p1 = _build_code(days=DAYS, iat=t0)
    assert _activate(client, headers, code1).status_code == 200
    assert _row_snapshot()[5] is not None
    code_perm, _pp = _build_code(days=None, name="Stack Customer")
    r = _activate(client, headers, code_perm)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] == "perpetual"
    assert _iso(body["previous_expires_at"]) == t0 + timedelta(days=DAYS)
    assert body["new_expires_at"] is None
    assert body["added_days"] is None
    assert "مدت‌دار" in body["message"]  # previous time-limited removed
    lic = body["license"]
    assert lic["type"] == "perpetual"
    assert lic["expires_at"] is None
    assert lic["stacked"] is False
    # Stacking cleared in the DB row.
    row = _row_snapshot()
    assert row[0] == code_perm
    assert row[5] is None
    # A second perpetual just replaces the code, stacking stays clear.
    code_perm2, _pp2 = _build_code(days=None, name="Stack Customer 2")
    r2 = _activate(client, headers, code_perm2)
    assert r2.status_code == 200, r2.text
    assert r2.json()["applied"] == "perpetual"
    assert "مدت‌دار" not in r2.json()["message"]
    assert _row_snapshot()[0] == code_perm2
    assert _row_snapshot()[5] is None


def test_time_limited_over_perpetual_refused(client):
    headers = _login(client)
    code_perm, _pp = _build_code(days=None, name="Stack Customer")
    r = _activate(client, headers, code_perm)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "perpetual"
    before_row = _row_snapshot()
    before_files = _file_blobs()
    assert before_files, "license.dat files must exist after activation"
    code30, _p30 = _build_code(days=DAYS, name="Stack Customer")
    bad = _activate(client, headers, code30)
    assert bad.status_code == 409, bad.text
    assert bad.json()["detail"] == "downgrade_refused"
    assert bad.json()["applied"] == "rejected"
    assert bad.json()["message"]
    # NOTHING changed: same row, same file blobs (byte-identical --
    # the blob carries a write timestamp, so any rewrite would differ).
    assert _row_snapshot() == before_row
    assert _file_blobs() == before_files
    # Still licensed with the perpetual code.
    assert client.get("/api/license/status").json()["license"]["type"] == "perpetual"


# =====================================================================
# Admin-only activation
# =====================================================================
def test_activate_as_non_admin_is_403_and_changes_nothing(client):
    _ensure_editor()
    try:
        headers = _login(client, auth=EDITOR)
        code, _p = _build_code(days=DAYS, name="Stack Customer")
        before_row = _row_snapshot()
        r = client.post("/api/license/activate", auth=EDITOR,
                        headers=headers, json={"code": code})
        assert r.status_code == 403, r.text
        assert _row_snapshot() == before_row
        assert _file_blobs() == {}
        assert client.get("/api/license/status").json()["licensed"] is False
    finally:
        _drop_editor()


def test_activate_without_session_is_401(client):
    code, _p = _build_code(days=DAYS, name="Stack Customer")
    r = client.post("/api/license/activate", auth=ADMIN,
                    json={"code": code})
    assert r.status_code == 401, r.text
    assert _row_snapshot()[0] == ""


# =====================================================================
# Status payload shape
# =====================================================================
def test_status_exposes_effective_expiry_and_stacking_fields(client):
    headers = _login(client)
    t0 = datetime.utcnow().replace(microsecond=0)  # codes are second-precision
    code1, _p1 = _build_code(days=DAYS, iat=t0)
    assert _activate(client, headers, code1).status_code == 200
    code2, _p2 = _build_code(days=DAYS, iat=t0, name="Stack Customer 2")
    assert _activate(client, headers, code2).status_code == 200
    body = client.get("/api/license/status").json()
    assert body["licensed"] is True
    lic = body["license"]
    assert set(lic) >= {"type", "expires_at", "licensee", "key_id",
                        "iat", "activated_at", "stacked"}
    assert _iso(lic["expires_at"]) == t0 + timedelta(days=2 * DAYS)
    assert _iso(lic["iat"]) == t0
    assert lic["activated_at"] is not None
    assert lic["stacked"] is True
    assert lic["licensee"] == "Stack Customer 2"  # the stored 2nd code
    assert lic["key_id"] == "inv-2026-12-a"
    # Top-level fields from the shared contract are untouched.
    assert body["trial_active"] is False
    assert body["trial_remaining_seconds"] == 0
    assert body["hwid_short"]
    assert body["hwid"] == _TEST_FP
