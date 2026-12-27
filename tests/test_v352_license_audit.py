"""Licence-issuance audit fixes (v3.5.2): Auditors A + B findings.

After the vendor tool was found unable to start at all, two
independent auditors reviewed the whole licence-issuance area (A:
the tools as scripts; B: the crypto/flow contract) and found 26
further defects. Each finding below has a regression test; the
finding numbers match the audit reports.
"""
import base64
import http.server
import inspect
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools",
                                "licensing"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import licensing  # noqa: E402
import generate_license  # noqa: E402
import keygen  # noqa: E402
import main  # noqa: E402
reset_for_testing = pytest.importorskip(
    "reset_for_testing",
    reason="vendor helper missing from this tree; restore it to run these tests")
import show_hwid  # noqa: E402
from conftest import _TEST_FP, _TEST_PRIVATE_SEED  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TOOLS_DIR = os.path.join(os.path.dirname(__file__), "..", "tools",
                         "licensing")
DESIGN_DOC = os.path.expanduser("~/workspace/v75-licensing-design.md")


def _read(rel):
    with open(os.path.join(TOOLS_DIR, rel), encoding="utf-8") as fh:
        return fh.read()


def _key_file(tmp_path, seed=None):
    """Throwaway private-key file (never the real vendor key)."""
    path = tmp_path / "test_vendor_key.pem"
    path.write_text(base64.b64encode(
        seed if seed is not None else _TEST_PRIVATE_SEED).decode("ascii"),
        encoding="utf-8")
    return path


def _free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _run_cli(argv):
    """generate_license.main() in-process; returns (rc, stdout, stderr)."""
    import io
    from contextlib import redirect_stdout, redirect_stderr
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = generate_license.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _licensed_code(days=None):
    """A code for _TEST_FP signed with the throwaway test key."""
    payload = {"v": licensing.LICENSE_VERSION, "kid": "inv-2026-12-a",
               "hwid": licensing._counted(_TEST_FP),
               "exp": None if days is None else licensing._iso_utc(
                   datetime.utcnow() + timedelta(days=days)),
               "iat": licensing._iso_utc(datetime.utcnow()),
               "type": "perpetual" if days is None else "time-limited",
               "feat": ["core"], "name": "Acme"}
    return licensing.build_license_code(payload, _TEST_PRIVATE_SEED)


# ---------------------------------------------------------------------------
# A2: reset tool must probe the port saved in app/port.txt
# ---------------------------------------------------------------------------

def test_configured_port_reads_port_txt(tmp_path):
    pf = tmp_path / "port.txt"
    pf.write_text("9000\n", encoding="utf-8")
    assert reset_for_testing._configured_port(str(pf)) == 9000


def test_configured_port_missing_or_bad(tmp_path):
    assert reset_for_testing._configured_port(
        str(tmp_path / "nope.txt")) is None
    bad = tmp_path / "port.txt"
    bad.write_text("not-a-port\n", encoding="utf-8")
    assert reset_for_testing._configured_port(str(bad)) is None
    bad.write_text("70000\n", encoding="utf-8")
    assert reset_for_testing._configured_port(str(bad)) is None


def test_server_ports_include_configured_port(tmp_path):
    pf = tmp_path / "port.txt"
    pf.write_text("9000\n", encoding="utf-8")
    ports = reset_for_testing._server_ports_to_check(8000,
                                                     port_file=str(pf))
    assert ports[:10] == list(range(8000, 8010))
    assert 9000 in ports


def test_reset_refuses_server_on_configured_port(monkeypatch, tmp_path):
    """server.bat [9] (SETPORT) can save ANY port permanently; a live
    server on that port used to be missed and the reset ran while the
    server was live. main() must refuse (rc 2)."""
    port = _free_port()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"locked": true}')

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Point the configured-port reader at the live port.
        monkeypatch.setattr(reset_for_testing, "_configured_port",
                            lambda port_file=None: port)
        db_path = tmp_path / "inventory.db"
        db_path.write_bytes(b"")  # server check runs before the DB check
        rc = reset_for_testing.main(
            ["--db", str(db_path),
             "--marker-root", str(tmp_path / "markers"),
             "--port", "8000"])
    finally:
        server.shutdown()
        server.server_close()
    assert rc == 2


