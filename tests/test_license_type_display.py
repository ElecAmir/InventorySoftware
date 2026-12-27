"""Licence type display (v85 item 5): the type label must follow the real expiry.

Regression tests for the generator / vendor-GUI / backend / frontend
labelling bug: `generate_license.py --days 2` used to issue a payload with
`exp` = now+2d but `type` = "perpetual" (the --type default), the vendor GUI
never passed --type, and the status payload + Settings page trusted the raw
label. Activation itself was always correct (it derives perpetual from
`exp is None`); only the display lied.

Runs the REAL licensing path with the throwaway test keypair from
conftest.py (no bypass of any kind).
"""
import base64
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import licensing
import main
from conftest import _TEST_FP, _TEST_PRIVATE_SEED

ADMIN = ("admin", "admin123")
GEN = os.path.join(os.path.dirname(main.__file__), "..", "tools",
                   "licensing", "generate_license.py")


@pytest.fixture(autouse=True)
def _type_display_isolation():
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
def client(_type_display_isolation):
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


def _key_file(tmp_path):
    key_file = tmp_path / "test_type_key.txt"
    key_file.write_text(base64.b64encode(_TEST_PRIVATE_SEED).decode("ascii"))
    return key_file


def _run_generator(tmp_path, extra_args):
    """Run generate_license.py; return (proc, payload or None)."""
    req = licensing.make_request_code(_TEST_FP)
    proc = subprocess.run(
        [sys.executable, GEN, "--private-key", str(_key_file(tmp_path)),
         "--hwid", req, "--name", "Type Customer"] + extra_args,
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    code = next((ln.strip() for ln in proc.stdout.splitlines()
                 if ln.strip().startswith("LIC1")), "")
    assert code, proc.stdout
    ok, payload, reason = licensing.verify_license(
        code, _TEST_FP, datetime.utcnow())
    assert ok, reason
    return proc, code, payload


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


def _activate(c, headers, code):
    return c.post("/api/license/activate", auth=ADMIN, headers=headers,
                  json={"code": code})


# --- (a) generator: --type is derived from the expiry when not passed ---

def test_generate_days_without_type_is_time_limited(tmp_path):
    """The exact buggy invocation: --days 2 with no --type."""
    proc, _code, payload = _run_generator(tmp_path, ["--days", "2"])
    assert payload["type"] == "time-limited"
    assert payload["exp"] is not None
    exp = _iso(payload["exp"])
    assert timedelta(days=1, hours=23) < exp - datetime.utcnow() < timedelta(days=2, hours=1)
    assert "WARNING" not in proc.stderr


def test_generate_perpetual_without_type_is_perpetual(tmp_path):
    _proc, _code, payload = _run_generator(tmp_path, ["--perpetual"])
    assert payload["type"] == "perpetual"
    assert payload["exp"] is None


def test_generate_expiry_without_type_is_time_limited(tmp_path):
    future = (datetime.utcnow() + timedelta(days=30)).strftime("%Y-%m-%d")
    _proc, _code, payload = _run_generator(
        tmp_path, ["--expiry", future])
    assert payload["type"] == "time-limited"
    assert payload["exp"] is not None


def test_generate_explicit_type_time_limited_with_days(tmp_path):
    _proc, _code, payload = _run_generator(
        tmp_path, ["--type", "time-limited", "--days", "2"])
    assert payload["type"] == "time-limited"
    assert payload["exp"] is not None


def test_generate_explicit_type_contradicting_expiry_refused(tmp_path):
    """v3.5.2 (auditor B4): an explicit --type that contradicts the
    expiry is REFUSED (rc 2, no code), not warned-and-honoured. The
    old behaviour issued a code whose payload label lied (perpetual
    label + real expiry, and the reverse: time-limited label with no
    expiry) -- the display was saved by the v85 fix, but the payload
    bytes carried a false label."""
    req = licensing.make_request_code(_TEST_FP)
    for extra in (["--type", "perpetual", "--days", "2"],
                  ["--type", "time-limited", "--perpetual"]):
        proc = subprocess.run(
            [sys.executable, GEN, "--private-key", str(_key_file(tmp_path)),
             "--hwid", req, "--name", "Type Customer"] + extra,
            capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "LIC1" not in proc.stdout
        assert "contradicts" in proc.stderr


# --- (b) activation of a code issued by the exact buggy invocation ---

def test_activate_days_code_without_type_shows_time_limited(client, tmp_path):
    _proc, code, _payload = _run_generator(tmp_path, ["--days", "2"])
    headers = _login(client)
    r = _activate(client, headers, code)
    assert r.status_code == 200, r.text
    body = client.get("/api/license/status").json()
    assert body["licensed"] is True
    assert body["license"]["type"] == "time-limited"
    exp = _iso(body["license"]["expires_at"])
    assert exp is not None
    assert timedelta(days=1, hours=23) < exp - datetime.utcnow() < timedelta(days=2, hours=1)


def test_activate_perpetual_code_shows_perpetual(client, tmp_path):
    _proc, code, _payload = _run_generator(tmp_path, ["--perpetual"])
    headers = _login(client)
    r = _activate(client, headers, code)
    assert r.status_code == 200, r.text
    body = client.get("/api/license/status").json()
    assert body["licensed"] is True
    assert body["license"]["type"] == "perpetual"
    assert body["license"]["expires_at"] is None


# --- (c) an ALREADY-ISSUED bad code displays correctly without re-issue ---

def test_old_mislabelled_code_shows_time_limited(client):
    """A code built directly with type="perpetual" but a real exp (the
    label the old generator wrote) must display as time-limited after
    activation -- no re-issue needed."""
    now = datetime.utcnow()
    payload = {
        "v": 1,
        "kid": "inv-2026-12-a",
        "type": "perpetual",
        "name": "Old Bad Code",
        "feat": ["core"],
        "hwid": dict(_TEST_FP),
        "iat": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "exp": (now + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    code = licensing.build_license_code(payload, _TEST_PRIVATE_SEED)
    headers = _login(client)
    r = _activate(client, headers, code)
    assert r.status_code == 200, r.text
    body = client.get("/api/license/status").json()
    assert body["licensed"] is True
    assert body["license"]["type"] == "time-limited"
    assert _iso(body["license"]["expires_at"]) is not None
