"""Item 10 — floating glass side panel (approved sample 3) invariants.

Static checks on the shipped frontend: chevron handle with no three dots,
pin-icon-only button with a state-aware tooltip, one glass definition shared
by hover-open and pinned states (no pinned background override), and the
Escape-closes-unpinned behaviour.
"""
import os
import re

INDEX = os.path.join(os.path.dirname(__file__), "..", "app", "frontend", "index.html")


def _html():
    with open(INDEX, encoding="utf-8") as f:
        return f.read()


def test_handle_is_chevron_without_dots_or_hamburger():
    html = _html()
    m = re.search(r'<button id="sideIcon".*?</button>', html, re.S)
    assert m, "sideIcon handle missing"
    handle = m.group(0)
    assert "<svg" in handle and "<polyline" in handle  # chevron arrow
    assert "☰" not in handle
    assert "grip" not in handle and "…" not in handle and "..." not in handle


def test_pin_button_icon_only_with_tooltip():
    html = _html()
    m = re.search(r'<button id="sideToggle".*?</button>', html, re.S)
    assert m, "sideToggle pin button missing"
    btn = m.group(0)
    assert "<svg" in btn
    text = re.sub(r"<[^>]+>", "", btn).strip()
    assert text == "", "pin button must be icon only, got %r" % text
    assert "ثابت کن" not in html
    assert 'data-tip="ثابت کردن پنل"' in btn
    # state-aware tooltip flip in updateSidebar
    assert "ui.sidePin?'بستن پنل':'ثابت کردن پنل'" in html
    assert ".side-toggle:hover::after" in html


def test_one_glass_definition_no_pinned_background_override():
    html = _html()
    assert "--glass-bg:rgba(237,241,247,1)" in html  # light: opaque page bg (v3.8.29, no blur, no ghost text)
    assert "--glass-bg:rgba(13,16,23,1)" in html      # dark: opaque page bg (v3.8.29, no blur, no ghost text)
    assert "background:var(--glass-bg)" in html
    assert "backdrop-filter:blur(20px)" not in html  # v3.8.28: blur repaint jank removed
    # pinning must never repaint the card
    assert not re.search(r"\.pinned[^{]*\.side-inner[^{]*\{[^}]*background", html)
    assert not re.search(r"#sideBar\.pinned[^{]*\{[^}]*background", html)
    # pinned reserves content space instead
    assert "body.side-pinned main{padding-right:min(372px,88vw);}" in html


def test_escape_closes_unpinned_and_second_pin_press_closes():
    html = _html()
    assert "e.key==='Escape'&&!ui.sidePin&&ui.sideHover" in html
    assert "if(ui.sidePin){ui.sidePin=false;ui.sideHover=false;}" in html