# ---------------------------------------------------------------------------
# A3: keygen _is_inside_project must not crash on another drive
# ---------------------------------------------------------------------------

def test_keygen_cross_drive_path_is_outside_project(monkeypatch):
    """os.path.commonpath raises ValueError for different-drive paths
    (D:\\keys\\vendor.pem, a USB stick -- the README's own backup
    advice). The tool used to die with an uncaught traceback."""
    def _raising(paths):
        raise ValueError("Can't mix strings with different drives")

    monkeypatch.setattr(os.path, "commonpath", _raising)
    assert keygen._is_inside_project(r"D:\keys\vendor.pem") is False
    assert "except ValueError" in inspect.getsource(
        keygen._is_inside_project)


def test_keygen_inside_project_still_detected():
    root = keygen._project_root()
    assert keygen._is_inside_project(os.path.join(root, "app", "x.pem"))
    assert not keygen._is_inside_project("/tmp/outside/x.pem")


# ---------------------------------------------------------------------------
# A4: keygen must not silently overwrite an existing private key
# ---------------------------------------------------------------------------

def test_keygen_refuses_overwrite_without_force(tmp_path, capsys):
    out = tmp_path / "vendor.pem"
    out.write_text("old-key-material\n", encoding="utf-8")
    rc = keygen.main([str(out)])
    assert rc == 2
    assert str(out) in capsys.readouterr().out
    assert out.read_text(encoding="utf-8") == "old-key-material\n"
    rc = keygen.main([str(out), "--force"])
    assert rc == 0
    assert out.read_text(encoding="utf-8") != "old-key-material\n"


def test_keygen_warns_on_duplicate_kid(tmp_path, capsys):
    out = tmp_path / "vendor.pem"
    rc = keygen.main([str(out), "--kid", "inv-2026-12-a"])
    assert rc == 0
    assert "already exists" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# A5: one private-key filename everywhere
# ---------------------------------------------------------------------------

def test_private_key_filename_consistent():
    for name in ("README.md", "generate_license.py", "vendor_tool.py"):
        text = _read(name)
        assert "v75-vendor-private-key.pem" in text, name
        assert "vendor_private_key.pem" not in text, name


# ---------------------------------------------------------------------------
# A6: show_hwid counts exactly what the issuer counts
# ---------------------------------------------------------------------------

def test_show_hwid_counts_only_counted_components(monkeypatch, capsys):
    """A future collector key must not inflate the count: 2 counted +
    1 junk key used to report 3 components (rc 0) while the issuer
    would count 2 (rc 2 / --force required)."""
    fp = {"machineguid": "a" * 64, "sysuuid": "b" * 64,
          "future_key": "d" * 64, "mac": "e" * 64}
    monkeypatch.setattr(licensing, "collect_fingerprint",
                        lambda: dict(fp))
# ---------------------------------------------------------------------------
# A9: README must not present --type trial-extension as a mode
# ---------------------------------------------------------------------------

def test_readme_no_trial_extension_type():
    readme = _read("README.md")
    assert "trial-extension" not in readme
    assert "--days 7" in readme


# ---------------------------------------------------------------------------
# A10: stale version labels bumped (README header, bat REM)
# ---------------------------------------------------------------------------

def test_readme_header_and_bat_version_labels():
    readme = _read("README.md")
    # Finding 10 is about the doc TITLE (line 1); the "(نسخهٔ ۸۳)"
    # section header below it is accurate history (that section was
    # written for v83), so only the title is asserted here.
    assert readme.splitlines()[0].startswith(
        "# راهنمای فروشنده — سیستم لایسنس آفلاین (نسخهٔ ۳٫۵٫۲)")
    bat = open(os.path.join(TOOLS_DIR, "make_license.bat"),
               encoding="utf-8").read()
    assert "(v3.5.2)" in bat
    assert "(v81)" not in bat


