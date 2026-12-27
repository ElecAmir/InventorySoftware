#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""منطق پنل کنترل سرور — بدون هیچ وابستگی به رابط گرافیکی.

همهٔ کاری که پنل انجام می‌دهد این‌جاست؛ panel.py فقط یک پوستهٔ
Tkinter نازک روی همین توابع است. پس این ماژول را می‌توان بدون
پنجره، بدون نمایشگر و بدون ویندوز تست کرد (tests/test_control_panel.py).

نگاشت به server.bat (همهٔ گزینه‌های منوی آن این‌جا پوشش داده شده‌اند):
    [1] نصب راه‌اندازی خودکار  -> install_autostart()
    [2] توقف سرور             -> stop_server()
    [3] وضعیت سرور            -> server_status() (+ autostart_status())
    [4] روشن کردن سرور         -> start_server()
    [5] حذف راه‌اندازی خودکار  -> uninstall_autostart()
    [6] نصب / تعمیر           -> run_setup()
    [7] باز کردن در مرورگر     -> open_in_browser()
    [8] تغییر رمز عبور ادمین   -> change_admin_password()
    [9] تغییر پورت             -> change_port()
    :LOAD_PORT / :RESOLVE_PORT -> read_configured_port(), find_app_port(),
                                 probe_port() (همان ترتیب server.bat:
                                 پورت تنظیم‌شده اول، بعد 8000 تا 8009)
    :SETUP پیدا کردن پایتون    -> find_python() (همان ترتیب server.bat:
                                 ‏python‏، بعد ‏py -3‏، بعد جست‌وجوی پوشه)

فقط کتابخانهٔ استاندارد: subprocess ،urllib ،socket ،json ،os ،sys
و sqlite3 (فقط خواندنِ repo_url از جدول update_config).
"""

import ctypes
import glob
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import webbrowser

# ---------------------------------------------------------------------------
# Constants (same numbers as server.bat / tools/auto-server/port-lib.ps1)
# ---------------------------------------------------------------------------

PORT_MIN = 8000
PORT_MAX = 8009
DEFAULT_PORT = 8000
MANUAL_PORT_MIN = 1024
MANUAL_PORT_MAX = 65535

TASK_NAMES = ("InventoryServer", "InventoryDemoServer")
FIREWALL_RULES = ("InventoryServer", "InventoryServer-Custom",
                  "InventoryServer8000")
DEFAULT_REPO = "ElecAmir/InventorySoftware"
# v3.4.0 -- self-contained installer: the bundled Python + offline wheels.
# The installer ships CPython 3.14.10 (tools/build/python-3.14.10-amd64.exe)
# and installs it per-user when no Python >= 3.10 is found; the wheels in
# wheels/ (Windows x64, cp314) let setup run with no internet at all.
BUNDLED_PYTHON_VERSION = "3.14.10"
BUNDLED_PYTHON_INSTALLER = "python-3.14.10-amd64.exe"
WHEELS_DIR_NAME = "wheels"
GITHUB_API_LATEST = ("https://api.github.com/repos/{owner}/{repo}"
                     "/releases/latest")

def fa_digits(value):
    """Identity since 3.6.0: all displayed numbers are Latin digits."""
    return str(value)


def _walk_up(start):
    """start, then each ancestor up to the filesystem root."""
    current = os.path.abspath(start)
    while True:
        yield current
        parent = os.path.dirname(current)
        if parent == current:
            return
        current = parent


def is_project_root(path):
    """True when path is a directory containing app/main.py.

    That one file is the project marker: every layout the panel
    supports (installed, extracted, code-only tree) has it at the
    root, and nothing else is required. server.bat is NOT required
    here -- it also sits at the root in all layouts, so checking it
    would add nothing and could reject a root that only lost that
    one file.
    """
    try:
        if not path:
            return False
        path = str(path)
    except (TypeError, ValueError):
        return False
    return (os.path.isdir(path)
            and os.path.isfile(os.path.join(path, "app", "main.py")))


def remembered_root_file(config_path=None):
    """Path of the remembered-project file (OUTSIDE the project tree).

    The in-app updater wipes source files inside the install tree,
    so the remembered folder must not live there: on Windows it is
    %APPDATA%\\InventoryProject\\panel.json, elsewhere
    $XDG_CONFIG_HOME/InventoryProject/panel.json (~/.config fallback).
    """
    if config_path:
        return os.path.abspath(config_path)
    if is_windows():
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "InventoryProject", "panel.json")
    xdg = (os.environ.get("XDG_CONFIG_HOME")
           or os.path.join(os.path.expanduser("~"), ".config"))
    return os.path.join(xdg, "InventoryProject", "panel.json")


def read_remembered_root(config_path=None):
    """Remembered project root, or None.

    A missing file, a corrupt file, a deleted folder or a folder
    that lost app/main.py all read as None -- silently, never raising.
    """
    path = remembered_root_file(config_path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        root = (data or {}).get("project_root")
        if root and is_project_root(root):
            return os.path.abspath(root)
    except Exception:
        pass
    return None


def save_remembered_root(path, config_path=None):
    """Persist path as the remembered project root.

    Returns False (and writes nothing) unless path is a project root.
    Never raises.
    """
    if not path or not is_project_root(path):
        return False
    target = remembered_root_file(config_path)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"project_root": os.path.abspath(path)}, fh)
        os.replace(tmp, target)
        return True
    except Exception:
        return False


def find_project_root(panel_file=None, cwd=None, config_path=None):
    """First directory containing app/main.py, in this order:

    (a) walk UP from the panel file's own directory (the normal
        installed / extracted layout resolves here);
    (b) walk UP from the current working directory (the panel was
        launched from a shell sitting inside the project);
    (c) the remembered folder (a folder the user picked before).

    Returns the absolute path, or None when nothing is found.
    """
    if panel_file:
        for cand in _walk_up(os.path.dirname(
                os.path.abspath(panel_file))):
            if is_project_root(cand):
                return cand
    if cwd is None:
        try:
            cwd = os.getcwd()
        except OSError:
            cwd = ""
    if cwd:
        for cand in _walk_up(cwd):
            if is_project_root(cand):
                return cand
    return read_remembered_root(config_path)


def resolve_project_root(panel_file=None, cwd=None, config_path=None,
                         ask_directory=None):
    """find_project_root(); when that fails and ask_directory is given,
    ask the user to pick the project folder, validate it and remember
    it. ask_directory returning "" or None means the user cancelled.
    Returns the root, or None. Never raises."""
    found = find_project_root(panel_file, cwd, config_path)
    if found:
        return found
    if ask_directory is None:
        return None
    try:
        picked = ask_directory()
    except Exception:
        return None
    if not picked:
        return None
    picked = os.path.abspath(picked)
    if not is_project_root(picked):
        return None
    save_remembered_root(picked, config_path)
    return picked


def project_root(start=None):
    """Project root: walk UP from this file until app/main.py is found.

    (v3.4.4: the old version climbed exactly two levels and never
    verified anything, so a panel launched from outside the project
    folder silently used a wrong root. The walk-up covers the normal
    tools/control_panel/ layout; use find_project_root() for the
    full search incl. cwd and the remembered folder.)
    Returns the absolute path, or None when no ancestor is a project.
    """
    here = os.path.dirname(os.path.abspath(start or __file__))
    for cand in _walk_up(here):
        if is_project_root(cand):
            return cand
    return None


def is_windows():
    return os.name == "nt"


# ---------------------------------------------------------------------------
# Port validation + port.txt (mirrors server.bat :LOAD_PORT)
# ---------------------------------------------------------------------------

def _digits_only(text):
    return re.fullmatch(r"[0-9]+", text or "") is not None


def validate_panel_port(text):
    """Port for the panel's port field: 8000-8009 (the auto range).

    Returns (port, None) or (None, English error text).
    """
    raw = str(text or "").strip()
    if not raw:
        return None, "Enter a port number."
    if not _digits_only(raw):
        return None, "Port must be digits only; e.g. 8001."
    port = int(raw)
    if port < PORT_MIN or port > PORT_MAX:
        return None, ("Port must be between %s and %s."
                      % (fa_digits(PORT_MIN), fa_digits(PORT_MAX)))
    return port, None


def validate_manual_port(text):
    """A manually entered port, server.bat :SETPORT rule: 1024-65535.

    Returns (port, None) or (None, English error text).
    """
    raw = str(text or "").strip()
    if not raw:
        return None, "Enter a port number."
    if not _digits_only(raw):
        return None, "Port must be digits only; e.g. 8001."
    port = int(raw)
    if port < MANUAL_PORT_MIN or port > MANUAL_PORT_MAX:
        return None, ("Port must be between %s and %s."
                      % (fa_digits(MANUAL_PORT_MIN),
                         fa_digits(MANUAL_PORT_MAX)))
    return port, None


def port_file_path(root):
    return os.path.join(root, "app", "port.txt")


def read_configured_port(root):
    """Configured port from app/port.txt; 8000 when missing/invalid.

    Mirrors :LOAD_PORT: first line, spaces stripped, digits only,
    1-65535, anything else falls back to the default.
    """
    path = port_file_path(root)
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            raw = fh.readline().strip().replace(" ", "")
    except OSError:
        return DEFAULT_PORT
    if not _digits_only(raw):
        return DEFAULT_PORT
    port = int(raw)
    if port < 1 or port > MANUAL_PORT_MAX:
        return DEFAULT_PORT
    return port


def write_configured_port(root, port):
    """Write one port to app/port.txt (atomic temp-file + replace).

    Returns (True, None) or (False, English error text).
    """
    path = port_file_path(root)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path),
                                        prefix=".port-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fh.write("%d\n" % int(port))
            os.replace(tmp_path, path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        return True, None
    except Exception as exc:  # noqa: BLE001 - report, don't raise
        return False, "Could not write the port file: %s" % (exc,)


# ---------------------------------------------------------------------------
# Version (local file; /api/version needs a login, so the panel reads the
# file instead — same content the endpoint returns)
# ---------------------------------------------------------------------------

def read_version(root):
    """app/version.json as a dict; zeros/empty when unreadable."""
    path = os.path.join(root, "app", "version.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return {"version": str(data.get("version") or "0.0.0"),
                "label": str(data.get("label") or ""),
                "backupVersion": int(data.get("backupVersion") or 0),
                "shell": int(data.get("shell") or 0)}
    except Exception:
        return {"version": "0.0.0", "label": "",
                "backupVersion": 0, "shell": 0}


def ver_tuple(value):
    """Version string -> (major, minor, patch); mirrors main._ver_tuple."""
    text = re.sub(r"^v", "", str(value or "").strip().lower())
    nums = [int(x) for x in re.findall(r"\d+", text)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


# ---------------------------------------------------------------------------
# Port probing (mirrors port-lib.ps1 Find-AppPort / Get-PortStatus)
# ---------------------------------------------------------------------------

def is_port_free(port, host="127.0.0.1"):
    """True when nothing listens on the port.

    v3.5.3: a bind test alone is WRONG on Windows. SO_REUSEADDR there lets a
    second bind succeed while another listener is active -- and Python's
    HTTPServer sets SO_REUSEADDR itself, so the control panel reported a
    running server's port as FREE (a second instance could then start on the
    same SQLite file; the Linux sandbox never showed this).
    A connect probe answers the real question first; the bind test stays as
    a fallback for a port reserved without a listener. SO_REUSEADDR is kept
    only on POSIX, where it forgives TIME_WAIT without allowing a live
    listener to be shadowed.
    """
    port = int(port)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.settimeout(0.3)
        if probe.connect_ex((host, port)) == 0:
            return False
    finally:
        probe.close()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            return True
        finally:
            sock.close()
    except OSError:
        return False


def http_get_json(url, timeout=5):
    """GET + JSON decode. Returns (data, None) or (None, error text)."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "Inventory-Control-Panel",
                      "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        return None, "HTTP error %s" % (exc.code,)
    except Exception as exc:  # noqa: BLE001 - any network failure
        return None, str(exc)


