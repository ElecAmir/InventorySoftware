# -*- coding: utf-8 -*-
"""v3.5.1 -- make_license.bat: UTF-8 BOM + quoted `py -3` (Fix 2).

Two live bugs in tools/licensing/make_license.bat, both hit by the user
on his real Windows machine on 2026-12-06 (double-clicking the bat
never opened the vendor tool):

  (1) The file started with a UTF-8 BOM (ef bb bf). cmd.exe does not
      skip a BOM, so it read the first line as the command name
      `\u0686\u06cc\u069a@echo` ("'@echo' is not recognized...") and
      `@echo off` never ran. It was the ONLY bat in the project with
      a BOM -- server.bat and tools/build/*.bat all start with `@ec`.
  (2) The bat did `set "PY=py -3"` and later invoked `"%PY%"`.
      Quoting `py -3` makes cmd look for an executable literally
      named `py -3` ('"py -3"' is not recognized...). The quoted-args
      pattern existed ONLY in this bat: server.bat's SETUP_CMD and
      setup_venv.bat's PYCMD also hold `py -3`, but both are invoked
      UNQUOTED (`%SETUP_CMD%` / `%PYCMD%`), which is correct, and
      launch_control_panel.bat uses unquoted `py.exe -3` -- also
      correct. None of those are touched here.

The fix: rewrite the bat WITHOUT the BOM (UTF-8 without BOM, like
every other bat) and drop the `-3` (`set "PY=py"` -- the py
launcher's default is the newest installed Python; his is 3.14,
the tool needs >= 3.10), keeping the `"%PY%"` quoting valid for
all three cases (quoted venv path with spaces, `"py"`, `"python"`).
Nothing else in the file changed: same lookup order (venv -> py ->
python), same Persian error text, same `chcp 65001`, same
`cd /d "%~dp0"`, same final `if errorlevel 1 pause`, CRLF kept.

What these tests pin down:
  - no .bat anywhere in the project tree starts with a UTF-8 BOM;
  - no bat invokes a quoted variable (`"%VAR%"`) whose value in the
    same file can be a command plus arguments (a bare command word
    followed by more text -- e.g. `py -3`). Path values (with or
    without spaces, env vars, or %-substitutions) are NOT flagged;
  - both scanners flag the ORIGINAL make_license.bat (embedded below
    byte-for-byte, and re-checked against the saved copy at
    /tmp/v351-make_license-orig.bat when it still exists) -- proof
    they catch both defects;
  - the fixed make_license.bat itself is BOM-free, CRLF, keeps the
    lookup order and the `"%PY%"` invocation, and assigns PY only
    bare names / bare paths.

The bat itself cannot be executed in this sandbox (no cmd.exe);
these tests are byte-level + static. A Windows double-click run
is still the final proof on his machine.
"""

import os
import re

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MAKE_LICENSE_BAT = os.path.join(ROOT, "tools", "licensing", "make_license.bat")