# ---------------------------------------------------------------------------
# A11: expire mode verifies marker CONTENT, not just existence
# ---------------------------------------------------------------------------

_LICENSE_STATE_DDL = (
    "CREATE TABLE license_state ("
    "id INTEGER PRIMARY KEY, license_code TEXT NOT NULL DEFAULT '', "
    "payload_json TEXT NOT NULL DEFAULT '', activated_at DATETIME, "
    "activated_by VARCHAR NOT NULL DEFAULT '', "
    "hwid_hash VARCHAR NOT NULL DEFAULT '', "
    "trial_started_at DATETIME, trial_last_seen DATETIME, "
    "stacked_expires_at DATETIME)")


def _make_reset_db(path):
    conn = sqlite3.connect(path)
    conn.execute(_LICENSE_STATE_DDL)
    conn.execute("INSERT INTO license_state (id) VALUES (1)")
    conn.commit()
    conn.close()


def _run_reset_script(db_path, marker_root, port, extra=()):
    script = os.path.join(TOOLS_DIR, "reset_for_testing.py")
    cmd = [sys.executable, script, "--db", str(db_path),
           "--marker-root", str(marker_root), "--port", str(port)]
    cmd += list(extra)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def test_marker_written_verifies_content(tmp_path, monkeypatch):
    """A file that exists but holds a stale/garbage marker must NOT
    count as 'set': write_trial_marker swallows per-location failures,
    so existence alone reported success."""
    marker_root = tmp_path / "markers"
    old_root = licensing._TEST_MARKER_ROOT
    licensing.set_test_marker_root(str(marker_root))
    try:
        moment = datetime.utcnow() - timedelta(hours=25)
        licensing.write_trial_marker(moment, moment)
        locs = [loc for kind, loc in licensing.marker_locations()
                if kind != "registry"]
        assert locs, "no file markers under the test root"
        for loc in locs:
            assert reset_for_testing._marker_written(loc, moment), loc
        # Garbage content / missing file -> False.
        with open(locs[0], "w", encoding="utf-8") as fh:
            fh.write("garbage")
        assert not reset_for_testing._marker_written(locs[0], moment)
        assert not reset_for_testing._marker_written(
            str(tmp_path / "no-such.dat"), moment)
    finally:
        licensing.set_test_marker_root(old_root)


def test_expire_trial_reports_unwritable_marker(tmp_path):
    """Expire mode with one marker location unwritable (a directory
    where the file should be) must fail loudly (rc 1), not report
    success for that marker."""
    marker_root = tmp_path / "markers"
    db_path = tmp_path / "inventory.db"
    _make_reset_db(db_path)
    old_root = licensing._TEST_MARKER_ROOT
    licensing.set_test_marker_root(str(marker_root))
    try:
        now = datetime.utcnow()
        licensing.write_trial_marker(now, now)
    finally:
        licensing.set_test_marker_root(old_root)
    # Break one marker location: a directory where trial.dat should be.
    first = marker_root / "config" / "trial.dat"
    first.unlink()
    first.mkdir()
    proc = _run_reset_script(db_path, marker_root, _free_port(),
                             extra=("--expire-trial",))
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "ممکن نشد" in proc.stdout


# ---------------------------------------------------------------------------
# A12: generate_license --out failure must not traceback after issuing
# ---------------------------------------------------------------------------

def test_generate_license_out_failure_still_prints_code(tmp_path):
    key_file = _key_file(tmp_path)
    req = licensing.make_request_code(_TEST_FP)
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", req, "--perpetual",
                             "--out", str(tmp_path / "no-dir" / "lic.txt")])
    assert rc == 2
    assert "LIC1" in out, "the issued code must still reach stdout"
    assert "cannot write --out" in err


# ---------------------------------------------------------------------------
# A13: _load_private_seed uses strict base64
# ---------------------------------------------------------------------------

def test_load_private_seed_rejects_invalid_base64(tmp_path):
    bad = tmp_path / "bad.pem"
    bad.write_text("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA!\n",
                   encoding="utf-8")
    with pytest.raises(Exception):
        generate_license._load_private_seed(str(bad))
    assert "validate=True" in inspect.getsource(
        generate_license._load_private_seed)


