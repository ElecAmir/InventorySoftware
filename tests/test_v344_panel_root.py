# -*- coding: utf-8 -*-
"""v3.4.4 -- control panel: validated project-root discovery, scrollable
+ RTL + polished panel, installer desktop-icon question, no more 0.0.0.

The 3.4.3 panel computed its root once at import by climbing exactly
two levels from the panel file and never verified anything, so a panel
launched from outside the project folder (e.g. the whole
tools/control_panel/ folder copied to the Desktop) silently used a
wrong root and every action answered with the dead-end text
«فایل app\\main.py پیدا نشد؛ پنل باید کنار کل پوشهٔ پروژه بماند».
The user reported exactly that on 2026-12-05 (server.bat worked fine).

What these tests pin down:

  (a) discovery: is_project_root() (app/main.py is the marker),
      find_project_root() walking UP from the panel file, then from
      the cwd, then the remembered folder (stored OUTSIDE the project
      tree so the in-app update wipe cannot delete it); stale
      remembered paths are ignored silently.
  (b) picker flow: resolve_project_root() asks (injected
      ask_directory, so no display is needed) when discovery fails,
      validates the picked folder, remembers it; a cancel returns
      None cleanly; a picked folder without app/main.py is rejected;
      the picker is never called when discovery already worked.
  (c) the old dead-end text is gone from start_server / run_setup:
      the last-resort message now names the folder it looked in and
      how to pick the right one.
  (d) version: read_version() on a correct root returns the real
      version (3.6.3 after the bump); the panel never shows 0.0.0
      for a resolvable root.
  (e) version agreement for 3.6.3 everywhere (like the 3.4.3 (e) test).
  (f) the installer asks separately (English, ASCII-only .iss) whether
      a desktop icon for the Server Control Panel is created, with a
      distinct icon name; the existing desktopicon task/icon stay.
  (h) 3.5.9: the log box stores words in RTL visual order (tk.Text has
      no bidi reordering), and the control panel has its own icon
      (tools/build/panel.ico) wired into the panel window and into the
      control-panel shortcuts, separate from the Web App icon.

Every check is ALSO run against a reconstructed pre-fix form -- and
must FAIL there. That is the proof the test catches the bug it pins.
UI structure tests (scrollable frame, RTL anchors, header band) live
in the same file but need a display; they run under xvfb-run and skip
otherwise (see the tk_root fixture).
"""

import json
import os
import re
import shutil
import struct
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "tools", "control_panel"))

import panel_logic as logic  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
REAL_ROOT = os.path.abspath(ROOT)
REAL_PANEL_LOGIC = os.path.join(REAL_ROOT, "tools", "control_panel",
                                "panel_logic.py")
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

# The old dead-end text (3.4.3): start_server / run_setup returned
# exactly this whenever the root had no app/main.py.
OLD_DEAD_END = ("فایل app\\main.py پیدا نشد؛ پنل باید کنار "
                "کل پوشهٔ پروژه بماند.")


def _text(path):
    return open(path, encoding="utf-8").read()


@pytest.fixture(autouse=True)
def _isolate_remembered_config(tmp_path, monkeypatch):
    """Every test in this file gets a fresh remembered-folder location,
    so a remembered root written by one test (or by an earlier manual
    verification run) can never leak into another test's discovery."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def make_project(tmp_path, name="proj", version="3.4.4"):
    """A minimal project root: app/main.py + port.txt + version.json."""
    root = tmp_path / name
    (root / "app").mkdir(parents=True)
    (root / "app" / "main.py").write_text("# fake app\n",
                                          encoding="utf-8")
    (root / "app" / "port.txt").write_text("8000\n", encoding="utf-8")
    (root / "app" / "version.json").write_text(
        json.dumps({"version": version,
                    "label": "نسخه %s — تست" % version,
                    "backupVersion": 3, "shell": 79}),
        encoding="utf-8")
    return str(root)


def make_panel_copy(tmp_path, name="alone"):
    """A copy of the panel files WITHOUT any app/ next to them --
    the user's exact setup (panel folder copied away from the tree)."""
    dest = tmp_path / name / "tools" / "control_panel"
    dest.mkdir(parents=True)
    for fname in ("panel_logic.py", "panel.py", "control_panel.pyw"):
        src = os.path.join(REAL_ROOT, "tools", "control_panel", fname)
        shutil.copy(src, str(dest / fname))
    return str(dest / "panel_logic.py")


