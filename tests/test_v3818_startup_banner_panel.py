"""v3.8.22: English startup banner / port-in-use guard + glass panel
background matching the page background in both themes."""
import importlib.util
import re
import socket
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


banner = _load("startup_banner", "app/startup_banner.py")


def test_banner_is_english_with_version_port_url():
    lines = banner.banner_lines("3.8.22", 8000)
    text = "\n".join(lines)
    assert "Inventory Project v3.8.22" in text
    assert "Port: 8000" in text
    assert "http://localhost:8000" in text
    assert text.isascii()  # Persian cannot render in the server console


def test_port_in_use_message_is_english_and_actionable():
    text = "\n".join(banner.port_in_use_lines(8000))
    assert "ERROR: Port 8000 is already in use." in text
    assert "Another server instance is probably already running" in text
    assert "Close that server first, then run this one again." in text
    assert "This instance was NOT started." in text
    assert text.isascii()


def test_port_check_against_a_real_listener():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        assert banner.port_is_free("127.0.0.1", port) is False
    finally:
        listener.close()
    assert banner.port_is_free("127.0.0.1", port) is True


def test_launch_paths_use_the_guard():
    run_server = (ROOT / "tools/server/run_server.py").read_text(
        encoding="utf-8")
    main = (ROOT / "app/main.py").read_text(encoding="utf-8")
    for src in (run_server, main):
        assert "startup_banner.check_port_or_report" in src
        assert "startup_banner.banner_lines" in src
        assert "port_in_use_lines" in src
    # Control-panel Events messages carry the same guidance.
    panel = (ROOT / "tools/control_panel/panel_logic.py").read_text(
        encoding="utf-8")
    assert "already running; close it first" in panel
    assert "already in use by another" in panel


def _hex_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def test_glass_tint_is_page_background_in_both_themes():
    html = (ROOT / "app/frontend/index.html").read_text(encoding="utf-8")
    bgs = re.findall(r"--bg:(#[0-9a-f]{6});", html)
    glass = re.findall(
        r"--glass-bg:rgba\((\d+),(\d+),(\d+),([\d.]+)\);", html)
    assert len(bgs) == 2 and len(glass) == 2  # dark, then light
    for bg, (r, g, b, _alpha) in zip(bgs, glass):
        # Pinned over the page background, the glass composites to
        # exactly --bg; hover and pinned share the one definition.
        assert (int(r), int(g), int(b)) == _hex_rgb(bg)
    # saturate() would recolour the backdrop and break the match.
    panel_css = [r for r in re.findall(r"#sideBar \.side-inner\{[^}]+\}", html)
                 if "position:fixed" in r][0]
    assert "saturate" not in panel_css
    assert "background:var(--glass-bg)" in panel_css
    assert ".pinned" not in panel_css  # no pinned background override


def test_pbs_horizontal_spine_and_equal_siblings():
    html = (ROOT / "app/frontend/index.html").read_text(encoding="utf-8")
    # One ul-drawn spine per sibling group, first-to-last centre, parent
    # colour; per-li spine segments (cut before the last sibling by the
    # vertical view's last-child rule) are gone.
    assert ".pbs-tree.pbs-horiz ul::before" in html
    assert "--pbs-spine-top" in html and "--pbs-spine-bottom" in html
    assert ".pbs-tree.pbs-horiz li::before{display:none;}" in html
    # 3.8.24 stage C superseded the horizontal-only equalizer:
    # pbsEqualizeSiblings covers BOTH orientations (vertical was never
    # equalized — MD-750 boards 190x87/193x87/196x107) and sets spine
    # vars only after every group is pinned (ancestor spines were cut).
    # pbsEqualizeHoriz remains as a back-compat alias.
    assert "function pbsEqualizeSiblings(root){" in html
    assert "pbsEqualizeSiblings(root);" in html  # hooked in pbsZoomInitAll
    assert "function pbsEqualizeHoriz(root){pbsEqualizeSiblings(root);}" in html
    assert ".pbs-tree li:last-child::before{display:none;}" in html


def test_installer_ships_startup_banner():
    iss = (ROOT / "tools/build/InventoryProject.iss").read_text(
        encoding="utf-8")
    assert 'app\\startup_banner.py' in iss
