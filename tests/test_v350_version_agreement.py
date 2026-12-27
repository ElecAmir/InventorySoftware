# -*- coding: utf-8 -*-
"""v3.5.2 -- version agreement everywhere + stage test files present.

MINOR release: substitutes (Stage A/B), supply requests (Stage C),
Purchase Management tab (Stage D). Pins the 3.6.3 version/label in
version.json, the .iss, the bat gates, the badge, the build README and
the launcher headers, with no stale 3.4.4 refs in the bumped files
(same shape as the 3.4.3 (e) test); and pins that the four stage test
files exist, so a later bump cannot silently drop a stage's coverage.
"""

import json
import os

ROOT = os.path.join(os.path.dirname(__file__), "..")
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")
BUILD_BAT = os.path.join(ROOT, "tools", "build", "build_windows.bat")
SETUP_VENV_BAT = os.path.join(ROOT, "tools", "build", "setup_venv.bat")
LAUNCH_BAT = os.path.join(ROOT, "tools", "build",
                          "launch_control_panel.bat")
OPEN_APP_BAT = os.path.join(ROOT, "tools", "build", "open_app.bat")
VERSION_JSON = os.path.join(ROOT, "app", "version.json")
INDEX_HTML = os.path.join(ROOT, "app", "frontend", "index.html")
BUILD_README = os.path.join(ROOT, "tools", "build", "README.md")

EXPECTED_VERSION = "3.8.22"
EXPECTED_LABEL = "3.8.22"


def _text(path):
    return open(path, encoding="utf-8").read()


def test_version_agreement_351_everywhere():
    data = json.load(open(VERSION_JSON, encoding="utf-8"))
    assert data["version"] == EXPECTED_VERSION, data
    assert data["label"] == EXPECTED_LABEL, data
    assert data["shell"] == 102, data
    assert data["backupVersion"] == 4, data
    iss = _text(ISS)
    assert '#define AppVersion "3.8.22"' in iss
    for bat in (BUILD_BAT, SETUP_VENV_BAT):
        assert EXPECTED_VERSION in _text(bat), bat
    assert "InventoryProject-Setup-!VERSION!.exe" in _text(BUILD_BAT)
    assert EXPECTED_LABEL in _text(INDEX_HTML)
    readme = _text(BUILD_README)
    assert "3.8.22" in readme
    assert "InventoryProject-Setup-3.8.22.exe" in readme
    assert "InventoryProject-Setup-3.8.22.exe" in _text(LAUNCH_BAT)
    assert "InventoryProject-Setup-3.8.22.exe" in _text(OPEN_APP_BAT)
    # No stale 3.4.4 current-version refs remain in the bumped files
    # (history lines in VERSIONING.md / older test docstrings keep
    # their own 3.4.4 mentions and are out of scope here).
    for path in (VERSION_JSON, BUILD_BAT, SETUP_VENV_BAT,
                 LAUNCH_BAT, OPEN_APP_BAT, BUILD_README):
        assert "3.4.4" not in _text(path), path
        assert "۳٫۴٫۴" not in _text(path), path
    # The .iss keeps two historical "v3.4.4:" annotations (the desktop-icon
    # question, added in 3.4.4); everything else in it must be 3.6.3.
    iss_no_hist = "\n".join(ln for ln in _text(ISS).splitlines()
                             if "v3.4.4:" not in ln)
    assert "3.4.4" not in iss_no_hist, ISS
    assert "۳٫۴٫۴" not in _text(ISS), ISS
    assert "۳٫۴٫۴" not in _text(INDEX_HTML)


def test_stage_test_files_present():
    stages = ("test_substitutes_v350.py",
              "test_substitutes_stage_b_v350.py",
              "test_supply_requests_v350.py",
              "test_purchase_v350.py")
    for name in stages:
        path = os.path.join(os.path.dirname(__file__), name)
        assert os.path.isfile(path), "stage test missing: %s" % name