def old_project_root(start):
    """The 3.4.3 project_root: exactly two levels up, never verified."""
    here = os.path.dirname(os.path.abspath(start))
    return os.path.dirname(os.path.dirname(here))


# ---------------------------------------------------------------------------
# (a) discovery
# ---------------------------------------------------------------------------

def test_is_project_root_requires_app_main(tmp_path):
    bare = tmp_path / "bare"
    bare.mkdir()
    assert logic.is_project_root(str(bare)) is False
    (bare / "app").mkdir()
    assert logic.is_project_root(str(bare)) is False
    (bare / "app" / "main.py").write_text("", encoding="utf-8")
    assert logic.is_project_root(str(bare)) is True
    assert logic.is_project_root(str(bare / "app" / "main.py")) is False
    assert logic.is_project_root(None) is False
    assert logic.is_project_root("") is False


def test_find_root_walks_up_from_panel_file(tmp_path):
    proj = make_project(tmp_path)
    panel_file = make_panel_copy(tmp_path, name="elsewhere")
    # The copied panel lives nowhere near a project; point the
    # panel file INTO the project tree instead.
    inside = os.path.join(proj, "tools", "control_panel",
                          "panel_logic.py")
    os.makedirs(os.path.dirname(inside), exist_ok=True)
    shutil.copy(REAL_PANEL_LOGIC, inside)
    assert logic.find_project_root(panel_file=inside) == proj
    # The copied panel lives nowhere near a project, and the cwd is
    # given explicitly as a non-project dir: nothing is found.
    # config_path keeps the real %APPDATA% remembered folder out of it.
    assert logic.find_project_root(
        panel_file=panel_file, cwd=str(tmp_path),
        config_path=str(tmp_path / "panel.json")) is None


def test_find_root_from_deeper_nesting(tmp_path):
    proj = make_project(tmp_path)
    deep = os.path.join(proj, "tools", "control_panel", "sub",
                        "panel_logic.py")
    os.makedirs(os.path.dirname(deep), exist_ok=True)
    shutil.copy(REAL_PANEL_LOGIC, deep)
    assert logic.find_project_root(panel_file=deep) == proj


def test_find_root_real_tree_layout(tmp_path):
    # The shipped layout (tools/control_panel/ two levels under the
    # root) still resolves -- the common case must not regress.
    assert logic.find_project_root(panel_file=REAL_PANEL_LOGIC) \
        == REAL_ROOT
    assert logic.project_root() == REAL_ROOT
    assert logic.project_root(REAL_PANEL_LOGIC) == REAL_ROOT


def test_find_root_falls_back_to_cwd(tmp_path, monkeypatch):
    proj = make_project(tmp_path)
    panel_file = make_panel_copy(tmp_path)
    monkeypatch.chdir(proj)
    assert logic.find_project_root(
        panel_file=panel_file,
        config_path=str(tmp_path / "panel.json")) == proj
    monkeypatch.chdir(str(tmp_path))
    assert logic.find_project_root(
        panel_file=panel_file,
        config_path=str(tmp_path / "panel.json")) is None


def test_find_root_uses_remembered_folder(tmp_path):
    proj = make_project(tmp_path)
    panel_file = make_panel_copy(tmp_path)
    cfg = str(tmp_path / "panel.json")
    assert logic.save_remembered_root(proj, cfg) is True
    assert logic.read_remembered_root(cfg) == proj
    # Panel elsewhere, cwd elsewhere: the remembered folder wins.
    assert logic.find_project_root(panel_file=panel_file,
                                   cwd=str(tmp_path),
                                   config_path=cfg) == proj


def test_stale_remembered_path_ignored(tmp_path):
    proj = make_project(tmp_path)
    cfg = str(tmp_path / "panel.json")
    assert logic.save_remembered_root(proj, cfg) is True
    # The folder lost its app/main.py (deleted project / moved tree).
    os.remove(os.path.join(proj, "app", "main.py"))
    assert logic.read_remembered_root(cfg) is None
    panel_file = make_panel_copy(tmp_path)
    assert logic.find_project_root(panel_file=panel_file,
                                   cwd=str(tmp_path),
                                   config_path=cfg) is None


def test_remembered_config_lives_outside_project(tmp_path):
    # The updater wipes source files inside the install tree, so the
    # remembered folder must NOT live there.
    default = logic.remembered_root_file()
    assert "panel.json" in default
    assert "InventoryProject" in default
    assert not default.startswith(REAL_ROOT + os.sep), default
    # A corrupt remembered file reads as None, never raises.
    cfg = str(tmp_path / "panel.json")
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert logic.read_remembered_root(cfg) is None
    assert logic.read_remembered_root(str(tmp_path / "missing.json")) \
        is None


