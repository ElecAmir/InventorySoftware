# -*- coding: utf-8 -*-
"""v3.4.3 -- full install-chain review after the three live 3.4.2 bugs.

3.4.2 shipped three bugs that only showed up on the user's real Windows
machine (ISCC.exe is Windows-only, and none of them shows up on Linux),
so 3.4.3 re-reviews the WHOLE install chain instead of patching one
file: the .iss, build_windows.bat, setup_venv.bat, server.bat [6],
launch_control_panel.bat and open_app.bat.

What these tests pin down:

  (a) the bat-parens scanner, extended to ALL five .bat files in the
      install chain. The v3.4.2 scanner (test_v342_bat_parens) counted
      parens on EVERY line, echo lines included -- good enough for
      build_windows.bat, but it FALSE-POSITIVES on two legal shapes
      that exist in this chain: a top-level echo line whose TEXT
      contains an unmatched paren, split across two echo lines
      (server.bat's "(Neither ..." / "... newer.)" and
      launch_control_panel.bat's "(setup.exe installs Python 3.14.10"
      / "... is found)"). In cmd, echo text parens are literal text:
      a top-level echo never opens or closes a block, so the v2
      scanner below drives block depth ONLY from non-echo lines
      (REM lines are skipped, as before). The v2 scanner must still
      flag the four ORIGINAL unescaped setup_venv.bat lines inside a
      block, and pass on all five fixed files.
  (b) server.bat [6]: SETUP_CMD is stored QUOTED (a path with spaces,
      e.g. C:\\Program Files\\..., must survive %SETUP_CMD% expansion)
      and the pip step is offline-first (wheels check before the
      online retry, :SETUP_DEPS_DONE label present).
  (c) the .iss declares ArchitecturesInstallIn64BitMode=x64compatible
      and does NOT contain SetupArchitecture (the 64-bit install mode
      must be explicit; a stray SetupArchitecture line would be the
      wrong directive for this).
  (d) setup_venv.bat step 1(d): the %ProgramFiles%\\Python* search
      exists, gated by tools\\check_python.py (the first Python found
      must pass the >= 3.10 gate before it is used).
  (e) version agreement for 3.6.3 everywhere (version.json / .iss /
      bat gates / badge / build README / launcher headers).

Every check is a pure function of lines/text, so each one is ALSO run
against a reconstructed pre-fix snippet -- and must FAIL there. That
is the proof the test catches the bug it pins, not just the fixed file.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_v342_bat_parens import (  # noqa: E402
    OLD_UNESCAPED_LINES as V342_OLD_LINES,
    scan_bat_lines as scan_bat_lines_v1)

ROOT = os.path.join(os.path.dirname(__file__), "..")
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")
BUILD_BAT = os.path.join(ROOT, "tools", "build", "build_windows.bat")
SETUP_VENV_BAT = os.path.join(ROOT, "tools", "build", "setup_venv.bat")
SERVER_BAT = os.path.join(ROOT, "server.bat")
LAUNCH_BAT = os.path.join(ROOT, "tools", "build",
                          "launch_control_panel.bat")
OPEN_APP_BAT = os.path.join(ROOT, "tools", "build", "open_app.bat")
VERSION_JSON = os.path.join(ROOT, "app", "version.json")
INDEX_HTML = os.path.join(ROOT, "app", "frontend", "index.html")
BUILD_README = os.path.join(ROOT, "tools", "build", "README.md")

ALL_BATS = (BUILD_BAT, SETUP_VENV_BAT, SERVER_BAT, LAUNCH_BAT,
            OPEN_APP_BAT)

EXPECTED_VERSION = "3.8.22"
EXPECTED_LABEL = "3.8.22"

# The four setup_venv.bat echo lines as they were BEFORE the 3.4.3 fix
# (unescaped parens inside parenthesised blocks).
SETUP_VENV_OLD_LINES = [
    r"  echo Creating the virtual environment (venv\)...",
    r"  echo OK: dependencies already installed in venv\ (uvicorn imports).",
    r"  echo Installing dependencies OFFLINE from wheels\ (no internet)...",
    r"  echo ERROR: Installing dependencies failed (offline and online).",
]

# The same four lines as they are in the fixed setup_venv.bat.
SETUP_VENV_FIXED_LINES = [
    r"  echo Creating the virtual environment ^(venv\^)...",
    r"  echo OK: dependencies already installed in venv\ ^(uvicorn imports^).",
    r"  echo Installing dependencies OFFLINE from wheels\ ^(no internet^)...",
    r"  echo ERROR: Installing dependencies failed ^(offline and online^).",
]

# KNOWN FALSE-POSITIVE SHAPE: top-level echo TEXT containing parens,
# split across two echo lines. Legal in cmd (echo text never opens a
# block), so the scanner must NOT flag these.
FALSE_POSITIVE_ECHO_PAIRS = [
    # server.bat: the "Python is not installed" error.
    [r"echo ERROR: (Neither `python` nor the `py` launcher was found, and the",
     r"echo ERROR:  usual install folders contain no Python 3.10 or newer.)"],
    # launch_control_panel.bat: the "Python was not found" error.
    [r"echo Reinstall Inventory Project (setup.exe installs Python 3.14.10",
     r"echo itself when none is found), or install Python 3.10 or newer"],
]


def _lines(path):
    return open(path, encoding="utf-8").read().splitlines()


def _text(path):
    return open(path, encoding="utf-8").read()


# ---------------------------------------------------------------------------
# (a) The v2 bat-parens scanner
# ---------------------------------------------------------------------------

def scan_bat_lines(lines):
    """Return (violations, final_depth). v2: block depth is driven ONLY
    by non-echo lines; REM lines are skipped entirely.

    violations: [(lineno, line)] for echo lines inside a block
    (depth > 0) that contain an unescaped ( or ). A character is
    escaped when preceded by ^ (the ^ itself is consumed, so ^^(
    is handled too). Echo lines never change depth: their parens are
    literal text in cmd, so a top-level echo may contain ( or ) --
    even an unmatched one split across two echo lines -- without
    opening or closing a block.
    """
    depth = 0
    violations = []
    for lineno, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        stripped = line.lstrip()
        if stripped.startswith("@"):
            stripped = stripped[1:]
        if stripped.upper().startswith("REM") and (
                len(stripped) == 3 or stripped[3] in " \t"):
            continue
        is_echo = stripped.lower().startswith("echo") and (
            len(stripped) == 4 or stripped[4] in " \t")
        unescaped = []
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "^":
                i += 2
                continue
            if ch in "()":
                unescaped.append(ch)
            i += 1
        if is_echo:
            if depth > 0 and unescaped:
                violations.append((lineno, line))
            # echo text parens never change depth -- see module docstring.
        else:
            for ch in unescaped:
                depth += 1 if ch == "(" else -1
    return violations, depth


def test_all_five_bats_have_no_unescaped_parens_in_blocks():
    for bat in ALL_BATS:
        violations, depth = scan_bat_lines(_lines(bat))
        assert violations == [], (bat, violations)
        assert depth == 0, (bat, "unbalanced blocks, final depth %d" % depth)


def test_scanner_catches_the_original_setup_venv_lines():
    # Proof the v2 scanner catches the 3.4.3 fix: the four original
    # setup_venv.bat lines, put back inside a block, must all be flagged.
    lines = (["if not exist \"%VENVPY%\" ("] + SETUP_VENV_OLD_LINES
             + ["  popd", "  exit /b 1", ")"])
    violations, depth = scan_bat_lines(lines)
    assert depth == 0, depth
    assert len(violations) == 4, violations
    assert [ln for ln, _ in violations] == [2, 3, 4, 5], violations


def test_scanner_still_catches_the_v342_build_windows_lines():
    # The v2 scanner must keep catching the v3.4.2 bug too (same proof
    # as test_v342_bat_parens, run through the new scanner).
    lines = (["if %WHEELCOUNT% LSS 22 ("] + V342_OLD_LINES
             + ["  popd", "  exit /b 1", ")"])
    violations, depth = scan_bat_lines(lines)
    assert depth == 0, depth
    assert len(violations) == 4, violations
    assert [ln for ln, _ in violations] == [2, 3, 4, 5], violations


def test_four_fixed_setup_venv_lines_present_escaped():
    bat = _text(SETUP_VENV_BAT)
    for line in SETUP_VENV_FIXED_LINES:
        assert line in bat, line
    # ... and the unescaped originals are gone.
    for line in SETUP_VENV_OLD_LINES:
        assert line not in bat, line


def test_top_level_echo_parens_are_not_flagged():
    # The known false-positive shape: top-level echo text containing
    # parens (even an unmatched pair split across two lines) is legal
    # and must pass.
    for pair in FALSE_POSITIVE_ECHO_PAIRS:
        violations, depth = scan_bat_lines(pair)
        assert violations == [], pair
        assert depth == 0, pair
    # The same shapes, verbatim from the real files, also pass when
    # scanned as part of the whole file (covered by
    # test_all_five_bats_..., but pin the exact lines here so a
    # regression cannot hide behind a passing whole-file scan).
    server = _lines(SERVER_BAT)
    assert any("(Neither `python`" in ln for ln in server)
    assert any("contain no Python 3.10 or newer.)" in ln for ln in server)
    launch = _lines(LAUNCH_BAT)
    assert any("(setup.exe installs Python 3.14.10" in ln for ln in launch)
    assert any("itself when none is found)" in ln for ln in launch)


def test_naive_scanner_would_flag_the_false_positive_shape():
    # Documents WHY the v2 rule exists: the v3.4.2 scanner (which
    # counts echo-line parens towards depth) flags the second line of
    # each pair -- extending it unchanged to all five bats would fail
    # on legal files. If this test ever stops failing on v1, the v2
    # distinction is no longer needed and the scanners can merge.
    for pair in FALSE_POSITIVE_ECHO_PAIRS:
        violations, _depth = scan_bat_lines_v1(pair)
        assert len(violations) == 1, (pair, violations)


def test_rem_lines_do_not_break_depth_counting():
    lines = [
        "REM   1) Checks: version.json says 3.4.3 (see README)",
        r"REM   C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "if errorlevel 1 (",
        "  echo ERROR: something",
        ")",
    ]
    violations, depth = scan_bat_lines(lines)
    assert violations == [], violations
    assert depth == 0, depth


# ---------------------------------------------------------------------------
# (b) server.bat [6]: quoted SETUP_CMD + offline-first pip
# ---------------------------------------------------------------------------

def server_setup_cmd_is_quoted(lines):
    """The %%D assignment of SETUP_CMD must store the path QUOTED:
    set "SETUP_CMD="%%D\\python.exe"" -- a path under Program Files
    (with a space) would break %SETUP_CMD% expansion unquoted."""
    hits = [ln for ln in lines
            if "SETUP_CMD=" in ln and "%%D" in ln]
    if len(hits) != 1:
        return False
    return hits[0].strip() == r'set "SETUP_CMD="%%D\python.exe""'


def server_pip_is_offline_first(lines):
    """The [6] pip step must be offline-first: a wheels if-block with
    the --no-index install, a goto to :SETUP_DEPS_DONE on success, and
    only then the plain online retry -- and the label must exist."""
    def _idx(pred):
        for i, ln in enumerate(lines):
            if pred(ln):
                return i
        return None
    wheels = _idx(lambda ln: "if exist" in ln and "wheels" in ln
                  and "*.whl" in ln)
    offline = _idx(lambda ln: "-m pip install" in ln
                   and "--no-index" in ln)
    goto = _idx(lambda ln: "goto SETUP_DEPS_DONE" in ln)
    online = _idx(lambda ln: "-m pip install" in ln
                  and "--no-index" not in ln
                  and "-r" in ln)
    label = _idx(lambda ln: ln.strip() == ":SETUP_DEPS_DONE")
    if None in (wheels, offline, goto, online, label):
        return False
    return wheels < offline < goto < online < label


def test_server_bat_setup_cmd_is_quoted():
    assert server_setup_cmd_is_quoted(_lines(SERVER_BAT))


def test_server_bat_setup_cmd_check_fails_on_prefixed_form():
    # Pre-fix reconstruction: the path stored UNQUOTED -- the check
    # must fail on it (a path with a space breaks %SETUP_CMD%).
    prefixed = [
        'set "SETUP_CMD=python"',
        'for /d %%D in ("%ProgramFiles%\\Python*") do (',
        '    if exist "%%D\\python.exe" (',
        '        "%%D\\python.exe" "%~dp0tools\\check_python.py" >nul 2>&1',
        '        if not errorlevel 1 (',
        '            set "SETUP_CMD=%%D\\python.exe"',
        '            goto SETUP_CHECK_VER',
        '        )',
        '    )',
        ')',
    ]
    assert server_setup_cmd_is_quoted(prefixed) is False


def test_server_bat_pip_is_offline_first():
    assert server_pip_is_offline_first(_lines(SERVER_BAT))


def test_server_bat_pip_check_fails_on_online_first_form():
    # Pre-fix reconstruction: online install first, no wheels block,
    # no :SETUP_DEPS_DONE label -- the check must fail on it.
    online_first = [
        'echo Installing server dependencies...',
        '"%~dp0venv\\Scripts\\python.exe" -m pip install -r "%~dp0app\\requirements.txt"',
        'if errorlevel 1 (',
        '    echo ERROR: Dependency installation failed.',
        '    pause',
        '    goto MENU',
        ')',
        'echo Setup complete.',
    ]
    assert server_pip_is_offline_first(online_first) is False
    # ... and on an offline block that is missing the DONE label.
    no_label = [
        'if exist "%~dp0wheels\\*.whl" (',
        '  "%~dp0venv\\Scripts\\python.exe" -m pip install --no-index --find-links "%~dp0wheels" -r "%~dp0app\\requirements.txt"',
        '  if not errorlevel 1 goto SETUP_DEPS_DONE',
        ')',
        '"%~dp0venv\\Scripts\\python.exe" -m pip install -r "%~dp0app\\requirements.txt"',
    ]
    assert server_pip_is_offline_first(no_label) is False


# ---------------------------------------------------------------------------
# (c) .iss: 64-bit install mode, explicit and only
# ---------------------------------------------------------------------------

def iss_arch_mode_ok(text):
    """ArchitecturesInstallIn64BitMode=x64compatible must be present
    and the (wrong-for-this-installer) SetupArchitecture directive
    must be absent."""
    return ("ArchitecturesInstallIn64BitMode=x64compatible" in text
            and "SetupArchitecture" not in text)


def test_iss_has_64bit_install_mode_and_no_setup_architecture():
    assert iss_arch_mode_ok(_text(ISS))


def test_iss_arch_check_fails_on_prefixed_forms():
    # Pre-fix reconstruction 1: the line simply absent.
    text = _text(ISS)
    without = text.replace(
        "ArchitecturesInstallIn64BitMode=x64compatible\n", "")
    assert without != text  # the line was really there to remove
    assert iss_arch_mode_ok(without) is False
    # Pre-fix reconstruction 2: the wrong directive instead.
    wrong = text.replace(
        "ArchitecturesInstallIn64BitMode=x64compatible",
        "SetupArchitecture=x64")
    assert iss_arch_mode_ok(wrong) is False


# ---------------------------------------------------------------------------
# (d) setup_venv.bat step 1(d): Program Files search, version-gated
# ---------------------------------------------------------------------------

def setup_venv_step_1d_ok(lines):
    """Step 1(d) must exist: a for /d loop over %ProgramFiles%\\Python*
    whose candidates are run through tools\\check_python.py before the
    first passing one is stored in PYCMD."""
    start = None
    for i, ln in enumerate(lines):
        if "for /d" in ln and "%ProgramFiles%\\Python*" in ln:
            start = i
            break
    if start is None:
        return False
    window = lines[start:start + 12]
    joined = "\n".join(window)
    return ("check_python.py" in joined
            and 'set "PYCMD="%%D\\python.exe""' in joined)


def test_setup_venv_step_1d_program_files_search():
    assert setup_venv_step_1d_ok(_lines(SETUP_VENV_BAT))


def test_setup_venv_step_1d_check_fails_without_the_loop():
    # Pre-fix reconstruction: step 1(d) missing entirely (only the
    # bundled-Python / PATH / py-launcher lookups remain).
    without_loop = [
        'if exist "%LOCALAPPDATA%\\Programs\\Python\\Python314\\python.exe" (',
        '  set "PYCMD=\\"%LOCALAPPDATA%\\Programs\\Python\\Python314\\python.exe\\""',
        '  goto :have_python',
        ')',
        'where python.exe >nul 2>&1',
        'if not errorlevel 1 (',
        '  set "PYCMD=python"',
        '  goto :have_python',
        ')',
        'echo ERROR: No Python 3.10 or newer was found on this computer.',
    ]
    assert setup_venv_step_1d_ok(without_loop) is False
    # ... and on a loop that is NOT gated by check_python.py (any
    # python.exe under Program Files would be trusted blindly).
    ungated = [
        'for /d %%D in ("%ProgramFiles%\\Python*") do (',
        '  if exist "%%D\\python.exe" (',
        '      set "PYCMD="%%D\\python.exe""',
        '      goto :have_python',
        '  )',
        ')',
    ]
    assert setup_venv_step_1d_ok(ungated) is False


# ---------------------------------------------------------------------------
# (e) Version agreement for 3.6.3 everywhere
# ---------------------------------------------------------------------------

def test_version_agreement_352_everywhere():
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
    assert "3.6.3" in readme
    assert "InventoryProject-Setup-3.8.22.exe" in readme
    # The launcher headers name the setup.exe that installs them.
    assert "InventoryProject-Setup-3.8.22.exe" in _text(LAUNCH_BAT)
    assert "InventoryProject-Setup-3.8.22.exe" in _text(OPEN_APP_BAT)
    # No stale 3.4.4 current-version refs remain in the bumped files
    # (history lines in VERSIONING.md / older test docstrings keep
    # their own 3.4.3 mentions and are out of scope here).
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
