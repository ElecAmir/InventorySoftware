"""Regression tests for the v88 licensing/tools fixes (worker d1).

Covers, one section per finding:
  D-M2  effective_now() NTP branch must respect the rollback floors
  D-M3  license_state.trial_last_seen is a rollback floor in effective_now
  D-M4  auto-server script accepts Python >= 3.10 (the app's floor)
  D-M6  installer CRC-checks the zip and extracts before wiping
  D-minor-1  generate_license counts only counted fingerprint components
  D-minor-2  generate_license refuses already-expired codes
  D-minor-3  reset tool probes ports 8000-8009 + the SYSTEM profile
  D-minor-4  server.bat :STOP survives an apostrophe in the install path
  D-minor-5  reset_password fails loudly when there is no admin row
  D-minor-6  vendor tools are excluded from the code-only release zip
  D-minor-7  installer sanitizes a directly-passed tag
  D-minor-8  installer stamp has microsecond resolution
  D-minor-9  vendor JSON log append is atomic + best-effort locked
  D-minor-10  installer has no dead nested-folder fallback
"""
import base64
import http.server
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import zipfile
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools",
                                "licensing"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools",
                                "update"))

import licensing  # noqa: E402
import installer  # noqa: E402
import vendor_tool  # noqa: E402
reset_for_testing = pytest.importorskip(
    "reset_for_testing",
    reason="vendor helper missing from this tree; restore it to run these tests")
from conftest import _TEST_FP, _TEST_PRIVATE_SEED  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
GENERATE = os.path.join(ROOT, "tools", "licensing", "generate_license.py")
RESET_SCRIPT = os.path.join(ROOT, "tools", "licensing",
                            "reset_for_testing.py")
RESET_PASSWORD = os.path.join(ROOT, "tools", "password",
                              "reset_password.py")
AUTO_SERVER_PS1 = os.path.join(ROOT, "tools", "auto-server",
                               "install-auto-server.ps1")
SERVER_BAT = os.path.join(ROOT, "server.bat")
BUILD_V88 = os.path.expanduser("~/workspace/build_v88_complete_zip.py")


@pytest.fixture()
def marker_root(tmp_path):
    prev_root = licensing._TEST_MARKER_ROOT
    licensing.set_test_marker_root(str(tmp_path))
    licensing._LAST_SEEN_WRITE_MONO = None
    yield tmp_path
    licensing.set_test_marker_root(prev_root)


def _key_file(tmp_path):
    key_file = tmp_path / "vendor_key.txt"
    key_file.write_text(base64.b64encode(_TEST_PRIVATE_SEED).decode("ascii"))
    return str(key_file)


def _gen(args, key_path):
    cmd = [sys.executable, GENERATE, "--private-key", key_path] + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


# =====================================================================
# D-M2 -- NTP branch must respect the rollback floors
# =====================================================================
def test_effective_now_ntp_branch_respects_marker_floor(marker_root):
    """A fresh NTP sync with a negative offset (clock was forward at
    sync time, then set back) must NOT drag effective_now 30 days into
    the past: the marker last_seen floor wins and the trial stays dead.
    This is the live D-M2 proof: trial resurrected until re-sync."""
    start = datetime.utcnow() - timedelta(hours=1)
    future_last = datetime.utcnow() + timedelta(hours=2)
    licensing.write_trial_marker(start, future_last)
    wall = datetime.utcnow()
    db = {"source": "ntp.time.ir", "synced_at": wall - timedelta(minutes=30),
          "clock_ok": True, "offset_seconds": -30 * 86400.0}
    eff = licensing.effective_now(db)
    assert eff >= future_last - timedelta(seconds=5), eff


def test_effective_now_ntp_negative_offset_never_goes_below_wall(marker_root):
    """Fresh NTP sync, negative offset, no markers at all: effective_now
    is the wall clock, not wall + offset."""
    wall = datetime.utcnow()
    db = {"source": "timeapi.io", "synced_at": wall - timedelta(minutes=10),
          "clock_ok": True, "offset_seconds": -30 * 86400.0}
    eff = licensing.effective_now(db)
    assert abs((eff - wall).total_seconds()) < 10, eff