def test_save_remembered_rejects_non_project(tmp_path):
    cfg = str(tmp_path / "panel.json")
    plain = tmp_path / "plain"
    plain.mkdir()
    assert logic.save_remembered_root(str(plain), cfg) is False
    assert not os.path.exists(cfg)
    assert logic.save_remembered_root("", cfg) is False


# ---------------------------------------------------------------------------
# (b) picker flow (injected ask_directory -- no display needed)
# ---------------------------------------------------------------------------

def test_resolve_picker_picks_and_remembers(tmp_path):
    proj = make_project(tmp_path)
    panel_file = make_panel_copy(tmp_path)
    cfg = str(tmp_path / "panel.json")
    picked = logic.resolve_project_root(
        panel_file=panel_file, cwd=str(tmp_path), config_path=cfg,
        ask_directory=lambda: proj)
    assert picked == proj
    assert logic.read_remembered_root(cfg) == proj


def test_resolve_picker_cancel_returns_none(tmp_path):
    proj = make_project(tmp_path)  # noqa: F841 -- proves cancel != pick
    panel_file = make_panel_copy(tmp_path)
    cfg = str(tmp_path / "panel.json")
    assert logic.resolve_project_root(
        panel_file=panel_file, cwd=str(tmp_path), config_path=cfg,
        ask_directory=lambda: "") is None
    assert logic.resolve_project_root(
        panel_file=panel_file, cwd=str(tmp_path), config_path=cfg,
        ask_directory=lambda: None) is None
    assert not os.path.exists(cfg)


def test_resolve_picker_rejects_folder_without_main(tmp_path):
    panel_file = make_panel_copy(tmp_path)
    cfg = str(tmp_path / "panel.json")
    plain = tmp_path / "plain"
    plain.mkdir()
    assert logic.resolve_project_root(
        panel_file=panel_file, cwd=str(tmp_path), config_path=cfg,
        ask_directory=lambda: str(plain)) is None
    assert not os.path.exists(cfg)


def test_resolve_never_asks_when_discovery_works(tmp_path):
    proj = make_project(tmp_path)
    inside = os.path.join(proj, "tools", "control_panel",
                          "panel_logic.py")
    os.makedirs(os.path.dirname(inside), exist_ok=True)
    shutil.copy(REAL_PANEL_LOGIC, inside)

    def _spy():
        raise AssertionError("picker must not be called")

    assert logic.resolve_project_root(
        panel_file=inside, cwd=str(tmp_path),
        config_path=str(tmp_path / "panel.json"),
        ask_directory=_spy) == proj


# ---------------------------------------------------------------------------
# (c) the dead-end text is gone; the last-resort message names the folder
# ---------------------------------------------------------------------------

def test_old_project_root_returned_the_wrong_dir(tmp_path):
    # Proof the test pins the bug: on the user's exact setup the OLD
    # function returned a directory with no app/main.py.
    panel_file = make_panel_copy(tmp_path)
    wrong = old_project_root(panel_file)
    assert wrong == str(tmp_path / "alone")
    assert not logic.is_project_root(wrong)
    assert logic.project_root(panel_file) is None


def test_start_and_setup_last_resort_message(tmp_path):
    wrong = str(tmp_path / "alone")
    os.makedirs(wrong, exist_ok=True)
    started = logic.start_server(wrong, wait_seconds=0)
    assert started["ok"] is False
    assert started["message"] != OLD_DEAD_END, started
    assert wrong in started["message"], started
    assert "folder" in started["message"], started
    setup = logic.run_setup(wrong)
    assert setup["ok"] is False
    assert setup["message"] != OLD_DEAD_END, setup
    assert wrong in setup["message"], setup
    assert "folder" in setup["message"], setup


# ---------------------------------------------------------------------------
# (d) version: never a silent 0.0.0 for a resolvable root
# ---------------------------------------------------------------------------

def test_read_version_returns_real_version(tmp_path):
    proj = make_project(tmp_path, version="3.4.4")
    assert logic.read_version(proj)["version"] == "3.4.4"
    assert logic.read_version(proj)["shell"] == 79


