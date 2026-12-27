# -*- coding: utf-8 -*-
"""Tests for tools/control_panel/panel_logic.py (no Tkinter anywhere).

Headless by design: panel_logic is pure stdlib logic, so every test
here runs without a display, without Windows and without the real
server. The one test that boots a real uvicorn uses a minimal fake
FastAPI app in a temp dir — never the real app/main.py or the real DB.
"""

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "tools", "control_panel"))

import panel_logic as logic  # noqa: E402

REAL_ROOT = os.path.join(os.path.dirname(__file__), "..")
VENV_PYTHON = sys.executable  # pytest runs under the project venv


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_root(tmp_path, port=8000, version="3.2.0"):
    root = tmp_path / "proj"
    (root / "app").mkdir(parents=True)
    (root / "app" / "port.txt").write_text("%d\n" % port,
                                           encoding="utf-8")
    (root / "app" / "version.json").write_text(
        json.dumps({"version": version, "label": "test",
                    "backupVersion": 3, "shell": 79}),
        encoding="utf-8")
    return str(root)


def free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def make_db(root):
    """Minimal DB with the tables reset_password.py / log_event.py touch."""
    db_path = os.path.join(root, "app", "inventory.db")
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, "
                "username TEXT, hashed_password TEXT, is_admin INTEGER, "
                "can_edit INTEGER, created_at TEXT)")
    con.execute("CREATE TABLE history (id INTEGER PRIMARY KEY, "
                "timestamp TEXT, user TEXT, action_type TEXT, "
                "item_id TEXT, details TEXT)")
    con.execute("CREATE TABLE server_time (id INTEGER PRIMARY KEY, "
                "offset_seconds REAL)")
    con.execute("CREATE TABLE update_config (id INTEGER PRIMARY KEY, "
                "repo_url TEXT, enabled INTEGER, interval_minutes INTEGER, "
                "updated_at TEXT, updated_by TEXT, last_check_at TEXT, "
                "last_status TEXT, last_error TEXT, latest_version TEXT, "
                "latest_tag TEXT, latest_name TEXT, latest_notes TEXT, "
                "latest_asset TEXT, latest_size INTEGER, "
                "latest_published TEXT, last_notified_tag TEXT, "
                "prepared_tag TEXT, prepared_file TEXT)")
    con.execute("INSERT INTO server_time VALUES (1, 0)")
    con.commit()
    return db_path, con


# ---------------------------------------------------------------------------
# Port validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["8000", "8001", "8005", "8009",
                                  " 8003 ", "8003\n"])
def test_validate_panel_port_accepts_range(text):
    port, err = logic.validate_panel_port(text)
    assert err is None
    assert 8000 <= port <= 8009


@pytest.mark.parametrize("text,why", [
    ("0", "zero"), ("7999", "below range"), ("8010", "above range"),
    ("65535", "outside panel range"), ("abc", "non-numeric"),
    ("", "empty"), ("   ", "blank"), ("8000.5", "decimal"),
    ("12a", "mixed"), ("-1", "negative"),
])
def test_validate_panel_port_rejects(text, why):
    port, err = logic.validate_panel_port(text)
    assert port is None, why
    assert err, why


@pytest.mark.parametrize("text,ok", [
    ("1024", True), ("65535", True), ("8000", True),
    ("1023", False), ("65536", False), ("abc", False), ("", False),
])
def test_validate_manual_port(text, ok):
    port, err = logic.validate_manual_port(text)
    assert (port is not None) is ok
    if not ok:
        assert err


# ---------------------------------------------------------------------------
# port.txt read / write
# ---------------------------------------------------------------------------

def test_port_txt_roundtrip(tmp_path):
    root = make_root(tmp_path, port=8000)
    ok, err = logic.write_configured_port(root, 8003)
    assert ok and err is None
    assert logic.read_configured_port(root) == 8003
    assert (tmp_path / "proj" / "app" / "port.txt").read_text(
        encoding="utf-8").strip() == "8003"