# =====================================================================
# D-M3 -- license_state.trial_last_seen is a rollback floor
# =====================================================================
def test_effective_now_db_trial_last_seen_floor(marker_root):
    """No markers at all, but the DB row's trial_last_seen is in the
    future (the row is updated on every /api/ request): effective_now
    holds at that high-water mark instead of judging a full 24 h of
    trial at wall-10d. This is the live D-M3 proof."""
    future = datetime.utcnow() + timedelta(hours=3)
    db = {"trial_last_seen": future}
    eff = licensing.effective_now(db)
    assert eff >= future - timedelta(seconds=5), eff


def test_effective_now_db_trial_last_seen_beats_fresh_ntp(marker_root):
    """DB last_seen floor also wins over a fresh NTP sync with a
    negative offset."""
    future = datetime.utcnow() + timedelta(hours=3)
    wall = datetime.utcnow()
    db = {"source": "ntp.time.ir", "synced_at": wall - timedelta(minutes=30),
          "clock_ok": True, "offset_seconds": -30 * 86400.0,
          "trial_last_seen": future}
    eff = licensing.effective_now(db)
    assert eff >= future - timedelta(seconds=5), eff


def test_effective_now_db_trial_last_seen_string_form(marker_root):
    """The DB stores trial_last_seen as a 'YYYY-MM-DD HH:MM:SS.ffffff'
    string (SQLAlchemy DateTime); _parse_iso must read that too."""
    future = datetime.utcnow() + timedelta(hours=3)
    db = {"trial_last_seen": future.strftime("%Y-%m-%d %H:%M:%S.%f")}
    eff = licensing.effective_now(db)
    assert eff >= future - timedelta(seconds=5), eff


# =====================================================================
# D-M4 -- auto-server script aligns with the app's Python >= 3.10 floor
# =====================================================================
def test_install_auto_server_accepts_python_310():
    """Static check (the .ps1 runs on Windows only): the version probe
    must accept 3.10, the venv gate must be (3, 10) like
    tools/check_python.py, and the 'not found' message must say 3.10+."""
    with open(AUTO_SERVER_PS1, encoding="utf-8") as fh:
        ps1 = fh.read()
    assert "(3,11)" not in ps1
    assert "(3,10)" in ps1
    assert "3.11+" not in ps1
    assert "Python 3.10+" in ps1
    # The probe regex must accept minor 10 (and 4.x), not just 11+.
    assert "10|1[1-9]" in ps1
    assert "^[4-9]" in ps1
    # A 3.10 install folder is a candidate, so a 3.10-only machine is
    # found instead of failing with 'not found'.
    assert "Python310" in ps1


# =====================================================================
# D-M6 / D-minor-7 / D-minor-8 / D-minor-10 -- installer
# =====================================================================
def _installer_tree(tmp_path):
    root = tmp_path / "project"
    (root / "app" / "frontend").mkdir(parents=True)
    (root / "tools" / "update").mkdir(parents=True)
    (root / "app" / "main.py").write_text("OLD MAIN", encoding="utf-8")
    (root / "app" / "frontend" / "index.html").write_text(
        "OLD HTML", encoding="utf-8")
    (root / "app" / "version.json").write_text('{"version":"55.0.0"}',
                                               encoding="utf-8")
    shutil.copy2(os.path.join(ROOT, "tools", "update", "installer.py"),
                 root / "tools" / "update" / "installer.py")
    return root


def _good_release_zip(tmp_path, lic_text):
    zpath = tmp_path / "release.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("app/main.py", "NEW MAIN")
        zf.writestr("app/frontend/index.html", "NEW HTML")
        zf.writestr("app/licensing.py", lic_text)
    return zpath


