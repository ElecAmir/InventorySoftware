"""Vendor tool launch (v3.5.2): the script must actually start.

v3.5.1 shipped a vendor_tool.py with no `__main__` block and a truncated
_browse_key (its whole body was the bare line `path`) — running it as a
script exited 0 silently, so the user could not open the licence tool at
all. The module imported fine, so every import-based test passed; these
tests close exactly that hole.

The launch test needs a display: it skips in a plain pytest run and runs
under `xvfb-run` (same pattern as the v3.4.4 panel UI tests).
"""
import ast
import json
import os
import secrets
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools",
                                "licensing"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import licensing  # noqa: E402
import vendor_tool  # noqa: E402
from conftest import _TEST_FP  # noqa: E402

TOOL = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "tools",
                                    "licensing", "vendor_tool.py"))


def _tool_source(path=None):
    with open(path or TOOL, encoding="utf-8") as fh:
        return fh.read()


def _tool_path():
    # Env override exists only so the launch test can be proven to fail
    # on the pre-fix file (a reconstruction of the 3.5.1 script).
    return os.environ.get("V352_VENDOR_TOOL") or TOOL


# ---------------------------------------------------------------------------
# Static: the entry point exists
# ---------------------------------------------------------------------------

def test_has_main_entry_point():
    """The script must call main() when run as __main__ (v3.5.1 had no
    such block at all, so double-clicking the launcher did nothing)."""
    tree = ast.parse(_tool_source())
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if (isinstance(test, ast.Compare)
                and isinstance(test.left, ast.Name)
                and test.left.id == "__name__"
                and len(test.ops) == 1
                and isinstance(test.ops[0], ast.Eq)
                and len(test.comparators) == 1
                and isinstance(test.comparators[0], ast.Constant)
                and test.comparators[0].value == "__main__"):
            assert "main" in ast.dump(node), \
                "__main__ block does not call main()"
            return
    pytest.fail("vendor_tool.py has no if __name__ == '__main__' block")


def test_main_is_callable():
    assert callable(vendor_tool.main)


# ---------------------------------------------------------------------------
# Static + stubbed: _browse_key is a real key picker
# ---------------------------------------------------------------------------

def test_browse_key_has_real_body():
    """The 3.5.1 _browse_key was truncated to the bare line `path`
    (valid syntax, NameError when called). It must open a file dialog
    and put the chosen path into the entry."""
    source = _tool_source()
    tree = ast.parse(source)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_browse_key")
    assert len(fn.body) > 1, "_browse_key is still a one-line stub"
    segment = ast.get_source_segment(source, fn) or ""
    assert "askopenfilename" in segment
    assert "entry.delete" in segment and "entry.insert" in segment


class _FakeEntry:
    def __init__(self, text=""):
        self.text = text
        self.calls = []

    def delete(self, start, end):
        self.calls.append(("delete", start, end))
        self.text = ""

    def insert(self, index, value):
        self.calls.append(("insert", index, value))
        self.text = value


class _FakeFileDialog:
    def __init__(self, result):
        self.result = result
        self.kwargs = None

    def askopenfilename(self, **kwargs):
        self.kwargs = kwargs
        return self.result


def test_browse_key_picks_file(monkeypatch):
    dialog = _FakeFileDialog(r"C:\private\v75-vendor-private-key.pem")
    monkeypatch.setattr(vendor_tool, "filedialog", dialog)
    entry = _FakeEntry("old")
    vendor_tool._browse_key(None, entry)
    assert entry.text == r"C:\private\v75-vendor-private-key.pem"
    assert ("delete", 0, "end") in entry.calls
    assert dialog.kwargs is not None
    assert "*.pem" in str(dialog.kwargs.get("filetypes"))


def test_browse_key_cancel_does_nothing(monkeypatch):
    dialog = _FakeFileDialog("")
    monkeypatch.setattr(vendor_tool, "filedialog", dialog)
    entry = _FakeEntry(r"C:\private\key.pem")
    vendor_tool._browse_key(None, entry)
    assert entry.text == r"C:\private\key.pem"
    assert entry.calls == []


def test_browse_key_no_filedialog_does_nothing(monkeypatch):
    """No tkinter (filedialog is None) must not raise — the GUI never
    reaches the button in that case anyway."""
    monkeypatch.setattr(vendor_tool, "filedialog", None)
    entry = _FakeEntry(r"C:\private\key.pem")
    vendor_tool._browse_key(None, entry)
    assert entry.text == r"C:\private\key.pem"
    assert entry.calls == []


# ---------------------------------------------------------------------------
# Launch: the script stays alive with a window (the hole that let it ship)
# ---------------------------------------------------------------------------

