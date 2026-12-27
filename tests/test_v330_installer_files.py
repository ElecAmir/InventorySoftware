# -*- coding: utf-8 -*-
"""v3.3.0 regression: the installer build gate + the updater's source list.

Bug A (build_windows.bat): step [1/5] checked the literal ``AppVersion=3.3.0``
in InventoryProject.iss, but no line in the .iss contains it — line 119 is
``#define AppVersion "3.3.0"`` and line 124 is ``AppVersion={#AppVersion}``.
On Windows the build failed with "ERROR: AppVersion in InventoryProject.iss
is not 3.3.0" even though everything was correct. The bat now uses a findstr
regex that matches the real #define line; this test reads the bat, extracts
that pattern, and asserts it matches exactly the #define line in the .iss
(and nothing else).

Bug B (tools/update/installer.py): SOURCE_EXTENSIONS had no ``.iss`` or
``.pyw``, so copy_sources silently dropped tools/build/InventoryProject.iss
and tools/control_panel/control_panel.pyw on every in-app update. These
tests assert both extensions are listed, and that every file shipped under
tools/control_panel/ and tools/build/ has an extension the updater copies
(and none is a protected name).
"""

import os
import re
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")

sys.path.insert(0, os.path.join(ROOT, "tools", "update"))

import installer  # noqa: E402

BAT = os.path.join(ROOT, "tools", "build", "build_windows.bat")
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")
VERSION_JSON = os.path.join(ROOT, "app", "version.json")

# v3.4.0: this file is the 3.3.0 regression test, but the AppVersion gate
# it checks now guards the CURRENT version (3.4.0), not 3.3.0 -- the
# gate must always match whatever version.json says. Read it, don't
# hardcode it.
import json as _json
with open(VERSION_JSON, encoding="utf-8") as _fh:
    EXPECTED_VERSION = _json.load(_fh)["version"]

# Every deliverable file 3.3.0 added, with the extension it must survive on.
NEW_DELIVERABLES = {
    "tools/control_panel/control_panel.pyw": ".pyw",
    "tools/control_panel/panel.py": ".py",
    "tools/control_panel/panel_logic.py": ".py",
    "tools/build/InventoryProject.iss": ".iss",
    "tools/build/build_windows.bat": ".bat",
    "tools/build/README.md": ".md",
    "tools/build/launch_control_panel.bat": ".bat",
    "tools/build/open_app.bat": ".bat",
    "tests/test_control_panel.py": ".py",
}


def test_iss_and_pyw_in_source_extensions():
    assert ".iss" in installer.SOURCE_EXTENSIONS
    assert ".pyw" in installer.SOURCE_EXTENSIONS


def test_every_new_deliverable_extension_in_source_extensions():
    for rel, ext in NEW_DELIVERABLES.items():
        assert os.path.isfile(os.path.join(ROOT, rel)), rel
        assert ext in installer.SOURCE_EXTENSIONS, rel
        assert os.path.basename(rel) not in installer.PROTECTED_NAMES, rel


def test_every_file_under_new_tool_dirs_survives_update():
    """Walk tools/control_panel/ and tools/build/ (except output/ and
    __pycache__): every file must have an extension in SOURCE_EXTENSIONS,
    or it is silently dropped by copy_sources on update."""
    # v3.4.0: the bundled Python installer is install-time-only payload
    # (.exe, deliberately NOT a source extension -- the updater must never
    # deliver it). It is the only file allowed to skip the updater here.
    skipped = []
    for sub in ("tools/control_panel", "tools/build"):
        base = os.path.join(ROOT, sub)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames
                           if d not in ("output", "__pycache__")]
            for name in filenames:
                rel = os.path.relpath(os.path.join(dirpath, name), ROOT)
                ext = os.path.splitext(name)[1]
                assert name not in installer.PROTECTED_NAMES, rel
                if name == "python-3.14.10-amd64.exe":
                    skipped.append(rel.replace("\\", "/"))
                    continue
                assert ext in installer.SOURCE_EXTENSIONS, (
                    "%s (extension %r) is not in SOURCE_EXTENSIONS and "
                    "would be dropped by the updater" % (rel, ext))
    assert skipped == ["tools/build/python-3.14.10-amd64.exe"], skipped


def test_bat_appversion_check_literal_matches_iss():
    bat = open(BAT, encoding="utf-8").read()
    # The old broken literal must be gone.
    assert "AppVersion=" + EXPECTED_VERSION not in bat
    # 3.5.3 moved the gate to PowerShell (version.json is the one source).
    # Pin that the pattern is built from the runtime VERSION and checks the
    # .iss default with the same meaning as before.
    assert "Select-String -LiteralPath 'tools\\build\\InventoryProject.iss'" in bat
    assert "'#define AppVersion .'" in bat
    assert "[regex]::Escape('!VERSION!')" in bat
    pattern = r"#define AppVersion ." + re.escape(EXPECTED_VERSION) + ".$"
    iss_text = open(ISS, encoding="utf-8").read().splitlines()
    hits = [ln.strip() for ln in iss_text if re.search(pattern, ln)]
    assert hits == ['#define AppVersion "%s"' % EXPECTED_VERSION], hits
    # Negative controls: a wrong version, and the AppVersion={#AppVersion}
    # line, must not satisfy the gate.
    assert not re.search(pattern, '#define AppVersion "9.9.9"')
    assert not re.search(pattern, "AppVersion={#AppVersion}")


def test_bat_version_json_check_reads_the_same_source():
    bat = open(BAT, encoding="utf-8").read()
    # The version comes from version.json itself (no hardcoded literal to
    # drift), and the .iss default is checked against that same value.
    assert "ConvertFrom-Json).version" in bat
    assert "app\\version.json" in bat
    assert EXPECTED_VERSION == _json.load(
        open(VERSION_JSON, encoding="utf-8"))["version"]
