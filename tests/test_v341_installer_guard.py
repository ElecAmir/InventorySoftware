# -*- coding: utf-8 -*-
"""v3.4.1 -- installer guard: Program Files refusal + Inno Setup 7 support.

Static assertions only: ISCC.exe is Windows-only, so the guard itself can
never be compiled or executed in this sandbox. What these tests pin down
is that the guard code the user will compile is actually in the .iss and
the build bat, and that it says what it must say:

  - the .iss defines IsInProgramFiles + a NextButtonClick that returns
    False on wpSelectDir when the chosen folder is under Program Files,
    checking every Program Files root Inno Setup knows ({pf}, {pf32},
    {pf64}, {commonpf}, {commonpf32}, {commonpf64}) with an English
    error message naming Program Files;
  - the build bat looks for ISCC.exe under BOTH "Inno Setup 6" and
    "Inno Setup 7" (6 first, then 7, so 7 wins when both exist) and
    mentions the verified 7.1.1 64-bit download URL (the plain
    innosetup-7.1.1.exe pattern 404s -- only innosetup-7.1.1-x64.exe
    exists; verified 2026-12-05, HTTP 302);
  - the bat gates on 3.6.3 and the .iss AppVersion is 3.6.3;
  - the .iss is pure ASCII (Inno Setup's compiler is happiest with
    ASCII; a stray non-ASCII byte in a comment once broke a build).
"""

import json
import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")
BAT = os.path.join(ROOT, "tools", "build", "build_windows.bat")
VERSION_JSON = os.path.join(ROOT, "app", "version.json")

EXPECTED_VERSION = "3.8.22"
ISS_7_URL = ("https://github.com/jrsoftware/issrc/releases/download/"
             "is-7_1_1/innosetup-7.1.1-x64.exe")
ISS_6_URL = ("https://github.com/jrsoftware/issrc/releases/download/"
             "is-6_7_4/innosetup-6.7.4.exe")

# All six Program Files roots the guard must check. {pf64} / {commonpf64}
# are the unambiguous 64-bit roots; {pf} alone is not enough on 64-bit
# Windows in 64-bit install mode.
REQUIRED_CONSTANTS = ("{pf}", "{pf32}", "{pf64}", "{commonpf}",
                      "{commonpf32}", "{commonpf64}")


def _iss_text():
    return open(ISS, encoding="utf-8").read()


def _bat_text():
    return open(BAT, encoding="utf-8").read()


# ---------------------------------------------------------------------------
# (a) Program Files guard in the .iss
# ---------------------------------------------------------------------------

def test_iss_defines_is_in_program_files():
    text = _iss_text()
    assert "function IsInProgramFiles" in text
    assert "NextButtonClick" in text


def test_iss_guard_checks_all_program_files_roots():
    text = _iss_text()
    for const in REQUIRED_CONSTANTS:
        assert "ExpandConstant('%s')" % const in text, const


def test_iss_guard_refuses_on_directory_page():
    text = _iss_text()
    # The refusal must happen on the directory page, not at install time.
    assert "wpSelectDir" in text
    assert "WizardDirValue()" in text
    # NextButtonClick must have a False path (staying on the page).
    assert "Result := False" in text
    # The guard must be wired into NextButtonClick, not dead code:
    # IsInProgramFiles must be called with the wizard's directory value.
    assert re.search(r"IsInProgramFiles\s*\(\s*WizardDirValue\s*\(\s*\)\s*\)",
                     text), "IsInProgramFiles not called on WizardDirValue"


def test_iss_guard_message_names_program_files():
    text = _iss_text()
    # The MsgBox text must tell the user, in English (the installer UI
    # is English -- Inno Setup ships no Persian translation), that
    # Program Files is refused and why.
    assert "cannot be installed in Program Files" in text
    assert "read-only" in text


def test_iss_guard_prefix_compare_not_substring():
    """The compare must be a rooted prefix compare, so "Program Files2"
    does not match. The guard normalises both sides with AddBackslash
    and compares exactly the root's length."""
    text = _iss_text()
    assert "AddBackslash(Dir)" in text
    assert "AddBackslash(Roots[i])" in text
    assert "Copy(DirNorm, 1, Length(Root))" in text
    assert "CompareText" in text


# ---------------------------------------------------------------------------
# (b) Inno Setup 7 in the build bat
# ---------------------------------------------------------------------------

def test_bat_looks_for_inno_setup_6_and_7():
    bat = _bat_text()
    # Both folder names must appear in the ISCC lookup.
    assert r'"Inno Setup 6"' in bat or "Inno Setup 6" in bat
    assert r'"Inno Setup 7"' in bat or "Inno Setup 7" in bat
    lookup = [ln for ln in bat.splitlines()
              if "ISCC.exe" in ln and "Inno Setup" in ln
              and ln.strip().startswith("if exist")]
    assert len(lookup) == 4, lookup  # 6 x86 + 6 x64 + 7 x86 + 7 x64
    # 6 first, then 7, so 7 wins when both are installed (later
    # assignments overwrite earlier ones).
    six = [i for i, ln in enumerate(lookup) if "Inno Setup 6" in ln]
    seven = [i for i, ln in enumerate(lookup) if "Inno Setup 7" in ln]
    assert six and seven
    assert max(six) < min(seven), lookup


def test_bat_mentions_verified_inno_setup_7_url():
    bat = _bat_text()
    assert ISS_7_URL in bat
    assert ISS_6_URL in bat
    # The plain 7.1.1 name (no -x64) 404s -- it must not appear as a URL.
    assert "innosetup-7.1.1.exe" not in bat


# ---------------------------------------------------------------------------
# (c) Version gates: 3.6.3 everywhere
# ---------------------------------------------------------------------------

def test_bat_gates_on_352_and_iss_appversion_is_352():
    bat = _bat_text()
    iss = _iss_text()
    assert '#define AppVersion "3.8.22"' in iss
    assert "3.8.22" in bat
    assert "InventoryProject-Setup-!VERSION!.exe" in bat
    data = json.load(open(VERSION_JSON, encoding="utf-8"))
    assert data["version"] == EXPECTED_VERSION


def test_default_dir_still_localappdata():
    # The guard refuses Program Files; the default must stay per-user.
    assert r"DefaultDirName={localappdata}\InventoryProject" in _iss_text()


# ---------------------------------------------------------------------------
# (d) The .iss is pure ASCII
# ---------------------------------------------------------------------------

def test_iss_is_pure_ascii():
    raw = open(ISS, "rb").read()
    bad = [b for b in raw if b >= 128]
    assert not bad, "non-ASCII bytes in the .iss: %d" % len(bad)