def test_version_after_discovery(tmp_path):
    # The panel's status path: discover first, then read the version
    # from the discovered root -- never 0.0.0 when a root exists.
    proj = make_project(tmp_path, version="3.4.4")
    panel_file = make_panel_copy(tmp_path)
    cfg = str(tmp_path / "panel.json")
    logic.save_remembered_root(proj, cfg)
    found = logic.find_project_root(panel_file=panel_file,
                                    cwd=str(tmp_path), config_path=cfg)
    assert found == proj
    assert logic.read_version(found)["version"] == "3.4.4"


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
    assert "InventoryProject-Setup-3.8.22.exe" in _text(LAUNCH_BAT)
    assert "InventoryProject-Setup-3.8.22.exe" in _text(OPEN_APP_BAT)
    # No stale 3.4.4 current-version refs remain in the bumped files
    # (history lines in VERSIONING.md / older test docstrings keep
    # their own 3.4.4 mentions and are out of scope here).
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


# ---------------------------------------------------------------------------
# (f) Installer: separate desktop-icon question for the Control Panel
# ---------------------------------------------------------------------------

def _section(text, name):
    """The [name] section of the .iss (up to the next [Section])."""
    start = text.index("[" + name + "]")
    rest = text[start + len(name) + 2:]
    match = re.search(r"\n\[[A-Za-z]+\]", rest)
    return rest if match is None else rest[:match.start()]


def iss_panel_task_ok(text):
    """Single desktopicon task covering panel + web app icons."""
    tasks = _section(text, "Tasks")
    return ('Name: "desktopicon"; Description: "Create desktop shortcuts '
            '(Control Panel + Web App)"' in tasks
            and "desktopicon_panel" not in text)


def iss_panel_icon_ok(text):
    """Both desktop icons exist under the single task: panel launcher
    and the web-app launcher (open_app.bat). 3.5.9: the two launchers
    must use DIFFERENT icons -- panel.ico for the control panel and
    app.ico for the web app -- so they can be told apart."""
    icons = _section(text, "Icons")
    panel_hits = [ln for ln in icons.splitlines()
                  if "{autodesktop}\\Inventory Project Control Panel" in ln]
    web_hits = [ln for ln in icons.splitlines()
                if "{autodesktop}\\Inventory Project (Web App)" in ln]
    if len(panel_hits) != 1 or len(web_hits) != 1:
        return False
    panel_icon = "{app}\\tools\\build\\panel.ico"
    app_icon = "{app}\\tools\\build\\app.ico"
    return ("launch_control_panel.bat" in panel_hits[0]
            and 'WorkingDir: "{app}"' in panel_hits[0]
            and "IconFilename: \"%s\"" % panel_icon in panel_hits[0]
            and "Tasks: desktopicon" in panel_hits[0]
            and "open_app.bat" in web_hits[0]
            and 'WorkingDir: "{app}"' in web_hits[0]
            and "IconFilename: \"%s\"" % app_icon in web_hits[0]
            and "Tasks: desktopicon" in web_hits[0])


def iss_panel_menu_icon_ok(text):
    """The Start-menu panel entry uses panel.ico too (the browser entry
    keeps app.ico); panel.ico must also be installed by [Files].

    NOTE: _section(text, "Files") cannot be used -- the file header
    mentions "[Files]" in comments, so index() finds those first.
    """
    icons = _section(text, "Icons")
    menu_hits = [ln for ln in icons.splitlines()
                 if ln.startswith('Name: "{group}\\Inventory Project"')]
    source = 'Source: "panel.ico"; DestDir: "{app}\\tools\\build"'
    return (len(menu_hits) == 1
            and "launch_control_panel.bat" in menu_hits[0]
            and 'IconFilename: "{app}\\tools\\build\\panel.ico"'
            in menu_hits[0]
            and source in text)


def iss_is_ascii(text):
    try:
        text.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def test_iss_panel_desktop_task_and_icon():
    text = _text(ISS)
    assert iss_panel_task_ok(text)
    assert iss_panel_icon_ok(text)
    assert iss_panel_menu_icon_ok(text)
    assert iss_is_ascii(text)
    # Exactly one desktop-shortcut question (no duplicate panel task,
    # and both icons used to launch the panel before 3.5.9).
    tasks = _section(text, "Tasks")
    assert tasks.count('Name: "desktopicon"') == 1
    assert "desktopicon_panel" not in text


