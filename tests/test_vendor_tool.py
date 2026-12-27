"""Vendor GUI tool (v82): non-GUI logic tests.

The Tkinter window itself cannot be click-tested headless here; these
tests drive the logic the GUI reuses (command building, the generator
subprocess path, the issued-licenses logs) and guard the runtime log file
against shipping in the release zip.
"""
import base64
import json
import os
import subprocess
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools",
                                "licensing"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import licensing  # noqa: E402
import vendor_tool  # noqa: E402
from conftest import _TEST_FP, _TEST_PRIVATE_SEED  # noqa: E402


def test_vendor_tool_build_command_perpetual():
    cmd = vendor_tool.build_command(sys.executable, "C:\\private\\key.pem",
                                    "REQ1.abc", "Acme", None)
    assert cmd[0] == sys.executable
    assert cmd[1] == vendor_tool.GENERATOR
    assert "--perpetual" in cmd
    assert "--type" in cmd and "perpetual" in cmd
    assert "--days" not in cmd
    assert "REQ1.abc" in cmd


def test_vendor_tool_build_command_days():
    cmd = vendor_tool.build_command(sys.executable, "k", "REQ1.abc",
                                    "Acme", 365)
    assert "--days" in cmd and "365" in cmd
    assert "--type" in cmd and "time-limited" in cmd
    assert "--perpetual" not in cmd


def test_vendor_tool_run_generate_uses_real_cli(tmp_path):
    """The GUI path runs the tested generate_license.py CLI and the
    issued code verifies for the requesting machine."""
    key_file = tmp_path / "test_vendor_key.txt"
    key_file.write_text(base64.b64encode(_TEST_PRIVATE_SEED).decode("ascii"))
    req = licensing.make_request_code(_TEST_FP)
    ok, code = vendor_tool.run_generate(sys.executable, str(key_file),
                                        req, "Acme", None)
    assert ok, code
    assert code.startswith("LIC1")
    ok2, payload, reason = licensing.verify_license(
        code, _TEST_FP, datetime.utcnow())
    assert ok2, reason
    assert payload["name"] == "Acme"


def test_vendor_tool_run_generate_bad_code_reports_error(tmp_path):
    ok, err = vendor_tool.run_generate(sys.executable,
                                       str(tmp_path / "missing.pem"),
                                       "REQ1.abc", "Acme", None)
    assert not ok
    assert err


def test_vendor_tool_request_hwid_short():
    assert vendor_tool.request_hwid_short(
        licensing.make_request_code(_TEST_FP)) == licensing.hwid_short(_TEST_FP)
    assert vendor_tool.request_hwid_short("garbage") == ""


def test_vendor_tool_append_record_round_trip(tmp_path):
    log = tmp_path / "issued.json"
    vendor_tool.append_record(str(log), "Acme", "0123abcd4567ef90", "LIC1-xxxx")
    rows = json.loads(log.read_text(encoding="utf-8"))
    assert len(rows) == 1
    assert rows[0]["name"] == "Acme"
    assert rows[0]["hwid_short"] == "0123abcd4567ef90"
    assert rows[0]["code"] == "LIC1-xxxx"
    assert rows[0]["date"]
    vendor_tool.append_record(str(log), "Beta", "aaaa", "LIC1-yyyy")
    assert len(json.loads(log.read_text(encoding="utf-8"))) == 2


def test_vendor_tool_log_not_in_working_copy():
    """issued_licenses.json is created at runtime on the vendor's machine;
    it must live OUTSIDE the working copy (and never ship in the zip)."""
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    log = os.path.abspath(vendor_tool.ISSUED_LOG)
    assert not log.startswith(root + os.sep), (
        "ISSUED_LOG must live outside the working copy: %s" % log)
    assert not os.path.isfile(os.path.join(
        root, "tools", "licensing", "issued_licenses.json"))


def test_vendor_tool_launcher_bat_exists():
    bat = os.path.join(os.path.dirname(__file__), "..", "tools",
                       "licensing", "make_license.bat")
    with open(bat, encoding="utf-8-sig") as fh:
        text = fh.read()
    assert "vendor_tool.py" in text
    assert "venv" in text and "py -3" in text


# ---------------------------------------------------------------------------
# v82: per-license .txt record next to the private key
# ---------------------------------------------------------------------------

def _make_key_dir(tmp_path):
    """Throwaway keypair in a temp dir (never the real vendor key)."""
    key_dir = tmp_path / "keys"
    key_dir.mkdir()
    key_file = key_dir / "vendor_private_key.pem"
    key_file.write_text(base64.b64encode(_TEST_PRIVATE_SEED).decode("ascii"))
    return key_dir, key_file


def _issued_code(tmp_path, name="Acme", days=None):
    _key_dir, key_file = _make_key_dir(tmp_path)
    req = licensing.make_request_code(_TEST_FP)
    ok, code = vendor_tool.run_generate(sys.executable, str(key_file),
                                        req, name, days)
    assert ok, code
    return key_file, req, code


