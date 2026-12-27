# -*- coding: utf-8 -*-
"""v3.6.2 -- uninstall actually leaves: server stopped, venv gone.

A server started from the install folder is a plain console
python process (panel -> venv python.exe -> uvicorn). Inno's
CloseApplications/RestartManager cannot close it, so before
3.6.2 the uninstall deleted the program files while the server
kept serving from the deleted tree, held venv\\Scripts\\python.exe
locked, and left venv + __pycache__ behind -- the uninstall
looked failed because, for everything still running, it had.

These tests pin the .iss side of the fix: CurUninstallStepChanged
stops exactly the python processes belonging to {app} before any
deletion, [UninstallDelete] removes venv and the bytecode caches
(neither is user data), and no [UninstallDelete] entry ever
targets the warehouse data (inventory.db, backups), which stays
behind by design.
"""
import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")


def _iss():
    return open(ISS, encoding="utf-8").read()


def _uninstall_delete_section():
    m = re.search(r"^\[UninstallDelete\](.*?)(?:^\[|\Z)",
                  _iss(), re.M | re.S)
    assert m, "InventoryProject.iss has no [UninstallDelete] section"
    return m.group(1)


def _uninstall_delete_names():
    return re.findall(r'Name:\s*"([^"]+)"', _uninstall_delete_section())


def test_uninstall_stops_this_installs_python_processes_first():
    iss = _iss()
    code = iss[iss.index("procedure CurUninstallStepChanged"):]
    code = code[:code.index("\nend;", code.index("Sleep"))]
    # Hooked into the uninstall step, before files are deleted.
    assert "CurUninstallStep = usUninstall" in code
    # Scoped to THIS install only: python names, {app} path filter;
    # the filter itself (name in python.exe/pythonw.exe) keeps the
    # uninstaller and the PowerShell helper out of the match.
    assert "Win32_Process" in code
    assert "'python.exe'" in code and "'pythonw.exe'" in code
    assert "ExecutablePath -like" in code
    assert "CommandLine -like" in code
    assert "ExpandConstant('{app}')" in code
    assert "Stop-Process" in code


def test_post_uninstall_removes_only_empty_dirs():
    iss = _iss()
    code = iss[iss.index("procedure CurUninstallStepChanged"):]
    # After deletion: empty app\/tools\{app} dirs left by Inno are
    # rmdir'd (rmdir fails harmlessly when the kept inventory.db
    # still lives there, so user data is safe).
    assert "usPostUninstall" in code
    assert "DirIsEmpty" in code
    assert "\\app'" in code and "rmdir" in code


def test_uninstall_deletes_venv_and_bytecode_caches():
    names = _uninstall_delete_names()
    assert "{app}\\venv" in names
    assert "{app}\\app\\__pycache__" in names
    assert "{app}\\tools\\control_panel\\__pycache__" in names


def test_uninstall_never_targets_warehouse_data():
    for name in _uninstall_delete_names():
        low = name.lower()
        if low.endswith(("inventory.db-wal", "inventory.db-shm")):
            continue  # dev-build sidecars, checked separately below
        assert "inventory.db" not in low, name
        assert "backup" not in low, name
        assert "_updates" not in low, name
        assert "port.txt" not in low, name


def test_dev_build_sidecars_only_in_the_shipdatabase_guard():
    section = _uninstall_delete_section()
    # The snapshot's -wal/-shm may be deleted ONLY in development
    # builds (ShipDatabase=1), where inventory.db itself is a
    # tracked install payload. In release builds the database and
    # its sidecars are user data and must stay.
    guard = section.index('#if ShipDatabase == "1"')
    for sidecar in ("inventory.db-wal", "inventory.db-shm"):
        at = section.index(sidecar)
        assert at > guard, sidecar
        assert 'inventory.db"' not in section[max(0, at - 60):at]