def test_port_txt_missing_and_invalid_default(tmp_path):
    root = make_root(tmp_path)
    os.remove(os.path.join(root, "app", "port.txt"))
    assert logic.read_configured_port(root) == 8000
    for bad in ("abc\n", "99999\n", "0\n", "  \n", "8000.5\n"):
        with open(os.path.join(root, "app", "port.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write(bad)
        assert logic.read_configured_port(root) == 8000, bad
    with open(os.path.join(root, "app", "port.txt"), "w",
              encoding="utf-8") as fh:
        fh.write("  8001\r\n")
    assert logic.read_configured_port(root) == 8001


# ---------------------------------------------------------------------------
# Version helpers
# ---------------------------------------------------------------------------

def test_ver_tuple():
    assert logic.ver_tuple("3.2.0") == (3, 2, 0)
    assert logic.ver_tuple("v90.0.0") == (90, 0, 0)
    assert logic.ver_tuple("3.2.1-rc.1") == (3, 2, 1)
    assert logic.ver_tuple("3.2") == (3, 2, 0)
    assert logic.ver_tuple("3.3.0") > logic.ver_tuple("3.2.0")
    assert logic.ver_tuple("90.0.0") > logic.ver_tuple("3.2.0")


def test_read_version(tmp_path):
    root = make_root(tmp_path, version="3.2.0")
    info = logic.read_version(root)
    assert info["version"] == "3.2.0"
    assert info["shell"] == 79
    os.remove(os.path.join(root, "app", "version.json"))
    assert logic.read_version(root)["version"] == "0.0.0"


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/ElecAmir/InventorySoftware",
     ("ElecAmir", "InventorySoftware")),
    ("https://github.com/ElecAmir/InventorySoftware.git",
     ("ElecAmir", "InventorySoftware")),
    ("https://www.github.com/owner/repo/releases",
     ("owner", "repo")),
    ("github.com/owner/repo", ("owner", "repo")),
    ("https://gitlab.com/owner/repo", None),
    ("not a url", None),
    ("", None),
])
def test_parse_repo_url(url, expected):
    assert logic.parse_repo_url(url) == expected


# ---------------------------------------------------------------------------
# Python discovery (mocked which / probe / env)
# ---------------------------------------------------------------------------

def test_find_python_prefers_python(tmp_path):
    root = make_root(tmp_path)
    seen = []
    found = logic.find_python(
        root,
        which=lambda name: "/usr/bin/python" if name == "python" else None,
        probe=lambda cmd: seen.append(cmd) or True)
    assert found == {"cmd": ["python"], "source": "python",
                     "path": "/usr/bin/python"}
    assert seen == [["python"]]


def test_find_python_falls_back_to_py(tmp_path):
    root = make_root(tmp_path)
    found = logic.find_python(
        root,
        which=lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        probe=lambda cmd: True)
    assert found is not None
    assert found["cmd"] == ["py", "-3"]
    assert found["source"] == "py"


def test_find_python_folder_search(tmp_path):
    root = make_root(tmp_path)
    local = tmp_path / "local"
    exe = (local / "Programs" / "Python" / "Python3.12" / "python.exe")
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    found = logic.find_python(
        root,
        which=lambda name: None,
        probe=lambda cmd: cmd == [str(exe)],
        env={"LOCALAPPDATA": str(local), "ProgramFiles": str(tmp_path)})
    assert found is not None
    assert found["source"] == "folder"
    assert found["cmd"] == [str(exe)]


def test_find_python_none_found(tmp_path):
    root = make_root(tmp_path)
    found = logic.find_python(
        root, which=lambda name: None, probe=lambda cmd: False,
        env={"LOCALAPPDATA": str(tmp_path), "ProgramFiles": str(tmp_path)})
    assert found is None


def test_check_python_gate_real():
    assert logic.check_python_gate([VENV_PYTHON], REAL_ROOT) is True
    assert logic.check_python_gate(["/nonexistent/python"], REAL_ROOT) \
        is False


# ---------------------------------------------------------------------------
# Port probing against real sockets / a fake HTTP server
# ---------------------------------------------------------------------------

def test_is_port_free_bound_socket():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        assert logic.is_port_free(port) is False
    finally:
        sock.close()
    assert logic.is_port_free(port) is True


def test_probe_port_foreign(tmp_path):
    root = make_root(tmp_path)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    try:
        result = logic.probe_port(root, port)
        assert result["status"] == "FOREIGN"
        assert result["port"] == port
    finally:
        sock.close()
    assert logic.probe_port(root, port)["status"] == "FREE"