def test_vendor_tool_text_log_perpetual(tmp_path):
    key_file, req, code = _issued_code(tmp_path)
    hwid_short = licensing.hwid_short(_TEST_FP)
    path, err = vendor_tool.save_license_text_log(
        str(key_file), "Acme", hwid_short, code, req, None)
    assert err is None, err
    assert path is not None
    assert os.path.dirname(path) == str(key_file.parent / "issued_licenses")
    assert os.path.basename(path).startswith("20")
    assert os.path.basename(path).endswith("_Acme_%s.txt" % hwid_short)
    text = open(path, encoding="utf-8").read()
    for label in ("نام مشتری:", "شناسهٔ کوتاه دستگاه:", "نوع لایسنس:",
                  "مدت:", "تاریخ صدور (UTC):", "تاریخ انقضا (UTC):",
                  "شناسهٔ کلید:", "کد درخواست:", "کد لایسنس:"):
        assert label in text
    assert "Acme" in text
    assert hwid_short in text
    assert "دائمی" in text
    assert "بدون انقضا" in text
    assert "inv-2026-12-a" in text
    assert code in text
    assert req in text


def test_vendor_tool_text_log_days(tmp_path):
    key_file, req, code = _issued_code(tmp_path, days=365)
    hwid_short = licensing.hwid_short(_TEST_FP)
    path, err = vendor_tool.save_license_text_log(
        str(key_file), "Acme", hwid_short, code, req, 365)
    assert err is None, err
    text = open(path, encoding="utf-8").read()
    assert "مدت‌دار" in text
    assert "365" in text  # Latin digits since 3.6.0
    ok, payload, _reason = licensing.verify_license(
        code, _TEST_FP, datetime.utcnow())
    assert ok, payload
    assert payload["exp"] is not None
    assert payload["exp"][:10] in text  # expiry date


def test_vendor_tool_text_log_filename_unique(tmp_path):
    key_file, req, code = _issued_code(tmp_path)
    hwid_short = licensing.hwid_short(_TEST_FP)
    path1, err1 = vendor_tool.save_license_text_log(
        str(key_file), "Acme", hwid_short, code, req, None)
    path2, err2 = vendor_tool.save_license_text_log(
        str(key_file), "Acme", hwid_short, code, req, None)
    assert err1 is None and err2 is None
    assert path1 != path2
    assert os.path.isfile(path1) and os.path.isfile(path2)


def test_vendor_tool_text_log_sanitizes_name(tmp_path):
    key_file, req, code = _issued_code(tmp_path, name="A/B: C*D")
    hwid_short = licensing.hwid_short(_TEST_FP)
    path, err = vendor_tool.save_license_text_log(
        str(key_file), "A/B: C*D", hwid_short, code, req, None)
    assert err is None, err
    assert os.path.basename(path).endswith("_A_B_C_D_%s.txt" % hwid_short)
    assert "A/B: C*D" in open(path, encoding="utf-8").read()


def test_vendor_tool_text_log_failure_does_not_block_issuance(tmp_path):
    """A blocked issued_licenses folder must not stop the license."""
    key_dir, key_file = _make_key_dir(tmp_path)
    # A stray *file* named issued_licenses makes the folder uncreatable.
    (key_dir / "issued_licenses").write_text("not a folder")
    req = licensing.make_request_code(_TEST_FP)
    json_log = tmp_path / "issued.json"
    result = vendor_tool.issue_license(
        sys.executable, str(key_file), req, "Acme", None,
        json_log_path=str(json_log))
    assert result["ok"], result
    assert result["code"].startswith("LIC1")
    assert result["log_file"] is None
    assert result["log_error"]
    assert result["record_error"] is None
    # The JSON record was still appended, and the code still verifies.
    rows = json.loads(json_log.read_text(encoding="utf-8"))
    assert len(rows) == 1 and rows[0]["code"] == result["code"]
    ok, _payload, reason = licensing.verify_license(
        result["code"], _TEST_FP, datetime.utcnow())
    assert ok, reason


def test_vendor_tool_issue_license_end_to_end(tmp_path):
    key_dir, key_file = _make_key_dir(tmp_path)
    req = licensing.make_request_code(_TEST_FP)
    json_log = tmp_path / "issued.json"
    result = vendor_tool.issue_license(
        sys.executable, str(key_file), req, "Acme", 365,
        json_log_path=str(json_log))
    assert result["ok"], result
    assert result["code"].startswith("LIC1")
    assert result["log_error"] is None
    assert result["log_file"] is not None
    assert os.path.isfile(result["log_file"])
    assert os.path.dirname(result["log_file"]) == str(key_dir / "issued_licenses")
    rows = json.loads(json_log.read_text(encoding="utf-8"))
    assert len(rows) == 1
    assert rows[0]["log_file"] == result["log_file"]
    assert rows[0]["name"] == "Acme"