def test_iss_panel_checks_fail_on_old_iss():
    # Pre-fix reconstruction: without the single task / web icon the
    # checks must fail (the old .iss asked twice and both icons
    # launched the panel).
    text = _text(ISS)
    without_task = text.replace(
        'Name: "desktopicon"; Description: "Create desktop shortcuts '
        '(Control Panel + Web App)"; GroupDescription: "{cm:AdditionalIcons}"\n', "")
    assert without_task != text  # the line was really there to remove
    assert iss_panel_task_ok(without_task) is False
    without_icon = text.replace(
        'Name: "{autodesktop}\\Inventory Project (Web App)"; '
        'Filename: "{app}\\tools\\build\\open_app.bat"; '
        'WorkingDir: "{app}"; IconFilename: "{app}\\tools\\build\\app.ico"; '
        'Tasks: desktopicon\n', "")
    assert without_icon != text
    assert iss_panel_icon_ok(without_icon) is False
    # 3.5.9: both panel entries must use panel.ico, not app.ico.
    with_old_icon = text.replace(
        'Filename: "{app}\\tools\\build\\launch_control_panel.bat"; '
        'WorkingDir: "{app}"; IconFilename: "{app}\\tools\\build\\panel.ico"; '
        'Tasks: desktopicon\n',
        'Filename: "{app}\\tools\\build\\launch_control_panel.bat"; '
        'WorkingDir: "{app}"; IconFilename: "{app}\\tools\\build\\app.ico"; '
        'Tasks: desktopicon\n')
    assert with_old_icon != text
    assert iss_panel_icon_ok(with_old_icon) is False
    # ... and panel.ico must actually be installed by [Files].
    no_source = text.replace(
        'Source: "panel.ico"; DestDir: "{app}\\tools\\build"; '
        'Flags: ignoreversion\n', "")
    assert no_source != text
    assert iss_panel_menu_icon_ok(no_source) is False
    # A non-ASCII description would break Inno 7.0 compilation.
    assert iss_is_ascii(text.replace(
        "Create desktop shortcuts (Control Panel + Web App)",
        "میان‌بر دسکتاپ پنل کنترل")) is False


# ---------------------------------------------------------------------------
# (g) UI structure: scrollable, RTL, header band, never 0.0.0
# Needs a display: run under xvfb-run; skips in a plain pytest run.
# ---------------------------------------------------------------------------

@pytest.fixture()
def tk_root():
    try:
        import tkinter as tk
    except ImportError:
        pytest.skip("tkinter is not available")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display (run under xvfb-run)")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def _import_panel():
    panel_dir = os.path.join(ROOT, "tools", "control_panel")
    if panel_dir not in sys.path:
        sys.path.insert(0, panel_dir)
    import panel as panel_mod  # noqa: F401
    return panel_mod