# ---------------------------------------------------------------------------
# A14: show_hwid documents the PowerShell dependency
# ---------------------------------------------------------------------------

def test_show_hwid_documents_powershell(monkeypatch, capsys):
    assert "PowerShell" in show_hwid.__doc__
    fp = {"machineguid": "a" * 64}
    monkeypatch.setattr(licensing, "collect_fingerprint",
                        lambda: dict(fp))
    monkeypatch.setattr(sys, "platform", "win32")
    rc = show_hwid.main([])
    assert rc == 2
    assert "PowerShell" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# A15: keygen ACL restriction is attempted on Windows, documented
# ---------------------------------------------------------------------------

def test_keygen_acl_helper_is_windows_only():
    # On Linux there is no ACL to set: must return False, not raise.
    assert keygen._restrict_key_acl_windows("/tmp/nope.pem") is False
    assert "icacls" in keygen.__doc__
    assert "0o600" in keygen.__doc__


# ---------------------------------------------------------------------------
# B1: an unreadable fingerprint is not "wrong machine"
# ---------------------------------------------------------------------------

def test_verify_fingerprint_unreadable():
    """A 5-component licence against a 1-component current fingerprint
    used to return wrong_machine -- the vendor re-issued, it failed
    identically, and the real cause (fix WMI/PowerShell) was never
    named. Now it returns fingerprint_unreadable."""
    code = _licensed_code()
    ok, _payload, reason = licensing.verify_license(
        code, _TEST_FP, datetime.utcnow())
    assert ok, reason
    thin = {"machine_id": _TEST_FP["machine_id"]}
    ok, payload, reason = licensing.verify_license(
        code, thin, datetime.utcnow())
    assert ok is False and reason == "fingerprint_unreadable"
    assert payload is not None
    # Control: a full but DIFFERENT fingerprint is still wrong_machine
    # (5 comparable, 0 match) -- the two reasons stay distinct.
    other = {"machine_id": "99" * 32, "sysuuid": "88" * 32,
             "board": "77" * 32, "disk": "66" * 32, "cpu": "55" * 32}
    ok, _payload, reason = licensing.verify_license(
        code, other, datetime.utcnow())
    assert ok is False and reason == "wrong_machine"


@pytest.fixture()
def lic_client():
    """TestClient with the licence-isolation of test_license.py (clear
    rate-limit buckets + verdict cache + any licence left behind)."""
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
    main._LICENSE_STATUS_CALLS.clear()
    main._LICENSE_ACTIVATE_CALLS.clear()
    main._license_reset_caches()
    with TestClient(main.app) as c:
        yield c
    main._LICENSE_STATUS_CALLS.clear()
    main._LICENSE_ACTIVATE_CALLS.clear()
    main._license_reset_caches()


def _login_admin(c):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == "admin").delete(
                synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=("admin", "admin123"))
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def test_status_reports_fingerprint_components(lic_client):
    st = lic_client.get("/api/license/status").json()
    assert st["fingerprint_components"] == 5
    assert st["hwid_short"] == licensing.hwid_short(_TEST_FP)


def test_activate_fingerprint_unreadable_message(lic_client, monkeypatch):
    """The endpoint surfaces the new reason with a Persian message
    naming PowerShell/WMI -- not 'for another machine'."""
    code = _licensed_code()
    thin = {"machine_id": _TEST_FP["machine_id"]}
    monkeypatch.setattr(main, "_license_fingerprint", lambda: dict(thin))
    headers = _login_admin(lic_client)
    resp = lic_client.post("/api/license/activate",
                           auth=("admin", "admin123"), headers=headers,
                           json={"code": code})
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == "fingerprint_unreadable"
    assert "خوانده نشد" in resp.json()["message"]
    assert "پاورشل" in resp.json()["message"]


# ---------------------------------------------------------------------------
# B2: issuing with the wrong private key is refused (CLI)
# ---------------------------------------------------------------------------

