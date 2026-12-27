"""v3.8.29: floating panel fully opaque — no ghost table text through it.

3.8.28 removed backdrop blur (shake) with alpha .92; without blur the 8%
show-through stayed sharp and collided with panel categories. Alpha 1 in
both themes, still exactly --bg so pinned matches the page, still no blur.
"""
import pathlib, re
HTML = pathlib.Path("app/frontend/index.html").read_text(encoding="utf-8")

def test_glass_bg_fully_opaque_both_themes():
    glass = re.findall(r"--glass-bg:rgba\((\d+),(\d+),(\d+),([\d.]+)\);", HTML)
    assert len(glass) == 2
    for r, g, b, alpha in glass:
        assert float(alpha) == 1.0

def test_panel_and_rail_share_opaque_glass_no_blur():
    panel = HTML.split("#sideBar .side-inner{position:fixed")[1].split("}")[0]
    rail = HTML.split(".side-rail-icon{")[1].split("}")[0]
    assert "background:var(--glass-bg)" in panel
    assert "background:var(--glass-bg)" in rail
    assert "backdrop-filter" not in panel and "backdrop-filter" not in rail