def _walk_widgets(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk_widgets(child)


def test_ui_is_scrollable(tk_root, tmp_path, monkeypatch):
    import tkinter as tk
    panel = _import_panel()
    proj = make_project(tmp_path, version="3.4.4")
    monkeypatch.setattr(panel, "ROOT", proj)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    tk_root.geometry("760x880")
    tk_root.deiconify()
    for _ in range(6):
        tk_root.update_idletasks()
        tk_root.update()
    classes = [w.winfo_class() for w in _walk_widgets(tk_root)]
    assert "Canvas" in classes, classes
    assert "TScrollbar" in classes, classes
    # Card titles are inside labels, not Labelframe titles (the
    # clam theme draws those reversed/unshaped for Persian).
    assert "TLabelframe" not in classes, classes
    canvas = ui["canvas"]
    # The content window is anchored NW at (0, 0) and tracks the
    # canvas width. (The old "ne" anchoring left the embedded
    # window at its requested size anchored to a moving point:
    # blank-white panel until maximize.) The scrollregion covers
    # the full content height once the inner frame lays out.
    wins = canvas.find_withtag("all")
    assert len(wins) == 1, wins
    assert canvas.itemcget(wins[0], "anchor") == "nw"
    assert canvas.coords(wins[0]) == [0.0, 0.0]
    assert canvas.cget("scrollregion") != "", canvas.cget("scrollregion")
    # Mouse-wheel bindings exist (Windows + Linux).
    assert tk_root.bind_all("<MouseWheel>"), "no <MouseWheel> binding"
    assert tk_root.bind_all("<Button-4>"), "no <Button-4> binding"
    assert tk_root.bind_all("<Button-5>"), "no <Button-5> binding"
    # The scrollbar drives the canvas.
    assert ui["scrollbar"].cget("command")
    # Content fits the canvas width (nothing clipped on the
    # right) and the whole height is reachable by scrolling:
    # at the very bottom the viewport end reaches the end of
    # the scroll region, which covers the full content height.
    assert ui["inner"].winfo_width() <= canvas.winfo_width() + 2, (
        ui["inner"].winfo_width(), canvas.winfo_width())
    region = [float(v) for v in canvas.cget("scrollregion").split()]
    assert region[3] >= ui["inner"].winfo_reqheight() - 1, region
    canvas.yview_moveto(1.0)
    tk_root.update_idletasks()
    assert canvas.canvasy(canvas.winfo_height()) >= region[3] - 1
    # Mouse wheel scrolls: one full notch, and fractional deltas
    # (high-resolution wheels) accumulated to a full notch.
    canvas.yview_moveto(0.0)
    canvas.event_generate("<MouseWheel>", delta=-120)
    tk_root.update_idletasks()
    assert canvas.yview()[0] > 0, canvas.yview()
    canvas.yview_moveto(0.0)
    for _ in range(4):
        canvas.event_generate("<MouseWheel>", delta=-40)
    tk_root.update_idletasks()
    assert canvas.yview()[0] > 0, canvas.yview()
    # Wheel over inner widgets (button / log text / label), not
    # only over the bare canvas: events targeted at descendants
    # of the canvas window must scroll the page too.
    for target in (ui["start_btn"], ui["log_text"], ui["status_label"]):
        canvas.yview_moveto(0.0)
        target.event_generate("<MouseWheel>", delta=-120)
        tk_root.update_idletasks()
        assert canvas.yview()[0] > 0, (target, canvas.yview())


def test_ui_rtl_alignment(tk_root, tmp_path, monkeypatch):
    panel = _import_panel()
    proj = make_project(tmp_path, version="3.4.4")
    monkeypatch.setattr(panel, "ROOT", proj)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    assert str(ui["title_label"].cget("anchor")) == "e"
    assert str(ui["status_label"].cget("anchor")) == "e"
    assert str(ui["status_label"].cget("justify")) == "right"
    assert str(ui["port_entry"].cget("justify")) == "right"
    assert str(ui["pass1_entry"].cget("justify")) == "right"
    assert str(ui["pass2_entry"].cget("justify")) == "right"
    # Form rows are RTL: the label sits RIGHT of its entry (Tk
    # grids grow left-to-right, so the label is the last column).
    tk_root.geometry("760x880")
    tk_root.deiconify()
    for _ in range(4):
        tk_root.update_idletasks()
        tk_root.update()
    port_entry = ui["port_entry"]
    port_label = next(
        w for w in port_entry.master.winfo_children()
        if w.winfo_class() == "TLabel"
        and "پورت" in str(w.cget("text")))
    assert port_label.winfo_rootx() > port_entry.winfo_rootx(), (
        port_label.winfo_rootx(), port_entry.winfo_rootx())
    # Card actions: refresh lives in the status card (bottom
    # row), and the paired buttons are equal grid columns with
    # the primary action in the right-hand column.
    assert str(ui["refresh_btn"].master) == str(ui["status_label"].master)
    assert ui["change_port_btn"].grid_info()["column"] == 1
    assert ui["auto_port_btn"].grid_info()["column"] == 0
    assert ui["install_auto_btn"].grid_info()["column"] == 1
    assert ui["uninstall_auto_btn"].grid_info()["column"] == 0


def test_tk_scaling_matches_system_dpi(monkeypatch):
    panel = _import_panel()
    # 1.25 at 100%, scaled up with the display so the apparent font
    # size survives DPI awareness (150% -> 1.875).
    monkeypatch.setattr(panel, "_system_dpi", lambda: 96)
    assert panel._tk_scaling() == 1.25
    monkeypatch.setattr(panel, "_system_dpi", lambda: 144)
    assert panel._tk_scaling() == 1.875
    monkeypatch.setattr(panel, "_system_dpi", lambda: 120)
    assert abs(panel._tk_scaling() - 1.5625) < 1e-9


def test_gui_python_cmd_prefers_pythonw(tmp_path, monkeypatch):
    panel = _import_panel()
    logic = panel.logic
    gui = tmp_path / "pythonw.exe"; gui.write_bytes(b"")
    con = tmp_path / "python.exe"; con.write_bytes(b"")
    out = logic._gui_python_cmd([str(con), "-m", "x"])
    assert out == [str(gui), "-m", "x"], out
    # Bare names resolve through PATH.
    monkeypatch.setattr(
        logic.shutil, "which",
        lambda name: "/fake/" + name if name == "pythonw" else None)
    assert logic._gui_python_cmd(["python", "-m", "x"]) == ["pythonw", "-m", "x"]
    monkeypatch.setattr(logic.shutil, "which", lambda name: None)
    assert logic._gui_python_cmd(["python", "-m", "x"]) == ["python", "-m", "x"]
    assert logic._gui_python_cmd(["py", "-3"]) == ["py", "-3"]
    assert logic._gui_python_cmd([]) == []


def test_status_address_line_segment_order(tk_root, tmp_path, monkeypatch):
    import time
    panel = _import_panel()
    proj = make_project(tmp_path, version="3.4.4")
    monkeypatch.setattr(panel, "ROOT", proj)
    st = {"version": "3.4.4", "label": "", "running": False,
          "port_state": "FREE", "port": 8000, "pid": 0, "license": None,
          "license_error": None, "autostart": "not_installed",
          "is_admin": True}
    monkeypatch.setattr(panel.logic, "server_status", lambda root: st)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    ui["refresh_status"]()
    for _ in range(40):
        tk_root.update()
        time.sleep(0.05)
    text = ui["status_var"].get()
    # Tk lays out LTR segments: URL first logically so «آدرس» reads
    # first in RTL. No directional isolates (they render as boxes).
    assert "http://localhost:8000 :آدرس" in text, text
    assert "\u2066" not in text and "\u2069" not in text, text


def test_fit_width_widens_for_buttons():
    panel = _import_panel()
    assert panel._fit_width(900, 1920, 760) == 900
    assert panel._fit_width(500, 1920, 760) == 760
    assert panel._fit_width(2000, 1920, 760) == 1904


def test_needed_width_counts_scrollbar_before_mapping(tk_root, tmp_path,
                                                     monkeypatch):
    """3.5.8 follow-up: the width fit must use the scrollbar's REQUESTED
    width. While the window is still withdrawn winfo_width() is 1 (not
    0), so `winfo_width() or 17` returned 1 and the window opened ~20 px
    too narrow -- the install-autostart button was clipped by 5 px."""
    panel = _import_panel()
    proj = make_project(tmp_path, version="3.4.4")
    monkeypatch.setattr(panel, "ROOT", proj)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    tk_root.update_idletasks()

    sb = ui["scrollbar"].winfo_reqwidth()
    assert sb > 1, sb  # the old code read winfo_width() == 1 here
    body = max(ui["change_port_btn"].master.master.winfo_reqwidth(),
               ui["install_auto_btn"].master.master.winfo_reqwidth())
    needed = panel._needed_window_width(ui)
    # Two equal cards + 10 px column gap + 36 px inner padding + scrollbar.
    assert needed >= body * 2 + 10 + 36 + sb, (needed, body, sb)
    # The content frame's own request is the authoritative minimum.
    assert needed >= ui["inner"].winfo_reqwidth() + sb


def test_events_log_has_no_rtl_reordering_anymore():
    """3.6.3: the Events log is English/LTR. The 3.5.9 visual-order
    reversal (_rtl_visual) is gone -- English lines are drawn
    exactly as appended, in the order they were appended."""
    panel = _import_panel()
    assert not hasattr(panel, "_rtl_visual")
    assert not hasattr(panel, "_has_persian")
    # Wrapping still happens, in logical order, without reordering.
    line = "Server started on port 8000 OK"
    assert " ".join(panel._wrap_words(line, len, 12)) == line


def test_append_log_writes_words_in_appended_order(tk_root, tmp_path, monkeypatch):
    """The log widget receives the words in the order appended."""
    panel = _import_panel()
    proj = make_project(tmp_path, version="3.4.4")
    monkeypatch.setattr(panel, "ROOT", proj)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    ui["append_log"]("Starting server…")
    ui["append_log"]("GET /api/state 200 OK")
    lines = ui["log_text"].get("1.0", "end-1c").splitlines()
    assert len(lines) == 2, lines
    assert lines[0] == "Starting server…", lines[0]
    # No RTL marks in the English log.
    assert panel._RLM not in lines[0]
    assert lines[1] == "GET /api/state 200 OK", lines[1]


PANEL_ICO = os.path.join(ROOT, "tools", "build", "panel.ico")


def _ico_entries(path):
    """(width, height, bytes_in_resource, offset) for every ICO entry."""
    data = open(path, "rb").read()
    assert data[:4] == b"\x00\x00\x01\x00", "not an .ico"
    count = struct.unpack("<H", data[4:6])[0]
    entries = []
    for i in range(count):
        off = 6 + 16 * i
        w = data[off] or 256
        h = data[off + 1] or 256
        nbytes, offset = struct.unpack("<II", data[off + 8:off + 16])
        entries.append((w, h, nbytes, offset, len(data)))
    return entries


def test_panel_icon_is_a_multi_size_ico():
    """3.5.9: the control panel has its own icon, so it can be told
    apart from the Web App / PWA icon."""
    assert os.path.isfile(PANEL_ICO), PANEL_ICO
    entries = _ico_entries(PANEL_ICO)
    sizes = [(w, h) for w, h, _, _, _ in entries]
    assert len(entries) >= 7, sizes
    for want in ((16, 16), (32, 32), (48, 48), (256, 256)):
        assert want in sizes, sizes
    assert all(w == h for w, h in sizes), sizes
    for _w, _h, nbytes, offset, total in entries:
        assert nbytes > 0, entries
        assert offset + nbytes <= total, entries


def test_panel_window_and_shortcuts_use_panel_icon():
    src = _text(os.path.join(ROOT, "tools", "control_panel", "panel.py"))
    assert "iconbitmap(default=PANEL_ICON)" in src
    # PANEL_ICON must resolve to the icon that actually ships.
    panel = _import_panel()
    assert os.path.normcase(panel.PANEL_ICON) == \
        os.path.normcase(os.path.abspath(PANEL_ICO))
    assert os.path.isfile(panel.PANEL_ICON)


def test_initial_geometry_fits_work_area():
    panel = _import_panel()
    # Full-size panel centred when the work area is large enough.
    assert panel._initial_geometry(0, 0, 1920, 1040) == (760, 880, 580, 80)
    # On smaller screens the window shrinks to fit (never taller
    # or wider than the work area, never negative offsets).
    for wa in ((0, 0, 1280, 800), (10, 20, 800, 600), (0, 0, 640, 480)):
        x0, y0, ww, hh = wa
        w, h, x, y = panel._initial_geometry(x0, y0, ww, hh)
        assert x >= x0 and y >= y0 and x + w <= x0 + ww and y + h <= y0 + hh, wa


def test_ui_header_shows_real_version(tk_root, tmp_path, monkeypatch):
    panel = _import_panel()
    proj = make_project(tmp_path, version="3.4.4")
    monkeypatch.setattr(panel, "ROOT", proj)
    ui = panel.build_panel(tk_root, proj, auto_refresh=False)
    # The header shows the version through fa_digits (Persian digits,
    # dots kept -- same as every other version line in the panel).
    assert logic.fa_digits("3.4.4") in ui["version_var"].get(), \
        ui["version_var"].get()
    assert "0.0.0" not in ui["version_var"].get()
    assert ui["port_var"].get() == "8000"


def test_ui_no_version_when_root_missing(tk_root, monkeypatch):
    panel = _import_panel()
    monkeypatch.setattr(panel, "ROOT", None)
    ui = panel.build_panel(tk_root, None, auto_refresh=False)
    assert ui["version_var"].get() == "—"
    assert ui["port_var"].get() == "8000"
    assert "0.0.0" not in ui["version_var"].get()
    assert "0.0.0" not in ui["status_var"].get()
    ui["refresh_status"]()
    assert "پوشهٔ پروژه پیدا نشد" in ui["status_var"].get()
    assert "0.0.0" not in ui["status_var"].get()


def test_ensure_root_picker_flow(tk_root, tmp_path, monkeypatch):
    panel = _import_panel()
    proj = make_project(tmp_path, version="3.4.4")
    # Contain the remembered-folder write inside tmp. On Windows the file
    # lives under %APPDATA% (XDG is ignored), so both are redirected.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    # Simulate the reported scenario: discovery finds nothing
    # (panel launched outside any project folder).
    monkeypatch.setattr(panel.logic, "find_project_root",
                        lambda *a, **kw: None)
    monkeypatch.setattr(panel, "ROOT", None)
    assert panel.ensure_root(ask_directory=lambda: proj) == proj
    assert panel.ROOT == proj
    assert panel.logic.read_remembered_root() == proj
    # Cancel: clean None, nothing remembered.
    monkeypatch.setattr(panel, "ROOT", None)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg2"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata2"))
    assert panel.ensure_root(ask_directory=lambda: "") is None
    assert panel.ROOT is None
    # An already-valid ROOT never asks.
    monkeypatch.setattr(panel, "ROOT", proj)

    def _spy():
        raise AssertionError("picker must not be called")

    assert panel.ensure_root(ask_directory=_spy) == proj
