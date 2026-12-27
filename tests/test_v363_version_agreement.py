# -*- coding: utf-8 -*-
"""v3.6.3 -- version agreement everywhere + fix test files present.

PATCH release: the control panel's log section is English now
(card titled "Events", Consolas, left-justified, no word
reordering or RTL marks) and every log-bound message from the
logic layer (start/stop, port, autostart + firewall note,
password, setup, update check, browser) is English too -- the
Persian visual-order tricks still read backwards on some
machines, so the problem was removed instead of patched again.
Pins the 3.6.3 version/label in version.json, the .iss, the bat
gates, the badge, the build README and the launcher headers,
with no stale 3.6.2 current-version refs in the bumped files
(same shape as the 3.6.2 agreement test); and pins that the
3.6.3 fix test file exists, so a later bump cannot silently drop
its coverage. The 3.6.2/3.6.1/3.6.0/3.5.2 fix test files and the
3.5.1/3.5.0 stage test files are still present too.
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


def test_version_agreement_363_everywhere():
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
    # No stale 3.6.2 current-version refs remain in the bumped files
    # (BUILD_README keeps a "تغییرات 3.6.2" history section and the .iss
    # keeps 3.6.x history comments, so those two files -- and
    # index.html, whose feature comments stay -- are checked for the
    # CURRENT version above, not for the absence of 3.6.2; history
    # lines in VERSIONING.md / older test docstrings and the "v3.6.2"
    # fix-test file names keep their own mentions and are out of
    # scope here).
    for path in (VERSION_JSON, BUILD_BAT, SETUP_VENV_BAT,
                 LAUNCH_BAT, OPEN_APP_BAT):
        assert "3.6.2" not in _text(path), path
        assert "۳٫۶٫۲" not in _text(path), path


def test_fix_test_files_present():
    fixes = ("test_v363_events_english.py",
             "test_v363_version_agreement.py")
    for name in fixes:
        path = os.path.join(os.path.dirname(__file__), name)
        assert os.path.isfile(path), "3.6.3 test missing: %s" % name
    older = ("test_v362_uninstall.py",
             "test_v362_version_agreement.py",
             "test_v361_rtl_log.py",
             "test_v361_version_agreement.py",
             "test_v360_font_digits.py",
             "test_v360_version_agreement.py",
             "test_v352_vendor_tool.py",
             "test_v352_version_agreement.py",
             "test_v351_needs_sort.py",
             "test_v351_bat_bom.py",
             "test_v351_version_agreement.py",
             "test_substitutes_v350.py",
             "test_substitutes_stage_b_v350.py",
             "test_supply_requests_v350.py",
             "test_purchase_v350.py")
    for name in older:
        path = os.path.join(os.path.dirname(__file__), name)
        assert os.path.isfile(path), "older test missing: %s" % name
