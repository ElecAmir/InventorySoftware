# -*- coding: utf-8 -*-
"""v3.5.3 -- installer/update hardening regressions.

Pins the fixes that only show up on Windows:
  - the in-app updater refuses a release whose requirements.txt changed
    (it copies source files but never rebuilds venv);
  - wheels/ is protected from the update wipe (the code-only zip has no
    wheels, so its README/SHA256SUMS used to disappear);
  - is_port_free never reports an active listener as free, even when the
    listener set SO_REUSEADDR (Python's HTTPServer does; on Windows a
    second bind then SUCCEEDS -- the Linux-only test run hid this).
"""

import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "tools", "update"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "tools", "control_panel"))

import installer  # noqa: E402
import panel_logic  # noqa: E402


def _write_requirements(root, text):
    os.makedirs(os.path.join(root, "app"), exist_ok=True)
    with open(os.path.join(root, "app", "requirements.txt"), "w",
              encoding="utf-8") as fh:
        fh.write(text)


def test_requirements_changed_false_when_identical(tmp_path):
    install = tmp_path / "install"
    stage = tmp_path / "stage"
    _write_requirements(install, "fastapi==0.141.1\nuvicorn==0.52.4\n")
    _write_requirements(stage, "fastapi==0.141.1\nuvicorn==0.52.4\n")
    assert installer.requirements_changed(str(stage), str(install)) is False


def test_requirements_changed_true_when_a_pin_changes(tmp_path):
    install = tmp_path / "install"
    stage = tmp_path / "stage"
    _write_requirements(install, "fastapi==0.141.1\n")
    _write_requirements(stage, "fastapi==0.141.1\nhttpx==0.29.0\n")
    assert installer.requirements_changed(str(stage), str(install)) is True


def test_requirements_changed_missing_file_is_not_a_change(tmp_path):
    install = tmp_path / "install"
    stage = tmp_path / "stage"
    os.makedirs(stage / "app")
    _write_requirements(stage, "fastapi==0.141.1\n")
    # No local requirements.txt: nothing to compare against, don't block.
    assert installer.requirements_changed(str(stage), str(install)) is False


def test_wheels_is_protected_from_the_update_wipe():
    assert "wheels" in installer.PROTECTED_NAMES


def test_is_port_free_false_for_reuseaddr_listener():
    # HTTPServer sets allow_reuse_address (SO_REUSEADDR). On Windows the
    # old bind-only probe could bind the same port again and call it FREE.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        assert panel_logic.is_port_free(port) is False
        assert panel_logic.probe_port(None, port)["status"] != "FREE"
    finally:
        listener.close()


def test_is_port_free_true_for_unused_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    assert panel_logic.is_port_free(port) is True