def probe_http_ours(port, timeout=2):
    """True when the listener answers like OUR server.

    GET /api/license/status is public (the lock screen uses it before
    login) and its payload carries hwid_short / app_version, which no
    other program returns — so a listener answering it is our server.
    """
    data, _err = http_get_json(
        "http://127.0.0.1:%d/api/license/status" % int(port),
        timeout=timeout)
    if not isinstance(data, dict):
        return False
    return ("hwid_short" in data or "app_version" in data
            or "licensed" in data)


def listener_pid(port):
    """PID owning a LISTEN listener on the port, or 0 when unknown.

    Windows: netstat -ano. POSIX: ss -ltnp, then a /proc scan fallback.
    Best-effort only; 0 never means "free" — use is_port_free for that.
    """
    if is_windows():
        try:
            proc = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"], capture_output=True,
                text=True, timeout=10)
            for line in (proc.stdout or "").splitlines():
                parts = line.split()
                # TCP    0.0.0.0:8000    0.0.0.0:0    LISTENING    1234
                if len(parts) >= 5 and parts[-2].upper() == "LISTENING":
                    local = parts[1].rsplit(":", 1)
                    if len(local) == 2 and local[1] == str(int(port)):
                        try:
                            return int(parts[-1])
                        except ValueError:
                            pass
        except Exception:
            pass
        return 0
    # POSIX: ss first, /proc scan second.
    try:
        proc = subprocess.run(["ss", "-ltnp"], capture_output=True,
                              text=True, timeout=10)
        for line in (proc.stdout or "").splitlines():
            if ":%d" % int(port) not in line:
                continue
            m = re.search(r"pid=(\d+)", line)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    try:
        for pid in _proc_pids():
            if _proc_listens(pid, int(port)):
                return pid
    except Exception:
        pass
    return 0


def _proc_pids():
    try:
        return [int(name) for name in os.listdir("/proc")
                if name.isdigit()]
    except OSError:
        return []