def test_launch_stays_alive():
    """Run the script as __main__ under a display and assert it does NOT
    exit at once with code 0 (the 3.5.1 behaviour). A live GUI stays up
    until killed; the test kills it after a few seconds."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("no display (run under xvfb-run)")
    proc = subprocess.Popen(
        [sys.executable, _tool_path()],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 4
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read().decode("utf-8", "replace")
                pytest.fail("vendor_tool.py exited at once with code %s: %s"
                            % (proc.returncode, out[-500:]))
            time.sleep(0.2)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


# ---------------------------------------------------------------------------
# Auditor A1: the Copy button called a _copy_code that did not exist
# ---------------------------------------------------------------------------

def test_all_button_commands_resolve():
    """Every button command in the vendor tool must resolve to a real
    function. The 3.5.1 Copy button called _copy_code, which was
    defined nowhere -- NameError in the Tk callback, nothing copied."""
    for name in ("_copy_code", "_paste_from_clipboard", "_browse_key"):
        assert callable(getattr(vendor_tool, name, None)), name
    source = _tool_source()
    tree = ast.parse(source)
    defined = {n.name for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)}
    for name in ("_copy_code", "_paste_from_clipboard", "_browse_key"):
        assert name in defined, name


class _FakeRoot:
    """Minimal Tk-root stand-in for clipboard tests (no display)."""

    def __init__(self):
        self.clipboard = None
        self.cleared = 0
        self.updated = 0

    def clipboard_clear(self):
        self.cleared += 1
        self.clipboard = None

    def clipboard_append(self, value):
        self.clipboard = value

    def update(self):
        self.updated += 1


class _FakeWidget:
    def __init__(self, text):
        self._text = text

    def get(self, start, end):
        return self._text


class _FakeStatus:
    def __init__(self):
        self.kwargs = {}

    def config(self, **kwargs):
        self.kwargs.update(kwargs)


class _FakeMessageBox:
    def __init__(self):
        self.warnings = []

    def showwarning(self, title, message):
        self.warnings.append((title, message))


def test_copy_code_copies_stripped_code():
    root = _FakeRoot()
    status = _FakeStatus()
    vendor_tool._copy_code(root, _FakeWidget("  LIC1-abc-def  \n"), status)
    assert root.clipboard == "LIC1-abc-def"
    assert root.updated == 1
    assert "کپی شد" in status.kwargs.get("text", "")


def test_copy_code_empty_does_nothing():
    root = _FakeRoot()
    vendor_tool._copy_code(root, _FakeWidget("  \n"))
    assert root.clipboard is None
    assert root.updated == 0


def test_copy_code_clipboard_failure_warns(monkeypatch):
    class _FailingRoot(_FakeRoot):
        def clipboard_append(self, value):
            raise RuntimeError("no clipboard")

    box = _FakeMessageBox()
    monkeypatch.setattr(vendor_tool, "messagebox", box)
    root = _FailingRoot()
    status = _FakeStatus()
    vendor_tool._copy_code(root, _FakeWidget("LIC1-abc"), status)
    assert len(box.warnings) == 1
    assert status.kwargs == {}


# ---------------------------------------------------------------------------
# Auditor A7: undecodable generator output must not raise
# ---------------------------------------------------------------------------

def test_run_generate_undecodable_stderr(monkeypatch, tmp_path):
    """A generator that prints undecodable bytes to stderr used to
    raise UnicodeDecodeError inside subprocess.run (text=True, no
    errors=) -- caught as a generic launch failure that hid the real
    error. The real stderr text must come through."""
    fake = tmp_path / "fake_gen.py"
    fake.write_text("import sys\n"
                    "sys.stderr.buffer.write(b'\\xff\\xfe bad bytes\\n')\n"
                    "sys.exit(1)\n", encoding="utf-8")
    monkeypatch.setattr(vendor_tool, "GENERATOR", str(fake))
    ok, err = vendor_tool.run_generate(sys.executable, "k.pem", "REQ1.x",
                                       "Acme", None)
    assert not ok
    assert "bad bytes" in err


# ---------------------------------------------------------------------------
# Auditor A8: a corrupt issued_licenses.json is quarantined, not lost
# ---------------------------------------------------------------------------

def test_append_record_corrupt_log_quarantined(tmp_path):
    log = tmp_path / "issued.json"
    log.write_text("{not json", encoding="utf-8")
    warning = vendor_tool.append_record(str(log), "Acme", "0123",
                                        "LIC1-xxxx")
    assert warning, "a corrupt log must produce a warning"
    rows = json.loads(log.read_text(encoding="utf-8"))
    assert len(rows) == 1 and rows[0]["name"] == "Acme"
    corrupt = list(tmp_path.glob("issued.json.corrupt-*"))
    assert len(corrupt) == 1
    assert corrupt[0].read_text(encoding="utf-8") == "{not json"


def test_append_record_non_list_log_quarantined(tmp_path):
    log = tmp_path / "issued.json"
    log.write_text('{"a": 1}', encoding="utf-8")
    warning = vendor_tool.append_record(str(log), "Beta", "aaaa",
                                        "LIC1-yyyy")
    assert warning
    assert len(json.loads(log.read_text(encoding="utf-8"))) == 1
    assert len(list(tmp_path.glob("issued.json.corrupt-*"))) == 1


# ---------------------------------------------------------------------------
# Auditor B2 (vendor part): a code that does not verify is a failure
# ---------------------------------------------------------------------------

def test_issue_license_wrong_key_is_failure(monkeypatch, tmp_path):
    """A code signed with a different key must be an issuance FAILURE,
    never ok with a fallback kid/expiry. The old code verified the
    freshly issued code, discarded the failure, and showed
    "کد فعال‌سازی ساخته شد" for a dead code."""
    from datetime import datetime

    other_seed = secrets.token_bytes(32)
    payload = {"v": licensing.LICENSE_VERSION, "kid": "inv-2026-12-a",
               "hwid": licensing._counted(_TEST_FP), "exp": None,
               "iat": licensing._iso_utc(datetime.utcnow()),
               "type": "perpetual", "feat": ["core"], "name": "Acme"}
    bad_code = licensing.build_license_code(payload, other_seed)
    monkeypatch.setattr(vendor_tool, "run_generate",
                        lambda *a, **k: (True, bad_code))
    req = licensing.make_request_code(_TEST_FP)
    json_log = tmp_path / "issued.json"
    result = vendor_tool.issue_license(sys.executable, "k.pem", req,
                                       "Acme", None,
                                       json_log_path=str(json_log))
    assert result["ok"] is False
    assert result["code"] is None
    assert "کلید" in result["error"]
    assert not json_log.exists(), "no record for a failed issuance"


# ---------------------------------------------------------------------------
# Auditor A1 + A17: the real window, every button invoked (xvfb)
# ---------------------------------------------------------------------------

def test_gui_buttons_all_invoke(monkeypatch):
    """Build the real window (via _build_ui, like the panel's
    build_panel) and invoke every button command. This is the test
    that would have caught the missing _copy_code: no test ever built
    the window in 3.5.1. Skips without a display; runs under xvfb-run.
    """
    if not os.environ.get("DISPLAY"):
        pytest.skip("no display (run under xvfb-run)")
    import tkinter as tk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display (run under xvfb-run)")
    try:
        dialog = _FakeFileDialog(r"C:\private\picked-key.pem")
        monkeypatch.setattr(vendor_tool, "filedialog", dialog)
        ui = vendor_tool._build_ui(root)
        root.update()
        # A17: minimum size + scrollable content (panel pattern).
        assert root.minsize() == (560, 420)
        assert ui["canvas"].cget("scrollregion") != ""
        assert root.bind_all("<MouseWheel>")
        # --- paste: clipboard -> request box ---
        req = licensing.make_request_code(_TEST_FP)
        root.clipboard_clear()
        root.clipboard_append(req)
        ui["paste_btn"].invoke()
        root.update()
        assert req in ui["req_text"].get("1.0", "end")
        # --- browse: fake dialog -> key entry ---
        ui["browse_btn"].invoke()
        root.update()
        assert ui["key_entry"].get() == r"C:\private\picked-key.pem"
        # --- issue (validation path: the picked key file does not
        # exist -- no subprocess, no dialog, just a status message) ---
        ui["issue_btn"].invoke()
        root.update()
        assert "کلید خصوصی" in ui["status"].cget("text")
        # --- copy: seed the code box, enable, invoke, check clipboard ---
        ui["code_text"].delete("1.0", "end")
        ui["code_text"].insert("1.0", "LIC1-test-code")
        ui["copy_btn"].config(state="normal")
        ui["copy_btn"].invoke()
        root.update()
        assert root.clipboard_get() == "LIC1-test-code"
        assert "کپی شد" in ui["status"].cget("text")
        # --- the code box is selectable (read-only, not disabled) ---
        assert str(ui["code_text"].cget("state")) == "normal"
        ui["code_text"].tag_add("sel", "1.0", "1.4")
        assert ui["code_text"].tag_ranges("sel")
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass
