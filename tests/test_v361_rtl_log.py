# -*- coding: utf-8 -*-
"""The control panel's Events box must read in order, left to right.

History: the log used to be Persian in a tk.Text widget, which
has no bidi layout -- sentences were drawn backwards. 3.5.9
reversed each line's words, 3.6.1 wrapped in logical order first,
but on some machines the Persian lines still read reversed.
Since 3.6.3 the Events section is English only: Latin lines need
no reordering at all, so what is appended is drawn exactly as
appended. These tests pin that behaviour: lines are wrapped in
logical order with the widget's own font metrics, the widget
never re-wraps (wrap="none"), and the logical history is kept
for resizes.
"""
import os
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _import_panel():
    panel_dir = os.path.join(ROOT, "tools", "control_panel")
    if panel_dir not in sys.path:
        sys.path.insert(0, panel_dir)
    import panel as panel_mod  # noqa: F401
    return panel_mod


def _make_project(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(
        "app = None\n", encoding="utf-8")
    (tmp_path / "app" / "version.json").write_text(
        '{"version": "3.6.3", "label": "test", "shell": 79}',
        encoding="utf-8")
    (tmp_path / "tools").mkdir()
    return str(tmp_path)


@pytest.fixture()
def tk_root():
    try:
        import tkinter as tk
    except ImportError:
        pytest.skip("tkinter is not available")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------

def test_wrap_keeps_every_word_in_order():
    panel = _import_panel()
    text = "Server started on port 8000 and the port is free"
    lines = panel._wrap_words(text, len, 14)
    assert len(lines) > 1
    assert " ".join(lines) == text
    assert all(len(line) <= 14 for line in lines)


def test_wrap_never_loops_on_an_oversized_word():
    panel = _import_panel()
    lines = panel._wrap_words("short extremelylongwordhere", len, 4)
    assert lines == ["short", "extremelylongwordhere"]


def test_wrap_preserves_leading_spaces():
    panel = _import_panel()
    # Indented lines (tracebacks) keep their indent instead of the
    # leading blanks being swallowed by the wrap.
    assert panel._wrap_words("  File x, line 1", len, 100) == ["  File x, line 1"]


# ---------------------------------------------------------------------------
# the real widget
# ---------------------------------------------------------------------------

def _show(root):
    root.geometry("820x900")
    root.deiconify()
    for _ in range(4):
        root.update_idletasks()
        root.update()


def _narrow(root):
    root.geometry("620x900")
    for _ in range(4):
        root.update_idletasks()
        root.update()


def test_log_wraps_in_logical_order(tk_root, tmp_path):
    panel = _import_panel()
    proj = _make_project(tmp_path)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    _show(tk_root)
    _narrow(tk_root)

    message = ("Server started on port 8000; another program had "
               "taken that port, so a different port was picked "
               "for this session; if it still does not answer, "
               "wait a few seconds and then check the server log "
               "file to see why it did not come up.")
    ui["append_log"](message)
    tk_root.update_idletasks()

    lines = [line for line in
             ui["log_text"].get("1.0", "end").split("\n") if line.strip()]
    assert len(lines) > 1, "the message should wrap at this width"
    # English/LTR: the first word stays first, on the first line.
    assert lines[0].startswith("Server started")
    assert " ".join(lines) == message
    # No RTL marks anywhere in the English log.
    assert "\u200f" not in ui["log_text"].get("1.0", "end")


def test_log_uses_a_latin_font_and_never_rewraps(tk_root, tmp_path):
    panel = _import_panel()
    proj = _make_project(tmp_path)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    _show(tk_root)
    log_text = ui["log_text"]
    assert "Consolas" in str(log_text.cget("font"))
    # The widget must not re-wrap a line that is already wrapped:
    # that is what scrambled the sentences.
    assert str(log_text.cget("wrap")) == "none"


def test_long_latin_log_line_wraps_instead_of_clipping(tk_root, tmp_path):
    panel = _import_panel()
    proj = _make_project(tmp_path)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    _show(tk_root)
    _narrow(tk_root)

    message = ("GET /api/state?filter=verylongpath/inventory/parts "
               "HTTP/1.1 200 OK content-length=12345 "
               "x-request-id=abcdef0123456789")
    ui["append_log"](message)
    tk_root.update_idletasks()

    lines = [line for line in
             ui["log_text"].get("1.0", "end").split("\n") if line.strip()]
    # wrap="none" never wraps by itself: a long line must arrive
    # pre-wrapped (in its own order) or its tail is clipped off.
    assert len(lines) > 1, "the Latin line should wrap at this width"
    assert " ".join(lines) == message


def test_multiline_message_keeps_its_line_order(tk_root, tmp_path):
    panel = _import_panel()
    proj = _make_project(tmp_path)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    _show(tk_root)

    message = ("Internal panel error:\n"
               "Traceback (most recent call last): File panel.py, "
               "line 42, in _report_callback_exception")
    ui["append_log"](message)
    tk_root.update_idletasks()

    lines = [line for line in
             ui["log_text"].get("1.0", "end").split("\n") if line.strip()]
    assert lines[0] == "Internal panel error:"
    assert lines[1].startswith("Traceback")
    rebuilt = " ".join(lines[1:])
    assert rebuilt == ("Traceback (most recent call last): File "
                       "panel.py, line 42, in _report_callback_exception")


def test_log_keeps_the_logical_history_for_resizes(tk_root, tmp_path):
    panel = _import_panel()
    proj = _make_project(tmp_path)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    _show(tk_root)
    ui["append_log"]("First message")
    ui["append_log"]("Second message")
    assert ui["log_history"] == ["First message", "Second message"]