def _proc_listens(pid, port):
    """True when /proc/<pid> owns a listening socket on the port."""
    try:
        with open("/proc/net/tcp", "r") as fh:
            lines = fh.readlines()[1:]
        with open("/proc/net/tcp6", "r") as fh:
            lines += fh.readlines()[1:]
    except OSError:
        return False
    hex_port = "%04X" % int(port)
    inodes = set()
    for line in lines:
        parts = line.split()
        if len(parts) < 10:
            continue
        local = parts[1].rsplit(":", 1)
        state = parts[3]
        if len(local) == 2 and local[1] == hex_port and state == "0A":
            inodes.add(parts[9])
    if not inodes:
        return False
    try:
        for fd in os.listdir("/proc/%d/fd" % pid):
            try:
                target = os.readlink("/proc/%d/fd/%s" % (pid, fd))
            except OSError:
                continue
            if target.startswith("socket:["):
                if target[8:-1] in inodes:
                    return True
    except OSError:
        pass
    return False


def probe_port(root, port):
    """Status of one port: FREE | OWN | FOREIGN (+ pid when known)."""
    port = int(port)
    if is_port_free(port):
        return {"status": "FREE", "port": port, "pid": 0, "name": ""}
    if probe_http_ours(port):
        return {"status": "OWN", "port": port,
                "pid": listener_pid(port), "name": "uvicorn"}
    return {"status": "FOREIGN", "port": port,
            "pid": listener_pid(port), "name": ""}


def find_app_port(root, desired=0):
    """First FREE or OWN port, mirroring port-lib.ps1 Find-AppPort.

    desired > 0 checks only that single port. Otherwise the configured
    port comes first, then 8000-8009 in order. An OWN hit stops the
    search at once: a second instance next to our own server must
    never start (two writers on one SQLite file).
    """
    if desired:
        return probe_port(root, int(desired))
    candidates = [read_configured_port(root)]
    for port in range(PORT_MIN, PORT_MAX + 1):
        if port not in candidates:
            candidates.append(port)
    for port in candidates:
        result = probe_port(root, port)
        if result["status"] in ("FREE", "OWN"):
            return result
    return {"status": "NONE", "port": 0, "pid": 0, "name": ""}


# ---------------------------------------------------------------------------
# Python discovery (mirrors server.bat :SETUP resolution order)
# ---------------------------------------------------------------------------