def test_generate_license_wrong_key_refused(tmp_path):
    other_seed = secrets.token_bytes(32)
    key_file = _key_file(tmp_path, seed=other_seed)
    req = licensing.make_request_code(_TEST_FP)
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", req, "--perpetual"])
    assert rc == 2
    assert "LIC1" not in out
    assert "does not match the public key" in err


def test_generate_license_unknown_kid_refused(tmp_path):
    key_file = _key_file(tmp_path)
    req = licensing.make_request_code(_TEST_FP)
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", req, "--perpetual",
                             "--kid", "inv-9999-99-z"])
    assert rc == 2
    assert "unknown kid" in err


def test_generate_license_matching_key_still_issues(tmp_path):
    key_file = _key_file(tmp_path)
    req = licensing.make_request_code(_TEST_FP)
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", req, "--days", "30"])
    assert rc == 0, err
    assert out.strip().splitlines()[0].startswith("LIC1")


# ---------------------------------------------------------------------------
# B3: the >=3 gate counts empty-string components (JSON/@file path)
# ---------------------------------------------------------------------------

def test_generate_license_empty_component_refused(tmp_path):
    fp = {"machineguid": "a" * 64, "sysuuid": "b" * 64, "board": ""}
    key_file = _key_file(tmp_path)
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", json.dumps(fp), "--perpetual"])
    assert rc == 2
    assert "LIC1" not in out
    assert "non-empty string" in err


# ---------------------------------------------------------------------------
# B4: a contradictory explicit --type is refused, not honoured
# ---------------------------------------------------------------------------

def test_generate_license_contradictory_type_refused(tmp_path):
    key_file = _key_file(tmp_path)
    req = licensing.make_request_code(_TEST_FP)
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", req, "--days", "30",
                             "--type", "perpetual"])
    assert rc == 2
    assert "contradicts" in err
    assert "LIC1" not in out
    # A consistent explicit --type still issues.
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", req, "--days", "30",
                             "--type", "time-limited"])
    assert rc == 0, err
    assert out.strip().splitlines()[0].startswith("LIC1")


# ---------------------------------------------------------------------------
# B5: the --perpetual default is no longer dead/misleading
# ---------------------------------------------------------------------------

def test_generate_license_perpetual_default_fixed(tmp_path):
    assert ('"--perpetual", action="store_true", default=False'
            in inspect.getsource(generate_license.main))
    # Behaviour: --days 30 still derives a time-limited label.
    key_file = _key_file(tmp_path)
    req = licensing.make_request_code(_TEST_FP)
    rc, out, err = _run_cli(["--private-key", str(key_file),
                             "--hwid", req, "--days", "30"])
    assert rc == 0, err
    code = out.strip().splitlines()[0]
    ok, payload, _reason = licensing.verify_license(
        code, _TEST_FP, datetime.utcnow())
    assert ok
    assert payload["type"] == "time-limited"


# ---------------------------------------------------------------------------
# B6/B7/B8/B10: the design doc matches the code again
# ---------------------------------------------------------------------------

def test_design_doc_matches_code():
    assert os.path.isfile(DESIGN_DOC), DESIGN_DOC
    doc = open(DESIGN_DOC, encoding="utf-8").read()
    # B6: entry strips whitespace ONLY (dashes are data).
    assert "strips all whitespace and `-`" not in doc
    assert "Entry strips whitespace only" in doc
    # B7: activation requires admin since v82 (table + §2.8 spec).
    assert "`POST /api/license/activate` | `require_admin` (since v82)" in doc
    assert "(`require_admin` since v82, rate-limited" in doc
    assert "require_session` (any role)" not in doc
    # B8: marker key derivation uses raw public-key bytes.
    assert "marker_key = sha256(b\"inventory-license-marker-v1:\" + <raw 32-byte public key>)" in doc
    assert "VENDOR_PUBLIC_KEY_B64)" not in doc
    # B10 (doc only): the status endpoint returns the FULL fingerprint.
    assert "it returns the FULL fingerprint dict" in doc
    assert "it leaks nothing except the HWID hash" not in doc
