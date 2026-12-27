# -*- coding: utf-8 -*-
"""v3.6.3 -- Vazirmatn is back (bundled locally) and all displayed numbers
are Latin digits.

Why: 3.5.3 removed the CDN @import for the font so the offline UI would
"look right", but body{font-family:Vazirmatn,...} then had no Vazirmatn
to load at all, so the UI fell back to Segoe UI/Tahoma and Persian text
looked broken. The fix bundles the same font (v33.003, 9 weights) under
app/frontend/fonts/ with local @font-face rules, so the offline UI shows
exactly the previous font with no internet. At the same time every
displayed number became Latin: faNum (index.html), _fa (main.py and
log_event.py), _parts_export_fa_num (Excel/CSV export), fa_digits
(control panel) and _fa_digits (vendor tool) are all the identity now,
and the literal Persian digits in UI strings were converted.

Input parsing is deliberately untouched: Persian/Arabic digits typed by
the user are still normalised to Latin (toISODateLoose, bulkDigits,
SEARCH_DIGIT_MAP, _parts_export_normalize_date), and user DATA that
contains Persian digits (e.g. a part named "مقاومت ۱۰ کیلو") is not
rewritten. These tests pin both halves of that contract.
"""

import importlib.util
import json
import os
import re

import main

ROOT = os.path.join(os.path.dirname(__file__), "..")
INDEX_HTML = os.path.join(ROOT, "app", "frontend", "index.html")
FONTS_DIR = os.path.join(ROOT, "app", "frontend", "fonts")
SERVICE_WORKER = os.path.join(ROOT, "app", "frontend", "service-worker.js")
VERSION_JSON = os.path.join(ROOT, "app", "version.json")

FONT_NAMES = ["Thin", "ExtraLight", "Light", "Regular", "Medium",
              "SemiBold", "Bold", "ExtraBold", "Black"]

FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
AR_DIGITS = "٠١٢٣٤٥٦٧٨٩"


def _text(path):
    return open(path, encoding="utf-8").read()


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_no_external_font_source():
    src = _text(INDEX_HTML)
    assert "cdn.jsdelivr" not in src
    assert "@import url(" not in src
    assert "fonts.googleapis" not in src
    assert "fonts.gstatic" not in src


def test_vazirmatn_bundled_and_declared():
    for name in FONT_NAMES:
        path = os.path.join(FONTS_DIR, "Vazirmatn-%s.woff2" % name)
        assert os.path.isfile(path), "missing font file: %s" % path
        with open(path, "rb") as f:
            head = f.read(4)
        assert head == b"wOF2", "not a woff2 file: %s" % path
        assert os.path.getsize(path) > 10000, "suspiciously small: %s" % path
    src = _text(INDEX_HTML)
    assert src.count("@font-face{font-family:Vazirmatn") == 9
    for name in FONT_NAMES:
        assert "url('fonts/Vazirmatn-%s.woff2')" % name in src
    assert "font-family:Vazirmatn" in src  # still first in the body stack


def test_service_worker_caches_fonts():
    sw = _text(SERVICE_WORKER)
    assert "inventory-shell-v104" in sw
    for name in FONT_NAMES:
        assert "/fonts/Vazirmatn-%s.woff2" % name in sw


def test_installer_ships_fonts():
    # The .iss lists frontend files explicitly: without a fonts line,
    # setup.exe would install no font files and the UI would fall back
    # again on a fresh install -- exactly the bug this release fixes.
    iss = _text(os.path.join(ROOT, "tools", "build", "InventoryProject.iss"))
    assert 'app\\frontend\\fonts\\*' in iss


def test_fanum_is_identity():
    src = _text(INDEX_HTML)
    assert "function faNum(s){return String(s);}" in src
    assert "FA_DIGITS" not in src
    # isoToJalali / fmtTime still go through faNum, so Jalali dates and
    # times are Latin too now (verified live in the browser smoke test).
    assert "return faNum(j.jy" in src


def test_no_persian_digits_in_rendered_code():
    src = _text(INDEX_HTML)
    # Strip /* */ comments: they keep historical examples ("۹۰۰ ردیفی").
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    for line in code.splitlines():
        if any(ch in line for ch in FA_DIGITS + AR_DIGITS):
            # Only the input-normalisation lines may still hold them:
            # they accept Persian/Arabic digits typed by the user.
            # (The digit-map literal itself is the marker of those lines.)
            assert ("SEARCH_DIGIT_MAP" in line
                    or "۰۱۲۳۴۵۶۷۸۹" in line
                    or "٠١٢٣٤٥٦٧٨٩" in line), line


def test_persian_input_normalisers_intact():
    # Regression guard for the 3.6.3 conversion itself: the digit maps
    # must still map Persian/Arabic digits to Latin ones. A naive
    # Persian->Latin sweep once rewrote toISODateLoose's regexes to
    # /[0-9]/, which silently stopped accepting Persian dates.
    src = _text(INDEX_HTML)
    assert src.count("replace(/[۰-۹]/g,d=>'۰۱۲۳۴۵۶۷۸۹'.indexOf(d))") == 2
    assert src.count("replace(/[٠-٩]/g,d=>'٠١٢٣٤٥٦٧٨٩'.indexOf(d))") == 2
    assert "const SEARCH_DIGIT_MAP={'۰':'0'" in src


def test_main_fa_is_identity():
    assert main._fa("8001") == "8001"
    assert main._fa(30) == "30"
    assert main._fa("1404/10/25") == "1404/10/25"


def test_export_numbers_are_latin():
    assert main._parts_export_fa_num("1404/10/25") == "1404/10/25"
    assert main._parts_export_jalali(2026, 1, 15) == "1404/10/25"
    assert main._parts_export_jalali_dash(
        __import__("datetime").datetime(2026, 1, 15, 10, 30)) == "1404-10-25"


def test_persian_input_is_still_accepted():
    # The display change must not break input: Persian digits typed by
    # the user (or stored in a legacy row) still normalise to Latin.
    assert main._parts_export_normalize_date("۱۴۰۵/۰۹/۱۳") == "2026-12-04"


def test_panel_fa_digits_is_identity():
    panel_logic = _load_module(
        "panel_logic_360",
        os.path.join(ROOT, "tools", "control_panel", "panel_logic.py"))
    assert panel_logic.fa_digits(8123) == "8123"
    assert panel_logic.fa_digits("3.6.3") == "3.6.3"


def test_vendor_fa_digits_is_identity():
    vendor_tool = _load_module(
        "vendor_tool_360",
        os.path.join(ROOT, "tools", "licensing", "vendor_tool.py"))
    assert vendor_tool._fa_digits(365) == "365"


def test_log_event_writes_latin_digits():
    log_event = _load_module(
        "log_event_360",
        os.path.join(ROOT, "tools", "server_events", "log_event.py"))
    assert log_event.build(["log_event.py", "port", "8000", "8001"]) == (
        "server_port", "پورت سرور از 8000 به 8001 تغییر کرد")
    assert log_event.build(["log_event.py", "stop", "8001"]) == (
        "server_stop", "سرور خاموش شد — پورت 8001")


def test_version_label_uses_latin_digits():
    data = json.load(open(VERSION_JSON, encoding="utf-8"))
    assert data["version"] == "3.8.24", data
    assert "3.8.24" in data["label"], data
    assert not any(ch in data["label"] for ch in FA_DIGITS + AR_DIGITS), data
    assert data["shell"] == 104, data
    assert data["backupVersion"] == 4, data