# The original make_license.bat, byte-for-byte as it was before the
# 3.5.1 fix (BOM + `set "PY=py -3"`). Saved from the working copy
# before rewriting; also kept at /tmp/v351-make_license-orig.bat.
ORIGINAL_MAKE_LICENSE_BAT = b'\xef\xbb\xbf@echo off\r\nREM Launcher for the vendor license tool (v81). Double-click to run.\r\nREM \xd8\xa7\xd8\xa8\xd8\xb2\xd8\xa7\xd8\xb1 \xd8\xb5\xd8\xaf\xd9\x88\xd8\xb1 \xd9\x84\xd8\xa7\xdb\x8c\xd8\xb3\xd9\x86\xd8\xb3 \xd8\xb1\xd8\xa7 \xd8\xa8\xd8\xa7\xd8\xb2 \xd9\x85\xdb\x8c\xe2\x80\x8c\xda\xa9\xd9\x86\xd8\xaf\xd8\x9b \xd8\xa8\xd8\xb1\xd8\xa7\xdb\x8c \xd8\xa7\xd8\xac\xd8\xb1\xd8\xa7 \xd8\xaf\xd9\x88\xd8\xa8\xd8\xa7\xd8\xb1 \xda\xa9\xd9\x84\xdb\x8c\xda\xa9 \xda\xa9\xd9\x86\xdb\x8c\xd8\xaf.\r\nchcp 65001 >nul\r\ncd /d "%~dp0"\r\nset "PY="\r\nif exist "%~dp0..\\..\\venv\\Scripts\\python.exe" set "PY=%~dp0..\\..\\venv\\Scripts\\python.exe"\r\nif not defined PY (\r\n  py -3 -c "import sys; sys.exit(0)" >nul 2>&1\r\n  if not errorlevel 1 set "PY=py -3"\r\n)\r\nif not defined PY (\r\n  python --version >nul 2>&1\r\n  if not errorlevel 1 set "PY=python"\r\n)\r\nif not defined PY (\r\n  echo ERROR: Python \xd9\xbe\xdb\x8c\xd8\xaf\xd8\xa7 \xd9\x86\xd8\xb4\xd8\xaf. \xd9\xbe\xd8\xa7\xdb\x8c\xd8\xaa\xd9\x88\xd9\x86 3.10 \xdb\x8c\xd8\xa7 \xd8\xac\xd8\xaf\xdb\x8c\xd8\xaf\xd8\xaa\xd8\xb1 \xd8\xb1\xd8\xa7 \xd9\x86\xd8\xb5\xd8\xa8 \xda\xa9\xd9\x86\xdb\x8c\xd8\xaf.\r\n  pause\r\n  exit /b 1\r\n)\r\n"%PY%" "%~dp0vendor_tool.py"\r\nif errorlevel 1 pause\r\n'

UTF8_BOM = b"\xef\xbb\xbf"

# `set "VAR=value"` / `set VAR=value`, allowing an optional `if ...`
# prefix on the same line (e.g. `if exist ... set "PY=..."`).
_SET_RE = re.compile(
    r'^\s*(?:if\b.*\s)?set\s+"?([A-Za-z_][A-Za-z0-9_]*)="?(.*?)"?\s*$',
    re.IGNORECASE,
)
# A quoted-variable use: "%VAR%" anywhere on a line.
_QUOTED_VAR_RE = re.compile(r'"%([A-Za-z_][A-Za-z0-9_]*)%"')
# A value that looks like `command args`: a bare command word (no %,
# no path characters, no quotes) followed by whitespace and more text.
# Paths -- `C:\\Program Files\\...`, `%ProgramFiles(x86)%\\Inno
# Setup 6\\ISCC.exe`, `%~dp0..\\..\\venv\\Scripts\\python.exe`
# -- and %-substitutions such as `%CHOICE: =%` never match this.
_CMD_PLUS_ARGS_RE = re.compile(r"^[^%\"\\/:\s][^%\"\\/:]*\s+\S")


