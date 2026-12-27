# -*- coding: utf-8 -*-
"""v3.4.2 -- build_windows.bat: unescaped parens + findstr wheels check.

Two live bugs in tools/build/build_windows.bat, both found on the user's
real Windows machine (not in this sandbox -- ISCC.exe is Windows-only,
and neither bug shows up on Linux):

  (1) Step [3/6] died with ". was unexpected at this time." -- four echo
      lines inside parenthesised cmd blocks contained unescaped ( / ).
      A bare ) inside a block ends the block early, so cmd choked on
      the next line. Fixed by escaping them as ^( / ^).
  (2) Right after the paren fix, step [3/6] died with "ERROR: the .iss
      does not reference the wheels folder." although the .iss DOES
      reference it (Source: "..\\..\\wheels\\*"). Root cause: the check
      used findstr /L /C:"..\\..\\wheels\\*" -- findstr still reads
      backslash sequences as regex escapes even with /L, so the pattern
      never matched the literal text. Fixed by using the find command,
      which does pure literal substring matching. The other findstr
      lines were checked and are safe (no backslash/star patterns;
      they all passed live on the user's machine).

What these tests pin down:
  - the scanner below tracks cmd block depth counting ONLY unescaped
    parens while skipping REM lines, and fails on any echo line inside
    a block (depth > 0) that contains an unescaped paren;
  - the same scanner run against the four ORIGINAL unescaped lines
    flags all four (proof it catches bug 1);
  - the four fixed lines are present in the current bat, escaped;
  - the wheels check uses literal find /I, and no findstr /C: pattern
    in the bat contains \\* or (for /L) any backslash at all;
  - the same findstr-pattern check run against the ORIGINAL wheels
    line flags it (proof it catches bug 2).
"""

import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")
BAT = os.path.join(ROOT, "tools", "build", "build_windows.bat")
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")

# The four lines as they were BEFORE the 3.4.2 fix (unescaped parens).
OLD_UNESCAPED_LINES = [
    r"  echo ERROR: wheels\ holds only %WHEELCOUNT% .whl files (need at least 22:",
    r"  echo every pin in app\requirements.txt, Windows x64 / cp314).",
    r"  echo Rebuild the wheels folder (see wheels\README.md) and rerun.",
    r"  echo Direct file for Inno Setup 7.1.1 (64-bit):",
]

# The same four lines as they are in the fixed bat (escaped parens).
FIXED_LINES = [
    r"  echo ERROR: wheels\ holds only !WHEELCOUNT! .whl files ^(need at least 22:",
    r"  echo every pin in app\requirements.txt, Windows x64 / cp314^).",
    r"  echo Rebuild the wheels folder ^(see wheels\README.md^) and rerun.",
    r"  echo Direct file for Inno Setup 7.1.1 ^(64-bit^):",
]

# The wheels check before the 3.4.2 fix (findstr /L, backslash escapes).
OLD_WHEELS_FINDSTR_LINE = (
    r'findstr /L /C:"..\..\wheels\*" "tools\build\InventoryProject.iss" >nul 2>&1'
)


def _bat_lines():
    return open(BAT, encoding="utf-8").read().splitlines()


def _iss_text():
    return open(ISS, encoding="utf-8").read()


def scan_bat_lines(lines):
    """Return (violations, final_depth).

    violations: [(lineno, line)] for echo lines inside a block
    (depth > 0) that contain an unescaped ( or ). A character is
    escaped when preceded by ^ (the ^ itself is consumed, so ^^(
    would also be handled). REM lines are skipped entirely: their
    parens -- e.g. "REM   1) Checks: ..." and the "(x86)" in the
    header -- are comments and must not count towards block depth.
    """
    depth = 0
    violations = []
    for lineno, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        stripped = line.lstrip()
        if stripped.upper().startswith("REM") and (
                len(stripped) == 3 or stripped[3] in " \t"):
            continue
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
        if stripped.lower().startswith("echo") and depth > 0 and unescaped:
            violations.append((lineno, line))
        for ch in unescaped:
            depth += 1 if ch == "(" else -1
    return violations, depth


def findstr_literal_problems(lines):
    """Return [(line, pattern)] for findstr /C: patterns that cannot
    match literally: any pattern containing \\*, and any /L (literal)
    pattern containing a backslash at all (findstr still reads
    backslashes as regex escapes under /L)."""
    problems = []
    for line in lines:
        if "findstr" not in line:
            continue
        before_c = line.split("findstr", 1)[1].split("/C:")[0]
        for m in re.finditer(r'/C:"([^"]*)"', line):
            pattern = m.group(1)
            if "\\*" in pattern:
                problems.append((line, pattern))
            elif "/L" in before_c and "\\" in pattern:
                problems.append((line, pattern))
    return problems


# ---------------------------------------------------------------------------
# Bug 1: unescaped parens in echo lines inside blocks
# ---------------------------------------------------------------------------

def test_current_bat_has_no_unescaped_parens_in_blocks():
    violations, depth = scan_bat_lines(_bat_lines())
    assert violations == [], violations
    assert depth == 0, "unbalanced blocks, final depth %d" % depth


def test_scanner_catches_the_original_unescaped_lines():
    # Proof the scanner catches bug 1: the four original lines, put
    # back inside a block, must all be flagged.
    lines = (["if %WHEELCOUNT% LSS 22 ("] + OLD_UNESCAPED_LINES
             + ["  popd", "  exit /b 1", ")"])
    violations, depth = scan_bat_lines(lines)
    assert depth == 0, depth
    assert len(violations) == 4, violations
    flagged = [ln for ln, _ in violations]
    assert flagged == [2, 3, 4, 5], violations


def test_four_fixed_lines_present_escaped():
    bat = open(BAT, encoding="utf-8").read()
    for line in FIXED_LINES:
        assert line in bat, line
    # ... and the unescaped originals are gone.
    for line in OLD_UNESCAPED_LINES:
        assert line not in bat, line


def test_rem_lines_do_not_break_depth_counting():
    # The header REMs contain ")" ("1) Checks") and "(x86)" -- if the
    # scanner counted them, depth would go wrong before the first block.
    lines = [
        "REM   1) Checks: version.json says 3.4.2 (see README)",
        r"REM   C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "if errorlevel 1 (",
        "  echo ERROR: something",
        ")",
    ]
    violations, depth = scan_bat_lines(lines)
    assert violations == [], violations
    assert depth == 0, depth


# ---------------------------------------------------------------------------
# Bug 2: findstr /L wheels check that could never match
# ---------------------------------------------------------------------------

def test_wheels_check_uses_literal_find():
    lines = _bat_lines()
    checks = [ln for ln in lines
              if "wheels" in ln and "InventoryProject.iss" in ln
              and ln.strip().startswith(("find ", "findstr"))]
    assert len(checks) == 1, checks
    assert checks[0].strip().startswith("find /I"), checks
    assert r'"..\..\wheels"' in checks[0], checks
    # The literal the find check looks for must occur in the .iss.
    assert r"..\..\wheels" in _iss_text()


def test_no_findstr_literal_pattern_has_backslash_star():
    problems = findstr_literal_problems(_bat_lines())
    assert problems == [], problems


def test_findstr_check_catches_the_original_wheels_line():
    # Proof the check catches bug 2: the original findstr /L line must
    # be flagged (its pattern contains \\*).
    problems = findstr_literal_problems([OLD_WHEELS_FINDSTR_LINE])
    assert len(problems) == 1, problems
    assert "..\\..\\wheels\\*" in problems[0][1], problems
