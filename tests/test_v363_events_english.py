# -*- coding: utf-8 -*-
"""v3.6.3 -- the whole Events section is English (LTR), by design.

tk.Text has no bidi layout; the visual-order Persian tricks of
3.5.9/3.6.1 still read backwards on some machines. The fix is to
remove the problem: the card is titled "Events", every line the
panel itself appends is English, and every message the logic
layers hand to the log (start/stop server, port, autostart,
password, setup, update check, browser) is English too. No word
reordering, no RLM marks in the log widget.

Licence/autostart STATUS texts are a different area (the status
card, Persian UI) and are deliberately not covered here.
"""
import ast
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PANEL_DIR = os.path.join(ROOT, "tools", "control_panel")


def _has_fa(text):
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


def _import(name):
    if PANEL_DIR not in sys.path:
        sys.path.insert(0, PANEL_DIR)
    return __import__(name)


def _panel_source():
    return open(os.path.join(PANEL_DIR, "panel.py"),
                encoding="utf-8").read()


# ---------------------------------------------------------------------------
# widget / panel side
# ---------------------------------------------------------------------------

def test_events_card_title_and_widget_are_english_ltr():
    src = _panel_source()
    assert '_card(pad, "Events")' in src
    assert '"رویدادها"' not in src
    assert 'font=("Consolas", 9)' in src
    assert 'tag_configure("ltr", justify="left")' in src
    # The old visual-order machinery is gone, not just bypassed.
    assert "def _rtl_visual" not in src
    assert "_rtl_visual(" not in src


def test_no_persian_literal_is_appended_to_the_log():
    tree = ast.parse(_panel_source())
    offenders = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "append_log"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            if _has_fa(node.args[0].value):
                offenders.append((node.lineno, node.args[0].value))
    assert offenders == []
    panel = _import("panel")
    assert not _has_fa(panel._NOT_FOUND_LOG)


# ---------------------------------------------------------------------------
# logic side: the messages that reach the log are English
# ---------------------------------------------------------------------------

def test_port_validation_errors_are_english():
    logic = _import("panel_logic")
    for text in ("", "abc", "99999"):
        _port, err = logic.validate_panel_port(text)
        assert err and not _has_fa(err), (text, err)


def test_browser_message_is_english(monkeypatch):
    logic = _import("panel_logic")
    monkeypatch.setattr(logic.webbrowser, "open", lambda url: True)
    ok, message = logic.open_in_browser(8000)
    assert ok
    assert message == "Opened http://localhost:8000 in the browser."
    assert not _has_fa(message)


def test_update_check_messages_are_english(tmp_path):
    logic = _import("panel_logic")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "version.json").write_text(
        '{"version": "3.6.3", "label": "test", "shell": 79}',
        encoding="utf-8")

    def fake_get(url, timeout=10):
        return {"tag_name": "v99.0.0"}, None

    result = logic.check_for_updates(str(tmp_path), http_get=fake_get)
    assert result["status"] == "available"
    assert not _has_fa(result["message"]), result["message"]
    assert "99.0.0" in result["message"]

    def broken_get(url, timeout=10):
        raise OSError("network down")

    result = logic.check_for_updates(str(tmp_path), http_get=broken_get)
    assert result["status"] == "offline"
    assert not _has_fa(result["message"]), result["message"]


def test_firewall_message_is_english():
    logic = _import("panel_logic")
    for code in ("OK", "NOADMIN", "FAIL", "unavailable", "???"):
        assert not _has_fa(logic.firewall_message(code)), code