def iter_bat_files(root=ROOT):
    """Every .bat under the project tree (nothing skipped)."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            if name.lower().endswith(".bat"):
                found.append(os.path.join(dirpath, name))
    return found


def check_bom(data):
    """True when the file bytes start with a UTF-8 BOM."""
    return data[:3] == UTF8_BOM


def scan_quoted_arg_vars(text):
    """Return [(var, value, lineno)] for quoted-variable invocations
    whose variable is ever assigned a command-plus-arguments value
    in the same file.

    Only variables actually used as `"%VAR%"` are checked, and only
    their `set` assignments in the same file count. A variable that
    is invoked unquoted (`%VAR%`, as server.bat does with SETUP_CMD
    and setup_venv.bat does with PYCMD) is intentionally NOT checked:
    `py -3` in an unquoted invocation is a valid cmd command line.
    """
    quoted_vars = set()
    assignments = {}  # var -> [(value, lineno)]
    for lineno, line in enumerate(text.splitlines(), 1):
        for var in _QUOTED_VAR_RE.findall(line):
            quoted_vars.add(var.upper())
        m = _SET_RE.match(line)
        if m:
            var, value = m.group(1).upper(), m.group(2)
            assignments.setdefault(var, []).append((value, lineno))
    violations = []
    for var in sorted(quoted_vars):
        for value, lineno in assignments.get(var, []):
            stripped = value.strip().strip('"').strip()
            if _CMD_PLUS_ARGS_RE.match(stripped):
                violations.append((var, value, lineno))
    return violations


def test_no_bat_starts_with_utf8_bom():
    offenders = [p for p in iter_bat_files() if check_bom(open(p, "rb").read())]
    assert not offenders, (
        "bat file(s) start with a UTF-8 BOM (cmd.exe reads the BOM as "
        "part of the first command name): %s"
        % ", ".join(os.path.relpath(p, ROOT) for p in offenders)
    )


def test_no_quoted_variable_holds_command_plus_args():
    offenders = []
    for path in iter_bat_files():
        text = open(path, encoding="utf-8").read()
        for var, value, lineno in scan_quoted_arg_vars(text):
            offenders.append(
                '%s:%d: "%%%s%%" is invoked quoted but %s is assigned '
                "'%s' (command plus arguments)"
                % (os.path.relpath(path, ROOT), lineno, var, var, value)
            )
    assert not offenders, "; ".join(offenders)


def _original_bytes():
    """The saved pre-fix copy when it still exists, else the embedded
    byte-for-byte copy. The two must agree when both are present."""
    saved = "/tmp/v351-make_license-orig.bat"
    if os.path.exists(saved):
        saved_bytes = open(saved, "rb").read()
        assert saved_bytes == ORIGINAL_MAKE_LICENSE_BAT, (
            "saved original at %s differs from the embedded copy" % saved
        )
        return saved_bytes
    return ORIGINAL_MAKE_LICENSE_BAT


def test_scanner_flags_original_make_license_bom():
    assert check_bom(_original_bytes()), (
        "BOM check did not flag the original make_license.bat"
    )


def test_scanner_flags_original_make_license_quoted_args():
    text = _original_bytes().decode("utf-8-sig")
    violations = scan_quoted_arg_vars(text)
    assert violations, (
        "quoted-args scanner did not flag the original make_license.bat"
    )
    assert ("PY", "py -3", 10) in violations, (
        "expected ('PY', 'py -3', 10), got %r" % (violations,)
    )


def test_fixed_make_license_bat_bytes_and_lookup_order():
    data = open(MAKE_LICENSE_BAT, "rb").read()
    assert not check_bom(data), "fixed make_license.bat still has a BOM"
    assert data[:3] == b"@ec", "fixed bat must start with '@ec'"
    assert data.count(b"\n") == data.count(b"\r\n"), (
        "fixed bat must stay CRLF (bare LF found)"
    )
    text = data.decode("utf-8")
    lines = text.splitlines()
    assert lines[0] == "@echo off"
    # Lookup order unchanged: venv -> py -> python.
    assert 'if exist "%~dp0..\\..\\venv\\Scripts\\python.exe" '
    'set "PY=%~dp0..\\..\\venv\\Scripts\\python.exe"' in lines
    assert '  if not errorlevel 1 set "PY=py"' in lines
    assert '  if not errorlevel 1 set "PY=python"' in lines
    assert 'set "PY=py -3"' not in text
    # The probe still uses unquoted `py -3` (valid) and the tool is
    # still launched through the quoted variable.
    assert '  py -3 -c "import sys; sys.exit(0)" >nul 2>&1' in lines
    assert '"%PY%" "%~dp0vendor_tool.py"' in lines
    # Everything else the user sees is untouched.
    assert "chcp 65001 >nul" in lines
    assert 'cd /d "%~dp0"' in lines
    assert "if errorlevel 1 pause" in lines
    assert not scan_quoted_arg_vars(text), (
        "fixed make_license.bat still has a quoted-args variable: %r"
        % (scan_quoted_arg_vars(text),)
    )