class _LicenseHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/license/status":
            body = json.dumps({
                "licensed": True,
                "license": {"type": "perpetual", "expires_at": None},
                "trial_active": False, "trial_remaining_seconds": 0,
                "hwid_short": "test", "app_version": "3.2.0",
                "clock_ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture()
def fake_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LicenseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_probe_port_own_fake_http(tmp_path, fake_server):
    root = make_root(tmp_path)
    result = logic.probe_port(root, fake_server)
    assert result["status"] == "OWN"
    data, err = logic.license_status(fake_server)
    assert err is None
    assert data["licensed"] is True
    assert data["hwid_short"] == "test"
    assert logic.license_summary(data) == "دارای لایسنس (دائمی)"


def test_server_status_with_fake_server(tmp_path, fake_server):
    root = make_root(tmp_path, port=fake_server)
    status = logic.server_status(root)
    assert status["running"] is True
    assert status["port"] == fake_server
    assert status["version"] == "3.2.0"
    assert status["license"]["licensed"] is True


def test_find_app_port_skips_foreign(tmp_path, monkeypatch):
    # The configured port is held by another program; the search must
    # skip it and return a different free port. The range is moved to
    # high ephemeral ports: the sandbox itself runs a real server on
    # 8000, so the default 8000-8009 range is not free here.
    monkeypatch.setattr(logic, "PORT_MIN", 48100)
    monkeypatch.setattr(logic, "PORT_MAX", 48109)
    port = 48100
    root = make_root(tmp_path, port=port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    try:
        result = logic.find_app_port(root)
        assert result["status"] == "FREE"
        assert result["port"] == 48101
        assert logic.find_app_port(root, desired=port)["status"] \
            == "FOREIGN"
    finally:
        sock.close()


def test_find_app_port_none_when_range_full(tmp_path, monkeypatch):
    # Range moved to high ports: the sandbox runs a real server on
    # 8000, so the default range cannot be filled by this test alone.
    monkeypatch.setattr(logic, "PORT_MIN", 48200)
    monkeypatch.setattr(logic, "PORT_MAX", 48209)
    root = make_root(tmp_path, port=48200)
    sockets = []
    try:
        for port in range(48200, 48210):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            sock.listen(1)
            sockets.append(sock)
        assert logic.find_app_port(root)["status"] == "NONE"
    finally:
        for sock in sockets:
            sock.close()


# ---------------------------------------------------------------------------
# Update check (injected HTTP layer; no network)
# ---------------------------------------------------------------------------

def _fake_release(tag):
    def fake_http_get(url, timeout):
        assert url == ("https://api.github.com/repos/ElecAmir/"
                       "InventorySoftware/releases/latest")
        return {"tag_name": tag, "assets": []}, None
    return fake_http_get


def test_check_for_updates_available(tmp_path):
    root = make_root(tmp_path, version="3.2.0")
    result = logic.check_for_updates(root,
                                     http_get=_fake_release("v3.3.0"))
    assert result["status"] == "available"
    assert result["latest_version"] == "v3.3.0"
    assert result["current_version"] == "3.2.0"
    assert "3.3.0" in result["message"]


def test_check_for_updates_current(tmp_path):
    root = make_root(tmp_path, version="3.2.0")
    result = logic.check_for_updates(root,
                                     http_get=_fake_release("v3.2.0"))
    assert result["status"] == "current"
    assert result["latest_version"] == "v3.2.0"


def test_check_for_updates_offline(tmp_path):
    root = make_root(tmp_path, version="3.2.0")

    def failing_http_get(url, timeout):
        raise ConnectionError("no network")

    result = logic.check_for_updates(root, http_get=failing_http_get)
    assert result["status"] == "offline"
    assert "Update check failed" in result["message"]


def test_read_update_repo_url_from_db(tmp_path):
    root = make_root(tmp_path)
    db_path, con = make_db(root)
    con.execute("INSERT INTO update_config (id, repo_url) "
                "VALUES (1, 'https://github.com/ElecAmir/InventorySoftware')")
    con.commit()
    con.close()
    assert logic.read_update_repo_url(root) == \
        "https://github.com/ElecAmir/InventorySoftware"
    os.remove(db_path)
    assert logic.read_update_repo_url(root) == ""


# ---------------------------------------------------------------------------
# Admin password (real reset_password.py against a throwaway DB)
# ---------------------------------------------------------------------------

def test_change_admin_password_piped(tmp_path):
    import bcrypt
    root = make_root(tmp_path)
    shutil.copytree(os.path.join(REAL_ROOT, "tools", "password"),
                    os.path.join(root, "tools", "password"))
    db_path, con = make_db(root)
    hashed = bcrypt.hashpw(b"oldpass", bcrypt.gensalt()).decode("utf-8")
    con.execute("INSERT INTO users (id, username, hashed_password, "
                "is_admin) VALUES (1, 'admin', ?, 1)", (hashed,))
    con.commit()
    con.close()
    result = logic.change_admin_password(root, "newpass123", "newpass123",
                                         python_exe=VENV_PYTHON)
    assert result["ok"] is True, result
    con = sqlite3.connect(db_path)
    stored = con.execute("SELECT hashed_password FROM users "
                         "WHERE username = 'admin'").fetchone()[0]
    con.close()
    assert bcrypt.checkpw(b"newpass123", stored.encode("utf-8"))
    assert not bcrypt.checkpw(b"oldpass", stored.encode("utf-8"))


def test_change_admin_password_validation(tmp_path):
    root = make_root(tmp_path)
    assert logic.change_admin_password(root, "", "")["ok"] is False
    assert logic.change_admin_password(root, "abc", "abc")["ok"] is False
    result = logic.change_admin_password(root, "newpass123", "different",
                                         python_exe=VENV_PYTHON)
    assert result["ok"] is False
    assert "do not match" in result["message"]


# ---------------------------------------------------------------------------
# change_port
# ---------------------------------------------------------------------------

def test_change_port_roundtrip(tmp_path):
    root = make_root(tmp_path, port=8000)
    result = logic.change_port(root, new_port=8004)
    assert result["ok"] is True, result
    assert result["port"] == 8004
    assert logic.read_configured_port(root) == 8004
    again = logic.change_port(root, new_port=8004)
    assert again["ok"] is True
    assert "already configured" in again["message"]
    bad = logic.change_port(root, new_port=700)
    assert bad["ok"] is False
    assert "۱۰۲۴" in bad["message"] or "1024" in bad["message"]
    assert logic.read_configured_port(root) == 8004


def test_change_port_refuses_foreign(tmp_path):
    root = make_root(tmp_path, port=8000)
    port = free_port()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    try:
        result = logic.change_port(root, new_port=port)
        assert result["ok"] is False
        assert "already in use by another program" in result["message"]
        assert logic.read_configured_port(root) == 8000
    finally:
        sock.close()


# ---------------------------------------------------------------------------
# Real uvicorn start / stop (minimal fake app, temp dir only)
# ---------------------------------------------------------------------------

FAKE_MAIN = '''
from fastapi import FastAPI
app = FastAPI()

@app.get("/api/license/status")
def license_status():
    return {"licensed": False, "trial_active": True,
            "trial_remaining_seconds": 7200,
            "hwid_short": "fake", "app_version": "0.0.0-test",
            "clock_ok": True}
'''


def test_start_stop_real_uvicorn(tmp_path):
    port = free_port()
    root = make_root(tmp_path, port=port)
    (tmp_path / "proj" / "app" / "main.py").write_text(
        FAKE_MAIN, encoding="utf-8")
    try:
        started = logic.start_server(root, python_exe=VENV_PYTHON,
                                     wait_seconds=15)
        assert started["ok"] is True, started
        assert started["port"] == port
        assert started["reached"] is True
        assert logic.probe_port(root, port)["status"] == "OWN"
        stopped = logic.stop_server(root, python_exe=VENV_PYTHON)
        assert stopped["ok"] is True, stopped
        assert stopped["killed"], stopped
        deadline = time.time() + 10
        while time.time() < deadline:
            if logic.is_port_free(port):
                break
            time.sleep(0.25)
        assert logic.is_port_free(port) is True
    finally:
        for pid in logic.find_own_server_pids(root):
            try:
                import signal as _signal
                os.kill(pid, _signal.SIGKILL)
            except OSError:
                pass


def test_start_server_refuses_second_instance(tmp_path, fake_server):
    root = make_root(tmp_path, port=fake_server)
    (tmp_path / "proj" / "app" / "main.py").write_text(
        FAKE_MAIN, encoding="utf-8")
    result = logic.start_server(root, python_exe=VENV_PYTHON,
                                wait_seconds=0)
    assert result["ok"] is False
    assert "already running" in result["message"]