def _corrupt_crc_zip(tmp_path, lic_text):
    """A zip that passes the old name-only check but fails CRC: the
    stored CRC-32 of app/main.py is patched to 0xFFFFFFFF in both the
    local header and the central directory."""
    zpath = tmp_path / "release-bad-crc.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("app/main.py", "NEW MAIN")
        zf.writestr("app/frontend/index.html", "NEW HTML")
        zf.writestr("app/licensing.py", lic_text)
    data = bytearray(zpath.read_bytes())
    name = b"app/main.py"
    pos = 0
    patched = 0
    while True:
        idx = data.find(name, pos)
        if idx < 0:
            break
        # First occurrence: local header (CRC 16 bytes before the name).
        # Later occurrences: central directory (CRC 30 bytes before).
        crc_at = idx - 16 if patched == 0 else idx - 30
        data[crc_at:crc_at + 4] = b"\xff\xff\xff\xff"
        patched += 1
        pos = idx + len(name)
    assert patched == 2, "expected local + central header, got %d" % patched
    zpath.write_bytes(bytes(data))
    return zpath


def test_installer_validate_zip_rejects_bad_crc(tmp_path):
    lic_text = open(os.path.join(ROOT, "app", "licensing.py"),
                    encoding="utf-8").read()
    zpath = _corrupt_crc_zip(tmp_path, lic_text)
    # Sanity: the corruption really is a CRC failure, not a bad zip.
    with zipfile.ZipFile(zpath) as zf:
        assert zf.testzip() == "app/main.py"
    with pytest.raises(SystemExit) as exc:
        installer.validate_zip(str(zpath))
    assert "CRC" in str(exc.value)


def test_installer_corrupt_zip_leaves_old_tree_intact(tmp_path):
    """D-M6 live proof, fixed: the old flow wiped 8 files, then the
    extract failed with Bad CRC-32 and main.py was MISSING. Now the
    installer refuses before touching anything."""
    root = _installer_tree(tmp_path)
    lic_text = open(os.path.join(ROOT, "app", "licensing.py"),
                    encoding="utf-8").read()
    zpath = _corrupt_crc_zip(tmp_path, lic_text)
    proc = subprocess.run(
        [sys.executable, str(root / "tools" / "update" / "installer.py"),
         str(zpath), "v56.0.0"],
        input="", text=True, capture_output=True, timeout=60)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "CRC" in proc.stdout + proc.stderr
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "OLD MAIN"
    assert (root / "app" / "frontend" / "index.html").read_text(
        encoding="utf-8") == "OLD HTML"
    assert not (root / "_update_backups").exists()


def test_installer_extracts_before_wiping(tmp_path):
    """The new order: extract (Step 3) then wipe (Step 4). A good zip
    still installs end to end."""
    root = _installer_tree(tmp_path)
    lic_text = open(os.path.join(ROOT, "app", "licensing.py"),
                    encoding="utf-8").read()
    zpath = _good_release_zip(tmp_path, lic_text)
    proc = subprocess.run(
        [sys.executable, str(root / "tools" / "update" / "installer.py"),
         str(zpath), "v56.0.0"],
        input="\n\n", text=True, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Step 3/5: extracting" in proc.stdout
    assert "Step 4/5: removing old source files" in proc.stdout
    assert proc.stdout.index("Step 3/5") < proc.stdout.index("Step 4/5")
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "NEW MAIN"


def test_installer_safe_tag_sanitizes_direct_invocation():
    """D-minor-7: a tag passed directly to installer.py must not escape
    the project root (prepare_update sanitizes, the installer did not)."""
    assert installer._safe_tag("../../evil") == ".._.._evil"
    assert "/" not in installer._safe_tag("../../evil")
    assert "\\" not in installer._safe_tag("..\\..\\evil")
    assert installer._safe_tag("v56.0.0") == "v56.0.0"
    assert installer._safe_tag("a b/c") == "a_b_c"
    assert len(installer._safe_tag("x" * 200)) == 80


def test_installer_stamp_has_microseconds():
    """D-minor-8: two runs in the same second must not share a backup
    dir (old stamp had 1-second resolution)."""
    assert re.fullmatch(r"\d{8}-\d{6}-\d{6}", installer.stamp())
    stamps = {installer.stamp() for _ in range(50)}
    assert len(stamps) > 1  # microseconds actually vary


def test_installer_validate_zip_requires_flat_layout(tmp_path):
    """D-minor-10: a zip with a top-level folder is not a release --
    validate_zip requires the flat names, so the nested-folder
    fallback in the installer was dead code."""
    zpath = tmp_path / "nested.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Inventory Project/app/main.py", "NEW MAIN")
        zf.writestr("Inventory Project/app/frontend/index.html", "NEW HTML")
        zf.writestr("Inventory Project/app/licensing.py", "x")
    with pytest.raises(SystemExit):
        installer.validate_zip(str(zpath))
    with open(os.path.join(ROOT, "tools", "update", "installer.py"),
              encoding="utf-8") as fh:
        src = fh.read()
    assert "at any folder level" not in src
    assert "candidates" not in src