def _no_window_flags():
    """creationflags that keep console children windowless (Windows)."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _gui_python_cmd(cmd):
    """Console-free variant of a python command (pythonw/pyw sibling).

    Panel-launched children must never allocate a console window:
    python.exe is a console-subsystem binary and, launched from
    the GUI panel, can put a CMD window on the user's screen that
    stays open for the server's whole life. The pythonw/pyw
    sibling (GUI subsystem) never creates one; argv, exit codes
    and pipes are unchanged. Bare names go through shutil.which.
    """
    if not cmd:
        return list(cmd or [])
    exe = str(cmd[0])
    low = exe.lower()
    if low.endswith("python.exe") and (chr(92) in exe or "/" in exe):
        gui = exe[: -len("python.exe")] + "pythonw.exe"
        if os.path.isfile(gui):
            return [gui] + list(cmd[1:])
    elif low == "python":
        if shutil.which("pythonw"):
            return ["pythonw"] + list(cmd[1:])
    elif low == "py":
        if shutil.which("pyw"):
            return ["pyw"] + list(cmd[1:])
    return list(cmd)


def _default_probe(cmd, root):
    """True when cmd runs tools/check_python.py with exit 0 (>= 3.10)."""
    try:
        proc = subprocess.run(
            _gui_python_cmd(list(cmd))
            + [os.path.join(root, "tools", "check_python.py")],
            capture_output=True, timeout=30,
            creationflags=_no_window_flags())
        return proc.returncode == 0
    except Exception:
        return False


def candidate_python_dirs(env):
    """Standard install folders server.bat searches (v80).

    %LOCALAPPDATA%\\Programs\\Python\\Python* and %ProgramFiles%\\Python*.
    %ProgramFiles(x86)% is skipped on purpose: the parentheses break
    batch for-lists, and the panel keeps the same rule.
    """
    env = env if env is not None else os.environ
    bases = []
    local = env.get("LOCALAPPDATA") or env.get("LocalAppData")
    if local:
        bases.append(os.path.join(local, "Programs", "Python"))
    program_files = env.get("ProgramFiles")
    if program_files:
        bases.append(program_files)
    found = []
    for base in bases:
        for pattern in (os.path.join(base, "Python*"),
                        os.path.join(base, "Python*", "python.exe")):
            for path in sorted(glob.glob(pattern)):
                exe = path if path.lower().endswith("python.exe") else \
                    os.path.join(path, "python.exe")
                if os.path.isfile(exe) and exe not in found:
                    found.append(exe)
    return found


def find_python(root, which=None, probe=None, env=None):
    """Find a Python >= 3.10, server.bat order: python, py -3, folders.

    Returns {"cmd": [...], "source": "python"|"py"|"folder",
    "path": ...} or None. `which` and `probe` are injectable for tests;
    probe(cmd) must return True when that interpreter passes the
    version gate (tools/check_python.py).
    """
    which = which or shutil.which
    probe = probe or (lambda cmd: _default_probe(cmd, root))
    found = which("python")
    if found:
        cmd = ["python"]
        if probe(cmd):
            return {"cmd": cmd, "source": "python", "path": found}
    found_py = which("py")
    if found_py:
        cmd = ["py", "-3"]
        if probe(cmd):
            return {"cmd": cmd, "source": "py", "path": found_py}
    for exe in candidate_python_dirs(env):
        cmd = [exe]
        if probe(cmd):
            return {"cmd": cmd, "source": "folder", "path": exe}
    return None


def venv_python_path(root):
    """venv interpreter: venv\\Scripts\\python.exe (Windows) or
    venv/bin/python (POSIX)."""
    if is_windows():
        return os.path.join(root, "venv", "Scripts", "python.exe")
    return os.path.join(root, "venv", "bin", "python")


def check_python_gate(python_cmd, root):
    """True when this interpreter passes tools/check_python.py (>= 3.10)."""
    return _default_probe(list(python_cmd), root)


def venv_usable(root):
    """True when the venv interpreter exists and passes the version gate."""
    exe = venv_python_path(root)
    return os.path.isfile(exe) and check_python_gate([exe], root)


def uvicorn_importable(python_cmd):
    """True when `python -c "import uvicorn"` succeeds.

    Cross-platform mirror of server.bat's `venv\\Scripts\\uvicorn.exe`
    existence check.
    """
    try:
        proc = subprocess.run(
            _gui_python_cmd(list(python_cmd)) + ["-c", "import uvicorn"],
            capture_output=True, timeout=30,
            creationflags=_no_window_flags())
        return proc.returncode == 0
    except Exception:
        return False


def server_python(root, finder=None):
    """Interpreter to run the server with: venv python when usable,
    else the discovered system python (server.bat order).

    Returns (cmd_list, source) or (None, English error text).
    """
    exe = venv_python_path(root)
    if os.path.isfile(exe):
        if check_python_gate([exe], root):
            return [exe], "venv"
        return None, ("The venv Python is too old (Python 3.10 or newer "
                      "is required). Delete the venv folder and run "
                      "Setup / Repair.")
    finder = finder or find_python
    found = finder(root)
    if found:
        return found["cmd"], found["source"]
    return None, ("Python not found. Install Python 3.10 or newer from "
                  "python.org, tick \"Add python.exe to PATH\" during "
                  "setup, then run Setup / Repair.")


def setup_state(root):
    """What :SETUP would find: venv / uvicorn / main.py / DB presence."""
    exe = venv_python_path(root)
    return {
        "venv_exists": os.path.isfile(exe),
        "venv_ok": venv_usable(root) if os.path.isfile(exe) else False,
        "uvicorn_ok": (uvicorn_importable([exe])
                       if os.path.isfile(exe) else False),
        "main_exists": os.path.isfile(os.path.join(root, "app", "main.py")),
        "db_exists": os.path.isfile(
            os.path.join(root, "app", "inventory.db")),
    }


# ---------------------------------------------------------------------------
# Audit trail (tools/server_events/log_event.py) — best-effort, never raises
# ---------------------------------------------------------------------------

def log_event(root, *args, python_exe=None):
    """Record one lifecycle event (stop / port); True when attempted ok.

    server.bat runs this with the venv python and ignores failures;
    the panel does the same — a missed audit line must never block
    the control action.
    """
    script = os.path.join(root, "tools", "server_events", "log_event.py")
    if not os.path.isfile(script):
        return False
    exe = python_exe
    if exe is None:
        exe = venv_python_path(root)
        if not os.path.isfile(exe):
            exe = sys.executable
    try:
        proc = subprocess.run(
            _gui_python_cmd([str(exe)]) + [script] + [str(a) for a in args],
            capture_output=True, timeout=30,
            creationflags=_no_window_flags())
        return proc.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Server start / stop
# ---------------------------------------------------------------------------

def _server_log_path(root):
    log_dir = os.path.join(root, "logs")
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, "server.log")


def start_server(root, port=None, python_exe=None, wait_seconds=8):
    """Start uvicorn main:app (detached, output to logs/server.log).

    Port resolution mirrors :START: the configured port first, then
    the first free port in 8000-8009; a fallback port is for this
    session only (port.txt is NOT rewritten — use change_port() to
    make it permanent).

    Returns {"ok": bool, "port": int, "pid": int|None,
    "reached": bool, "message": English text}.
    """
    app_dir = os.path.join(root, "app")
    if not os.path.isfile(os.path.join(app_dir, "main.py")):
        # Last resort only: the panel already offered the folder picker
        # (see resolve_project_root) before calling this, so reaching
        # here means the user cancelled it or the root is genuinely
        # wrong. Say WHERE it looked and HOW to fix it -- never just
        # "the panel must stay next to the project folder".
        return {"ok": False, "port": 0, "pid": None, "reached": False,
                "message": "app\\main.py not found in \"%s\"; no project "
                           "folder is selected. Try again and pick a "
                           "folder that contains app\\main.py, or run "
                           "the panel next to the whole project folder."
                           % (root,)}
    if port is not None:
        resolved = probe_port(root, int(port))
        if resolved["status"] == "OWN":
            return {"ok": False, "port": int(port), "pid": resolved["pid"],
                    "reached": True,
                    "message": "Server is already running on port %s. "
                               "Another server instance is probably "
                               "already running; close it first, then "
                               "try again." % fa_digits(port)}
        if resolved["status"] != "FREE":
            return {"ok": False, "port": int(port), "pid": None,
                    "reached": False,
                    "message": "Port %s is already in use by another "
                               "program. Close that program first, "
                               "then try again." % fa_digits(port)}
        use_port = int(port)
        fallback = False
    else:
        resolved = find_app_port(root)
        if resolved["status"] == "OWN":
            return {"ok": False, "port": resolved["port"],
                    "pid": resolved["pid"], "reached": True,
                    "message": "Server is already running on port %s. "
                               "Another server instance is probably "
                               "already running; close it first, then "
                               "try again."
                               % fa_digits(resolved["port"])}
        if resolved["status"] == "NONE":
            return {"ok": False, "port": 0, "pid": None, "reached": False,
                    "message": "No free port in the %s-%s range; "
                               "close the other program and try again."
                               % (fa_digits(PORT_MIN), fa_digits(PORT_MAX))}
        use_port = resolved["port"]
        fallback = use_port != read_configured_port(root)
    if python_exe is None:
        cmd, err = server_python(root)
        if cmd is None:
            return {"ok": False, "port": use_port, "pid": None,
                    "reached": False, "message": err}
        python_exe = cmd
    else:
        python_exe = [str(python_exe)] if isinstance(python_exe, str) \
            else list(python_exe)
    # Console-free interpreter for the long-lived server process:
    # python.exe can put a CMD window on screen for the server's
    # whole life when the panel runs under pythonw.
    python_exe = _gui_python_cmd(python_exe)
    if not uvicorn_importable(python_exe):
        return {"ok": False, "port": use_port, "pid": None,
                "reached": False,
                "message": "Dependencies are not installed; run "
                           "Setup / Repair first."}
    runner = os.path.join(root, "tools", "server", "run_server.py")
    if os.path.isfile(runner):
        argv = list(python_exe) + [runner, "--host", "0.0.0.0",
                                   "--port", str(use_port)]
    else:  # older/partial tree without the launcher
        argv = list(python_exe) + ["-m", "uvicorn", "main:app",
                                   "--host", "0.0.0.0",
                                   "--port", str(use_port)]
    # run_server.py owns logs/server.log through a rotating handler
    # (10 MB x 5); the panel must not hold the same file open or
    # rotation cannot rename it on Windows.
    _server_log_path(root)
    try:
        kwargs = {"cwd": app_dir, "stdout": subprocess.DEVNULL,
                  "stderr": subprocess.DEVNULL, "close_fds": True}
        if is_windows():
            kwargs["creationflags"] = (
                subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP
                | _no_window_flags())
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **kwargs)
    except Exception as exc:  # noqa: BLE001 - report, don't raise
        return {"ok": False, "port": use_port, "pid": None,
                "reached": False,
                "message": "Could not start the server: %s" % (exc,)}
    reached = False
    deadline = time.time() + max(0, wait_seconds)
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        if probe_http_ours(use_port, timeout=1):
            reached = True
            break
        time.sleep(0.25)
    message = "Server started on port %s." % fa_digits(use_port)
    if fallback:
        message += (" Another program had taken port %s; this port is for "
                    "this session only — use Change Port to make it "
                    "permanent." % fa_digits(read_configured_port(root)))
    if not reached and proc.poll() is None:
        message += " Still not responding; wait a few seconds or see logs/server.log."
    if proc.poll() is not None:
        return {"ok": False, "port": use_port, "pid": proc.pid,
                "reached": False,
                "message": "Server exited immediately; see "
                           "logs/server.log."}
    return {"ok": True, "port": use_port, "pid": proc.pid,
            "reached": reached, "message": message}


def find_own_server_pids(root):
    """PIDs of our own uvicorn main:app processes for this project.

    Windows: PowerShell Get-CimInstance, command line matching
    `uvicorn main:app` and this project root (same fingerprint
    server.bat :STOP uses — the venv python path sits under the root).
    POSIX: /proc scan; a process counts as ours when its command line
    has uvicorn + main:app and its working directory is this app dir.
    """
    app_dir = os.path.abspath(os.path.join(root, "app"))
    if is_windows():
        # 3.5.3: match the configured port as well as the root. A launcher
        # can use a python.exe from outside the install tree (the test does),
        # and Win32_Process exposes no working directory -- so a root-only
        # match found nothing and the server could not be stopped.
        port = str(read_configured_port(root))
        ps = (
            "$Root = '%s'; $Port = '%s'; $pat = [regex]::Escape($Root); "
            "$ppat = '--port\\s+' + [regex]::Escape($Port) + '(\\s|$)'; "
            "Get-CimInstance Win32_Process -Filter "
            "\"Name = 'python.exe' OR Name = 'pythonw.exe'\" | "
            "Where-Object { $_.CommandLine -and "
            "($_.CommandLine -match '(?i)(uvicorn\\s+main:app|run_server\\.py)') -and "
            "(($_.CommandLine -match $pat) -or "
            "($_.CommandLine -match $ppat)) } | "
            "Select-Object -ExpandProperty ProcessId"
            % (root.replace("'", "''"), port))
        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy",
                 "Bypass", "-Command", ps],
                capture_output=True, text=True, timeout=30)
            pids = []
            for line in (proc.stdout or "").splitlines():
                line = line.strip()
                if line.isdigit():
                    pids.append(int(line))
            return pids
        except Exception:
            return []
    pids = []
    for pid in _proc_pids():
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as fh:
                parts = fh.read().split(b"\0")
            text = [p.decode("utf-8", "ignore") for p in parts if p]
        except OSError:
            continue
        joined = " ".join(text)
        if not (("uvicorn" in joined and "main:app" in joined)
                or "run_server.py" in joined):
            continue
        try:
            cwd = os.readlink("/proc/%d/cwd" % pid)
        except OSError:
            cwd = ""
        if os.path.abspath(cwd) == app_dir or root in joined:
            pids.append(pid)
    return pids


def _pid_alive(pid):
    """True when the process exists and is not a zombie.

    kill(pid, 0) alone is not enough: an un-reaped child of this
    process lingers as a zombie and still answers kill(pid, 0), so a
    stopped server would look alive forever. Reap it with waitpid
    when it is our child, and read /proc/<pid>/stat otherwise.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if is_windows():
        return True
    try:
        waited, _status = os.waitpid(pid, os.WNOHANG)
        if waited == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass
    try:
        with open("/proc/%d/stat" % pid, "rb") as fh:
            stat = fh.read()
        # comm may contain spaces/parens: the state follows the last ')'.
        state = stat.rsplit(b")", 1)[1].split()[0]
        return state != b"Z"
    except OSError:
        return False


