# -*- coding: utf-8 -*-
"""English startup banner + port-in-use guard (v3.8.22).

Persian text does not render in the Windows server console, so every
line here is plain English. Shared by tools/server/run_server.py (the
launcher behind server.bat, the control panel and the scheduled task)
and by `python app/main.py` direct runs.

Why: on 2026-12-25 the previous version's server was still listening
on the configured port, so the browser kept showing the old version
even though the new files were installed correctly. The banner names
the version/port/URL that actually started, and a second instance on
an occupied port now stops with a clear message instead of a raw
traceback (or silence).
"""
import errno
import json
import os
import socket
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))


def app_version(app_dir=None):
    """Version string from app/version.json; 'unknown' if unreadable."""
    try:
        with open(os.path.join(app_dir or APP_DIR, "version.json"),
                  encoding="utf-8") as fh:
            return str(json.load(fh).get("version") or "unknown")
    except Exception:
        return "unknown"


def banner_lines(version, port):
    return [
        "=" * 60,
        "Inventory Project v%s" % version,
        "Port: %d" % port,
        "Open in browser: http://localhost:%d" % port,
        "=" * 60,
    ]


def port_in_use_lines(port):
    return [
        "=" * 60,
        "ERROR: Port %d is already in use." % port,
        "Another server instance is probably already running",
        "(for example, the previous version's server).",
        "Close that server first, then run this one again.",
        "This instance was NOT started.",
        "=" * 60,
    ]


def port_is_free(host, port):
    """True when nothing is listening on host:port.

    SO_REUSEADDR is set on POSIX only: there it lets a just-stopped
    server's TIME_WAIT sockets pass (uvicorn would bind fine), while
    an active listener still blocks. On Windows SO_REUSEADDR would
    allow binding over a live listener, so it must stay off there.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def is_address_in_use(exc):
    return getattr(exc, "errno", None) in (
        errno.EADDRINUSE, 10048)  # POSIX / WSAEADDRINUSE


def emit(lines, stream=None, log_path=None):
    """Print lines to the console and, when given, append to the log
    file (the control panel launches the server with stdout discarded,
    so logs/server.log is where its Events trail can see them)."""
    text = "\n".join(lines) + "\n"
    out = stream if stream is not None else sys.stdout
    try:
        out.write(text)
        out.flush()
    except Exception:
        pass
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(text)
        except OSError:
            pass


def check_port_or_report(host, port, log_path=None):
    """Print the port-in-use message and return False when occupied."""
    if port_is_free(host, port):
        return True
    emit(port_in_use_lines(port), stream=sys.stderr, log_path=log_path)
    return False