# =====================================================================
# D-minor-1 -- generate_license counts only counted components
# =====================================================================
def test_parse_request_code_rejects_unknown_keys():
    """A REQ1 with junk keys must not parse: the generator used to
    count junk toward the >= 3 rule and issue a dead license."""
    fp = dict(_TEST_FP)
    fp["junk1"] = "a" * 64
    fp["junk2"] = "b" * 64
    with pytest.raises(ValueError):
        licensing.parse_request_code(licensing.make_request_code(fp))
    # 'mac' is diagnostics-only and stays allowed.
    fp2 = dict(_TEST_FP)
    fp2["mac"] = "c" * 64
    assert licensing.parse_request_code(
        licensing.make_request_code(fp2)) == fp2


def test_generate_license_rejects_junk_fingerprint(tmp_path):
    """1 real component + 2 junk keys: must refuse (rc 2), not issue
    a license that verifies as wrong_machine forever."""
    key_path = _key_file(tmp_path)
    thin_junk = {"machineguid": "a" * 64, "junk1": "b" * 64,
                 "junk2": "c" * 64}
    proc = _gen(["--hwid", json.dumps(thin_junk), "--perpetual"],
                key_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "LIC1" not in proc.stdout
    # A real 3-component fingerprint still issues.
    real3 = {"machineguid": "a" * 64, "sysuuid": "b" * 64,
             "board": "c" * 64}
    proc = _gen(["--hwid", json.dumps(real3), "--perpetual"], key_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    code = proc.stdout.strip().splitlines()[0]
    assert code.startswith("LIC1")


def test_generate_license_junk_req1_refused(tmp_path):
    key_path = _key_file(tmp_path)
    fp = {"machineguid": "a" * 64, "junk1": "b" * 64, "junk2": "c" * 64}
    req = licensing.make_request_code(fp)
    proc = _gen(["--hwid", req, "--perpetual"], key_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr


# =====================================================================
# D-minor-2 -- generate_license refuses already-expired codes
# =====================================================================
def test_generate_license_refuses_expired_codes(tmp_path):
    key_path = _key_file(tmp_path)
    fp_json = json.dumps(_TEST_FP)
    for args in (["--days", "0"], ["--days", "-5"],
                 ["--expiry", "2020-01-01"]):
        proc = _gen(["--hwid", fp_json] + args, key_path)
        assert proc.returncode == 2, (args, proc.stdout + proc.stderr)
        assert "LIC1" not in proc.stdout
    # Positive durations still issue.
    proc = _gen(["--hwid", fp_json, "--days", "30"], key_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().splitlines()[0].startswith("LIC1")
    future = (datetime.utcnow() + timedelta(days=365)).strftime("%Y-%m-%d")
    proc = _gen(["--hwid", fp_json, "--expiry", future], key_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# =====================================================================
# D-minor-3 -- reset tool probes 8000-8009 + the SYSTEM profile
# =====================================================================
def test_reset_ports_to_check_covers_fallback_range():
    assert reset_for_testing._server_ports_to_check(8000) == list(
        range(8000, 8010))
    ports = reset_for_testing._server_ports_to_check(8123)
    assert list(range(8000, 8010)) == ports[:10]
    assert 8123 in ports


def test_reset_system_profile_paths():
    trial, lic = reset_for_testing._system_profile_paths()
    assert trial.endswith("trial.dat")
    assert lic.endswith("license.dat")
    assert "systemprofile" in trial
    assert "InventoryProject" in trial


def test_reset_system_helpers_skip_off_windows():
    if sys.platform.startswith("win"):
        pytest.skip("Windows-only behaviour differs")
    assert reset_for_testing._remove_system_trial_marker() == "skipped"
    assert reset_for_testing._write_system_trial_marker("x") == "skipped"
    assert reset_for_testing._delete_system_registry_value() == "skipped"
    assert reset_for_testing._set_system_registry_value("x") == "skipped"


def _free_port_in_range():
    for port in range(8000, 8010):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.close()
            return port
        except OSError:
            sock.close()
    return None


def test_reset_detects_server_on_fallback_port(tmp_path):
    """A server on 8001 (not --port 8000) must be detected: the old
    tool probed one port only and the reset ran while the server was
    live."""
    port = _free_port_in_range()
    if port is None:
        pytest.skip("no free port in 8000-8009")
    server = http.server.HTTPServer(("127.0.0.1", port),
                                    http.server.SimpleHTTPRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        running = reset_for_testing._running_server_ports(8000)
        assert port in running
    finally:
        server.shutdown()
        server.server_close()


def test_reset_refuses_when_server_on_8001(tmp_path):
    """End to end: the reset script refuses (rc 2) with a live server
    on a fallback port, and the DB + markers are untouched."""
    port = _free_port_in_range()
    if port is None:
        pytest.skip("no free port in 8000-8009")
    db_path = tmp_path / "inventory.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE license_state (id INTEGER PRIMARY KEY, "
        "license_code TEXT NOT NULL DEFAULT '', "
        "payload_json TEXT NOT NULL DEFAULT '', activated_at DATETIME, "
        "activated_by VARCHAR NOT NULL DEFAULT '', "
        "hwid_hash VARCHAR NOT NULL DEFAULT '', "
        "trial_started_at DATETIME, trial_last_seen DATETIME, "
        "stacked_expires_at DATETIME)")
    conn.execute("INSERT INTO license_state (id, license_code) "
                 "VALUES (1, 'LIC1-test')")
    conn.commit()
    conn.close()
    marker_root = tmp_path / "markers"
    server = http.server.HTTPServer(("127.0.0.1", port),
                                    http.server.SimpleHTTPRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        proc = subprocess.run(
            [sys.executable, RESET_SCRIPT, "--db", str(db_path),
             "--marker-root", str(marker_root), "--port", "8000"],
            capture_output=True, text=True, timeout=60)
    finally:
        server.shutdown()
        server.server_close()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert str(port) in proc.stdout
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT license_code FROM license_state "
                       "WHERE id = 1").fetchone()
    conn.close()
    assert row == ("LIC1-test",)


# =====================================================================
# D-minor-4 -- server.bat :STOP apostrophe escaping
# =====================================================================
def test_server_bat_stop_escapes_apostrophe():
    """Static check (batch runs on Windows only): :STOP builds the
    install path into a single-quoted PowerShell string, so an
    apostrophe (C:\\Users\\O'Brien\\...) must be doubled first."""
    with open(SERVER_BAT, encoding="utf-8") as fh:
        bat = fh.read()
    assert "ROOTQ:'=''" in bat
    assert "'%ROOTQ%'.TrimEnd" in bat
    assert "'%~dp0'.TrimEnd" not in bat


# =====================================================================
# D-minor-5 -- reset_password fails loudly with no admin row
# =====================================================================
def _password_tree(tmp_path, with_admin):
    proj = tmp_path / "proj"
    (proj / "app").mkdir(parents=True)
    (proj / "tools" / "password").mkdir(parents=True)
    shutil.copy2(RESET_PASSWORD, proj / "tools" / "password"
                 / "reset_password.py")
    conn = sqlite3.connect(proj / "app" / "inventory.db")
    conn.execute("CREATE TABLE users (username TEXT PRIMARY KEY, "
                 "hashed_password TEXT)")
    conn.execute("CREATE TABLE history (timestamp TEXT, user TEXT, "
                 "action_type TEXT, item_id INTEGER, details TEXT)")
    conn.execute("CREATE TABLE server_time (id INTEGER PRIMARY KEY, "
                 "offset_seconds REAL)")
    conn.execute("INSERT INTO server_time VALUES (1, 0.0)")
    if with_admin:
        conn.execute("INSERT INTO users VALUES ('admin', 'old-hash')")
    conn.commit()
    conn.close()
    return proj


def test_reset_password_fails_without_admin_row(tmp_path):
    proj = _password_tree(tmp_path, with_admin=False)
    proc = subprocess.run(
        [sys.executable, str(proj / "tools" / "password"
                             / "reset_password.py")],
        input="newpass\nnewpass\n", text=True,
        capture_output=True, timeout=60)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "NOT reset" in proc.stdout
    assert "Successfully reset" not in proc.stdout
    conn = sqlite3.connect(proj / "app" / "inventory.db")
    assert conn.execute("SELECT COUNT(*) FROM history").fetchone() == (0,)
    conn.close()


def test_reset_password_succeeds_with_admin_row(tmp_path):
    proj = _password_tree(tmp_path, with_admin=True)
    proc = subprocess.run(
        [sys.executable, str(proj / "tools" / "password"
                             / "reset_password.py")],
        input="newpass\nnewpass\n", text=True,
        capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Successfully reset admin password." in proc.stdout
    conn = sqlite3.connect(proj / "app" / "inventory.db")
    row = conn.execute("SELECT hashed_password FROM users "
                       "WHERE username = 'admin'").fetchone()
    assert row and row[0] != "old-hash"
    assert conn.execute("SELECT COUNT(*) FROM history").fetchone() == (1,)
    conn.close()


# =====================================================================
# D-minor-6 -- vendor tools excluded from the code-only release zip
# =====================================================================
def test_codeonly_builder_excludes_vendor_tools():
    """The code-only zip is built by build_v88_complete_zip.py from the
    same file list as the complete zip; the vendor tools (only
    show_hwid.py is customer-facing) must be excluded there, while the
    complete zip keeps them."""
    assert os.path.isfile(BUILD_V88), "build script not found: %s" % BUILD_V88
    with open(BUILD_V88, encoding="utf-8") as fh:
        content = fh.read()
    match = re.search(r"CODEONLY_EXCLUDE_PATHS\s*=\s*\{([^}]*)\}",
                      content, re.DOTALL)
    assert match is not None, "CODEONLY_EXCLUDE_PATHS not found"
    excluded = match.group(1)
    for tool in ("tools/licensing/vendor_tool.py",
                 "tools/licensing/generate_license.py",
                 "tools/licensing/keygen.py",
                 "tools/licensing/make_license.bat",
                 # v88: the vendor tool's own test is excluded too -- it tests
                 # a tool that is not in the code-only zip.
                 "tests/test_vendor_tool.py"):
        assert tool in excluded, tool
    assert "tools/licensing/show_hwid.py" not in excluded
    # The code-only list comprehension must actually apply the set.
    lines = content.splitlines()
    start = next(i for i, ln in enumerate(lines)
                 if ln.strip().startswith("codeonly = ["))
    window = "\n".join(lines[start:start + 3])
    assert "CODEONLY_EXCLUDE_PATHS" in window


# =====================================================================
# D-minor-9 -- vendor JSON log append is atomic + locked
# =====================================================================
def test_vendor_append_record_concurrent_no_loss(tmp_path):
    """8 threads x 10 appends: every record survives (the old
    read-append-rewrite could lose records), with no lock/tmp files
    left behind."""
    log = tmp_path / "issued_licenses.json"

    def worker(n):
        for i in range(10):
            vendor_tool.append_record(str(log), "T%d" % n,
                                      "hw%02d" % i, "LIC1-%d-%d" % (n, i))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with open(log, encoding="utf-8") as fh:
        records = json.load(fh)
    assert len(records) == 80, len(records)
    codes = {r["code"] for r in records}
    assert len(codes) == 80
    leftovers = [p.name for p in tmp_path.iterdir()
                 if p.name.endswith(".lock") or ".tmp" in p.name]
    assert leftovers == [], leftovers