def _kill_pid(pid, timeout=5):
    """SIGTERM, then SIGKILL (Windows: taskkill /F). True when gone."""
    try:
        if is_windows():
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=timeout)
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.2)
    try:
        if is_windows():
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=timeout)
        else:
            os.kill(pid, signal.SIGKILL)
    except Exception:
        pass
    time.sleep(0.5)
    return not _pid_alive(pid)


def stop_task_instances():
    """Stop running instances of the auto-start task (best-effort).

    Needs admin on Windows; a failure here never blocks the stop.
    Returns True / False / None (not applicable on this OS).
    """
    if not is_windows():
        return None
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command",
             "foreach ($n in @('InventoryServer','InventoryDemoServer')) "
             "{ Stop-ScheduledTask -TaskName $n "
             "-ErrorAction SilentlyContinue }"],
            capture_output=True, timeout=30)
        return proc.returncode == 0
    except Exception:
        return False


def stop_server(root, port=None, python_exe=None):
    """Stop our server processes (keeps the auto-start task, like :STOP).

    Returns {"ok": bool, "killed": [pids], "message": English text}.
    """
    if port is None:
        port = read_configured_port(root)
    was_running = probe_port(root, int(port))["status"] == "OWN"
    stop_task_instances()
    pids = find_own_server_pids(root)
    killed = []
    for pid in pids:
        if _kill_pid(pid):
            killed.append(pid)
    # A fallback: our server on the configured port but no PID found
    # (e.g. started before a reboot by the task) — wait a moment and
    # re-check; the task instance stop above usually handles it.
    time.sleep(1)
    state = probe_port(root, int(port))
    if state["status"] == "OWN" and not killed:
        return {"ok": False, "killed": killed,
                "message": "Server is still running on port %s; run the "
                           "panel as administrator and try again."
                           % fa_digits(port)}
    if was_running or killed:
        log_event(root, "stop", port, python_exe=python_exe)
    if state["status"] == "FREE":
        if killed:
            return {"ok": True, "killed": killed,
                    "message": "Server stopped; port %s is free. "
                               "Auto-start was not removed and will start it "
                               "again at the next Windows sign-in."
                               % fa_digits(port)}
        if was_running:
            return {"ok": True, "killed": killed,
                    "message": "Server stopped; port %s is free."
                               % fa_digits(port)}
        return {"ok": True, "killed": killed,
                "message": "No server was running; port %s was already free."
                           % fa_digits(port)}
    return {"ok": True, "killed": killed,
            "message": "Port %s is still busy, but it is no longer our server."
                       % fa_digits(port)}


# ---------------------------------------------------------------------------
# Auto-start (Task Scheduler) — mirrors :INSTALL / :UNINSTALL / :STATUS
# ---------------------------------------------------------------------------

def autostart_status():
    """("installed" | "not_installed" | "unknown" | "unsupported", detail).

    schtasks /Query answers the question without admin; when the task
    exists but this user may not read it, schtasks says "Access is
    denied" — that is "unknown", not "not installed" (same care as
    tools/auto-server/status-server.ps1).
    """
    if not is_windows():
        return "unsupported", "بررسی وظیفهٔ زمان‌بندی فقط در ویندوز ممکن است."
    try:
        proc = subprocess.run(["schtasks", "/Query", "/TN", "InventoryServer"],
                              capture_output=True, text=True, timeout=30)
    except Exception as exc:
        return "unknown", "اجرای schtasks ممکن نشد: %s" % (exc,)
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        return "installed", "وظیفهٔ InventoryServer ثبت شده است."
    if "denied" in out.lower():
        return "unknown", ("وظیفه وجود دارد ولی این کاربر اجازهٔ خواندنش را "
                           "ندارد؛ پنل را به‌عنوان ادمین اجرا کنید.")
    return "not_installed", "وظیفهٔ راه‌اندازی خودکار ثبت نشده است."


def _run_elevated_ps1(root, script_name, extra_args=()):
    """Run an auto-server .ps1 with a UAC prompt (like server.bat).

    Returns (True, output) or (False, English error text). A declined
    UAC prompt is reported as such, never as a silent success.
    """
    script = os.path.join(root, "tools", "auto-server", script_name)
    if not os.path.isfile(script):
        return False, "File %s not found." % script_name
    inner = ("-NoProfile -ExecutionPolicy Bypass -File \"%s\"" % script)
    if extra_args:
        inner += " " + " ".join(extra_args)
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command",
             "Start-Process powershell -ArgumentList '%s' "
             "-Verb RunAs -Wait" % inner.replace("'", "''")],
            capture_output=True, text=True, timeout=300)
    except Exception as exc:
        return False, "Could not run PowerShell: %s" % (exc,)
    if proc.returncode != 0:
        return False, ("The admin confirmation was declined or the script failed. "
                       "Right-click the panel and choose 'Run as administrator' "
                       "then try again.")
    return True, (proc.stdout or "").strip()


def install_autostart(root):
    """Install the auto-start task (needs admin approval, like :INSTALL)."""
    ok, detail = _run_elevated_ps1(root, "install-auto-server.ps1")
    if not ok:
        return {"ok": False, "message": detail}
    state, _ = autostart_status()
    if state == "installed":
        return {"ok": True,
                "message": "Auto-start installed; the server will start "
                           "when Windows signs in."}
    return {"ok": False,
            "message": "Install was not confirmed; the admin window may "
                       "have been declined. Check the status."}


def uninstall_autostart(root):
    """Remove the auto-start task (needs admin approval, like :UNINSTALL)."""
    ok, detail = _run_elevated_ps1(root, "uninstall-auto-server.ps1")
    if not ok:
        return {"ok": False, "message": detail}
    state, _ = autostart_status()
    if state == "not_installed":
        return {"ok": True,
                "message": "Auto-start removed."}
    return {"ok": False,
            "message": "Removal was not confirmed; the admin window may "
                       "have been declined. Check the status."}


# ---------------------------------------------------------------------------
# Firewall (best-effort; needs admin — never fail silently)
# ---------------------------------------------------------------------------

def ensure_firewall(root, port):
    """Ensure the firewall rule for the port via port-cli.ps1.

    Returns "OK" | "NOADMIN" | "FAIL" | "unavailable" (not Windows, or
    the helper script is missing). Mirrors :RESOLVE_PORT EnsureFirewall.
    """
    if not is_windows():
        return "unavailable"
    script = os.path.join(root, "tools", "auto-server", "port-cli.ps1")
    if not os.path.isfile(script):
        return "unavailable"
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", script, "-Mode", "EnsureFirewall",
             "-Desired", str(int(port))],
            capture_output=True, text=True, timeout=60,
            creationflags=_no_window_flags())
    except Exception:
        return "FAIL"
    for line in (proc.stdout or "").splitlines():
        if line.strip().startswith("FW="):
            value = line.strip()[3:].strip()
            if value in ("OK", "NOADMIN", "FAIL"):
                return value
    return "FAIL"


def firewall_message(result):
    """English one-liner for an ensure_firewall() result."""
    return {
        "OK": "Firewall rule updated.",
        "NOADMIN": ("Warning: firewall was not updated because the panel is not admin; "
                    "local-network clients may not connect."),
        "FAIL": "Warning: firewall update failed; local-network "
                "clients may not connect.",
        "unavailable": "Firewall check was not performed on this system.",
    }.get(result, "Firewall status unknown.")


# ---------------------------------------------------------------------------
# Change port (mirrors server.bat :SETPORT)
# ---------------------------------------------------------------------------

def change_port(root, new_port=None, auto=False, python_exe=None):
    """Change the configured port and sync firewall + auto-start task.

    new_port: an int in 1024-65535, or None with auto=True to pick the
    first free port in 8000-8009. Returns a dict with ok / port /
    firewall / task_updated / message.
    """
    old_port = read_configured_port(root)
    if auto:
        resolved = find_app_port(root)
        if resolved["status"] == "OWN":
            return {"ok": False, "port": old_port, "firewall": None,
                    "task_updated": False,
                    "message": "Server is already running on port %s; "
                               "stop it first."
                               % fa_digits(resolved["port"])}
        if resolved["status"] != "FREE":
            return {"ok": False, "port": old_port, "firewall": None,
                    "task_updated": False,
                    "message": "No free port in the %s-%s range."
                               % (fa_digits(PORT_MIN), fa_digits(PORT_MAX))}
        target = resolved["port"]
    else:
        if new_port is None:
            return {"ok": False, "port": old_port, "firewall": None,
                    "task_updated": False,
                    "message": "Enter a new port."}
        port, err = validate_manual_port(new_port)
        if err:
            return {"ok": False, "port": old_port, "firewall": None,
                    "task_updated": False, "message": err}
        target = port
        state = probe_port(root, target)
        if state["status"] == "OWN":
            if target == old_port:
                return {"ok": True, "port": old_port, "firewall": None,
                        "task_updated": False,
                        "message": "Port %s is already configured; nothing "
                                   "was done." % fa_digits(target)}
            return {"ok": False, "port": old_port, "firewall": None,
                    "task_updated": False,
                    "message": "Port %s is taken by our own server; stop it "
                               "first." % fa_digits(target)}
        if state["status"] == "FOREIGN":
            return {"ok": False, "port": old_port, "firewall": None,
                    "task_updated": False,
                    "message": "Port %s is already in use by another "
                               "program; close that program first, pick "
                               "another port, or use Auto-Select."
                               % fa_digits(target)}
    if target == old_port:
        return {"ok": True, "port": old_port, "firewall": None,
                "task_updated": False,
                "message": "Port %s is already configured; nothing was done."
                           % fa_digits(target)}
    ok, err = write_configured_port(root, target)
    if not ok:
        return {"ok": False, "port": old_port, "firewall": None,
                "task_updated": False, "message": err}
    log_event(root, "port", old_port, target, python_exe=python_exe)
    fw = ensure_firewall(root, target)
    task_updated = False
    task_note = ""
    state, _ = autostart_status()
    if state == "installed":
        ok_task, _detail = _run_elevated_ps1(
            root, "install-auto-server.ps1", extra_args=("-NoStart",))
        task_updated = bool(ok_task)
        if not task_updated:
            task_note = (" The auto-start task was not updated; if the "
                         "admin window was declined, run Install Auto-Start "
                         "again later.")
    message = ("Server port changed to %s. %s%sRestart the server "
               "(stop, then start) to apply the change."
               % (fa_digits(target), firewall_message(fw), task_note))
    return {"ok": True, "port": target, "firewall": fw,
            "task_updated": task_updated, "message": message}


# ---------------------------------------------------------------------------
# Admin password (mirrors server.bat :PASSWD — tools/password/reset_password.py)
# ---------------------------------------------------------------------------

def change_admin_password(root, new_password, confirm, python_exe=None):
    """Change the admin password via reset_password.py.

    The script reads the password with getpass(); run from this GUI
    (no console) it falls back to stdin, so the panel pipes the two
    entries in. Same rules as the script: non-empty, at least 4
    characters, both entries equal. The venv python is required
    (bcrypt lives there), exactly like :PASSWD.
    Returns {"ok": bool, "message": English text}.
    """
    new_password = new_password or ""
    confirm = confirm or ""
    if not new_password:
        return {"ok": False, "message": "Enter the new password."}
    if len(new_password) < 4:
        return {"ok": False,
                "message": "Password must be at least 4 characters."}
    if new_password != confirm:
        return {"ok": False,
                "message": "The two passwords do not match; enter them again."}
    script = os.path.join(root, "tools", "password", "reset_password.py")
    if not os.path.isfile(script):
        return {"ok": False,
                "message": "File tools\\password\\reset_password.py not found."}
    db_path = os.path.join(root, "app", "inventory.db")
    if not os.path.isfile(db_path):
        return {"ok": False,
                "message": "Database not found at app\\inventory.db."}
    if python_exe is None:
        exe = venv_python_path(root)
        if not os.path.isfile(exe):
            return {"ok": False,
                    "message": "Python venv not found; run Setup / Repair "
                               "first."}
        python_exe = [exe]
    else:
        python_exe = [str(python_exe)] if isinstance(python_exe, str) \
            else list(python_exe)
    try:
        proc = subprocess.run(
            list(python_exe) + [script],
            input="%s\n%s\n" % (new_password, confirm),
            capture_output=True, text=True, timeout=60,
            creationflags=_no_window_flags())
    except Exception as exc:  # noqa: BLE001 - report, don't raise
        return {"ok": False, "message": "Could not change the password: %s" % (exc,)}
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0 and "Successfully" in out:
        return {"ok": True, "message": "Admin password changed."}
    if "admin user not found" in out:
        return {"ok": False,
                "message": "Admin user not found in the database; password "
                           "was not changed."}
    detail = out.strip().splitlines()
    detail = detail[-1] if detail else ""
    return {"ok": False,
            "message": "Password change failed. %s" % (detail,)}


# ---------------------------------------------------------------------------
# Offline wheels (v3.4.0 -- self-contained installer)
# ---------------------------------------------------------------------------

def wheels_dir(root):
    """The bundled offline wheels folder: <root>\\wheels."""
    return os.path.join(root, WHEELS_DIR_NAME)


def wheels_available(root):
    """True when wheels/ exists and holds at least one .whl file."""
    try:
        folder = wheels_dir(root)
        return (os.path.isdir(folder)
                and any(name.endswith(".whl")
                        for name in os.listdir(folder)))
    except OSError:
        return False


def pip_install_args(root, python_cmd):
    """pip install argv for the app's requirements.

    Offline-first (v3.4.0): when the bundled wheels folder exists, the
    install runs ``pip install --no-index --find-links <wheels>`` and
    never touches the network. Otherwise it is a plain online
    ``pip install -r requirements.txt`` (PyPI).

    Returns (argv, offline_bool).
    """
    requirements = os.path.join(root, "app", "requirements.txt")
    argv = list(python_cmd) + ["-m", "pip", "install"]
    if wheels_available(root):
        return (argv + ["--no-index", "--find-links", wheels_dir(root),
                        "-r", requirements], True)
    return argv + ["-r", requirements], False


# ---------------------------------------------------------------------------
# Setup / repair (mirrors server.bat :SETUP)
# ---------------------------------------------------------------------------

def run_setup(root, emit=None, finder=None):
    """Run setup: Python gate, venv, pip install (like :SETUP).

    emit(line) is called with Persian progress lines; the panel calls
    this in a worker thread. Returns {"ok": bool, "message": text}.
    """
    def say(text):
        if emit:
            emit(text)

    state = setup_state(root)
    if not state["main_exists"]:
        # Last resort only (same note as start_server): the panel
        # already offered the folder picker before calling this.
        return {"ok": False,
                "message": "app\\main.py not found in \"%s\"; no project "
                           "folder is selected. Try again and pick a "
                           "folder that contains app\\main.py, or run "
                           "the panel next to the whole project folder."
                           % (root,)}
    # Port note first, like :SETUP.
    configured = read_configured_port(root)
    resolved = find_app_port(root)
    if resolved["status"] == "OWN":
        say("Server is already running on port %s; setup "
            "continues." % fa_digits(resolved["port"]))
    elif resolved["status"] == "FREE" and resolved["port"] != configured:
        ok, err = write_configured_port(root, resolved["port"])
        if ok:
            say("Another program had taken port %s; setup continues "
                "on free port %s."
                % (fa_digits(configured), fa_digits(resolved["port"])))
    elif resolved["status"] == "NONE":
        say("Warning: no free port in the %s-%s range; setup "
            "continues." % (fa_digits(PORT_MIN), fa_digits(PORT_MAX)))

    venv_exe = venv_python_path(root)
    if state["venv_exists"] and state["venv_ok"]:
        say("Existing venv is healthy.")
        system_cmd = [venv_exe]
    else:
        if state["venv_exists"] and not state["venv_ok"]:
            say("Existing venv is outdated; it will be rebuilt with the new Python.")
        finder = finder or find_python
        found = finder(root)
        if not found:
            return {"ok": False,
                    "message": "Python not found. The app installer bundles "
                               "Python 3.14; if you see this after installing, "
                               "run the installer again or install Python 3.10+ "
                               "from python.org, tick 'Add python.exe to PATH' "
                               "during setup, then try again."}
        system_cmd = found["cmd"]
        say("Python found (%s); creating the virtual environment…"
            % found["source"])
        try:
            proc = subprocess.run(list(system_cmd) + ["-m", "venv",
                                                      os.path.join(root, "venv")],
                                  capture_output=True, text=True, timeout=600,
                                  creationflags=_no_window_flags())
        except Exception as exc:
            return {"ok": False,
                    "message": "Could not create the venv: %s" % (exc,)}
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            last = tail[-1] if tail else ""
            return {"ok": False,
                    "message": "Venv creation failed. %s" % last}
        system_cmd = [venv_exe]
    if not check_python_gate(system_cmd, root):
        return {"ok": False,
                "message": "This release needs Python 3.10 or newer, but "
                           "the venv Python is older. Delete the venv folder "
                           "and try again."}
    say("Installing server dependencies…")
    # v3.4.0 -- offline-first: the bundled wheels/ folder (if present)
    # installs with --no-index and no network; only when that fails do
    # we retry once online from PyPI, and the message says which path
    # was used. A machine with no internet must succeed offline.
    argv, offline = pip_install_args(root, system_cmd)
    if offline:
        say("Installing offline from the wheels folder (no internet)…")
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=1800, creationflags=_no_window_flags())
    except Exception as exc:
        return {"ok": False,
                "message": "Could not install dependencies: %s" % (exc,)}
    if proc.returncode != 0 and offline:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = tail[-1] if tail else ""
        say("Offline install failed (%s); retrying once online "
            "from PyPI…" % (tail,))
        # Plain online retry: same command without the offline flags.
        online_argv = (list(system_cmd) + ["-m", "pip", "install", "-r",
                       os.path.join(root, "app", "requirements.txt")])
        try:
            proc = subprocess.run(online_argv, capture_output=True,
                                  text=True, timeout=1800, creationflags=_no_window_flags())
        except Exception as exc:
            return {"ok": False,
                    "message": "Could not install dependencies: %s" % (exc,)}
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            tail = tail[-1] if tail else ""
            return {"ok": False,
                    "message": "Dependency install failed (both offline and "
                               "online). %s" % (tail,)}
        say("Online install done (the offline wheels did not work).")
        return {"ok": True,
                "message": "Install complete (online); click Start Server or "
                           "Install Auto-Start."}
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = tail[-1] if tail else ""
        return {"ok": False,
                "message": "Dependency install failed. %s" % (tail,)}
    say("Install complete.")
    return {"ok": True,
            "message": "Install complete; click Start Server or Install "
                       "Auto-Start."}


# ---------------------------------------------------------------------------
# Licence + version status (HTTP to the local server)
# ---------------------------------------------------------------------------

def license_status(port, timeout=3):
    """GET /api/license/status (public endpoint). (data, None) or
    (None, Persian error text)."""
    data, err = http_get_json(
        "http://127.0.0.1:%d/api/license/status" % int(port),
        timeout=timeout)
    if data is None:
        return None, "خواندن وضعیت لایسنس ممکن نشد: %s" % (err or "",)
    return data, None


def server_status(root):
    """Everything the status box shows, in one dict."""
    version = read_version(root)
    port = read_configured_port(root)
    probe = probe_port(root, port)
    autostart, autostart_detail = autostart_status()
    status = {
        "version": version["version"],
        "label": version["label"],
        "shell": version["shell"],
        "port": port,
        "url": "http://localhost:%d" % port,
        "running": probe["status"] == "OWN",
        "port_state": probe["status"],
        "pid": probe["pid"],
        "autostart": autostart,
        "autostart_detail": autostart_detail,
        "license": None,
        "license_error": None,
        "is_admin": is_admin(),
    }
    if probe["status"] == "OWN":
        data, err = license_status(port)
        status["license"] = data
        status["license_error"] = err
    return status


def license_summary(data):
    """One Persian line for a /api/license/status payload (or None)."""
    if not isinstance(data, dict):
        return None
    if data.get("licensed"):
        lic = data.get("license") or {}
        kind = "دائمی" if lic.get("type") == "perpetual" else "مدت‌دار"
        expires = lic.get("expires_at") or ""
        if expires:
            return "دارای لایسنس (%s، تا %s)" % (kind, expires[:10])
        return "دارای لایسنس (%s)" % kind
    if data.get("trial_active"):
        seconds = int(data.get("trial_remaining_seconds") or 0)
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        return "دورهٔ آزمایشی فعال؛ %s ساعت و %s دقیقه مانده است." % (
            fa_digits(hours), fa_digits(minutes))
    if data.get("clock_ok") is False:
        return "ساعت سیستم درست نیست؛ لایسنس بررسی نمی‌شود."
    return "بدون لایسنس و بدون دورهٔ آزمایشی؛ سرور قفل است."


# ---------------------------------------------------------------------------
# Update check — the app's own channel, without needing a login
# ---------------------------------------------------------------------------

def read_update_repo_url(root):
    """repo_url from the app's update_config table (read-only sqlite).

    Empty string when the DB, the table or the row is missing — the
    app itself then reports "not_configured".
    """
    db_path = os.path.join(root, "app", "inventory.db")
    if not os.path.isfile(db_path):
        return ""
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True,
                              timeout=5)
        try:
            row = con.execute(
                "SELECT repo_url FROM update_config WHERE id = 1"
                ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return ""
    if not row or not row[0]:
        return ""
    return str(row[0]).strip()


def parse_repo_url(value):
    """owner/repo of a GitHub link, or None. Mirrors main._parse_repo_url."""
    text = str(value or "").strip().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    match = re.fullmatch(
        r"(?:https://)?(?:www\.)?github\.com/"
        r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/.*)?", text)
    if not match:
        return None
    return match.group(1), match.group(2)


def github_latest_release(owner, repo, http_get=None, timeout=10):
    """GET api.github.com/.../releases/latest. (release, None) or
    (None, error text). http_get is injectable for tests."""
    url = GITHUB_API_LATEST.format(owner=owner, repo=repo)
    if http_get is not None:
        try:
            return http_get(url, timeout)
        except Exception as exc:  # noqa: BLE001 - any fetch failure
            return None, str(exc)
    data, err = http_get_json(url, timeout=timeout)
    if data is None:
        return None, err or "Could not fetch the release info."
    if not isinstance(data, dict) or not data.get("tag_name"):
        return None, "Could not read the GitHub response."
    return data, None


def check_for_updates(root, http_get=None):
    """Check GitHub for a newer release, on the app's own channel.

    The app's own POST /api/update/check needs an admin login, which
    this panel deliberately never asks for — so the panel reads the
    same repo URL the app stored in update_config and asks the same
    GitHub endpoint the app asks (api.github.com/.../releases/latest).
    When the app has no repo configured, the project's known repo is
    used and the message says so. Downloading / installing an update
    still happens inside the app itself (admin login required there).
    Returns {"status": "available"|"current"|"offline",
    "latest_version", "latest_tag", "current_version", "repo",
    "message": English text}.
    """
    current = read_version(root)["version"]
    repo_url = read_update_repo_url(root)
    used_default = False
    if not repo_url:
        repo_url = "https://github.com/" + DEFAULT_REPO
        used_default = True
    parsed = parse_repo_url(repo_url)
    if not parsed:
        return {"status": "offline", "latest_version": "",
                "latest_tag": "", "current_version": current,
                "repo": repo_url,
                "message": "The stored GitHub URL is invalid; check the "
                           "Updates section in the app."}
    owner, repo = parsed
    release, err = github_latest_release(owner, repo, http_get=http_get)
    if release is None:
        return {"status": "offline", "latest_version": "",
                "latest_tag": "", "current_version": current,
                "repo": owner + "/" + repo,
                "message": "Update check failed (no internet or GitHub "
                           "unreachable): %s" % (err or "",)}
    latest_tag = str(release.get("tag_name") or "").strip()
    if not latest_tag:
        return {"status": "offline", "latest_version": "",
                "latest_tag": "", "current_version": current,
                "repo": owner + "/" + repo,
                "message": "Could not read the GitHub response."}
    latest = latest_tag
    newer = ver_tuple(latest) > ver_tuple(current)
    note = ""
    if used_default:
        note = " (No update source was configured in the app; the default repo was used.)"
    if newer:
        message = ("New version %s is out (current version %s). Install it "
                   "from inside the app; after signing in as admin, open "
                   "the Updates section.%s"
                   % (fa_digits(latest), fa_digits(current), note))
        return {"status": "available", "latest_version": latest,
                "latest_tag": latest_tag, "current_version": current,
                "repo": owner + "/" + repo, "message": message}
    return {"status": "current", "latest_version": latest,
            "latest_tag": latest_tag, "current_version": current,
            "repo": owner + "/" + repo,
            "message": "Version %s is the latest.%s"
                       % (fa_digits(current), note)}


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

def is_admin():
    """True when this process runs elevated (Windows) / as root (POSIX)."""
    if is_windows():
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def open_in_browser(port):
    """Open http://localhost:<port> in the default browser (like :OPEN)."""
    url = "http://localhost:%d" % int(port)
    try:
        webbrowser.open(url)
        return True, "Opened %s in the browser." % url
    except Exception as exc:  # noqa: BLE001 - report, don't raise
        return False, "Could not open the browser: %s" % (exc,)
