"""3.8.24 stage C (item 6): PBS sibling boxes equal in BOTH orientations.

Measured cause on the demo MD-750 tree (درایو موتور BLDC مدل MD-750 ->
الکترونیک -> برد قدرت/کنترل/گیت‌درایور MD-750):
- 3.8.18 equalized horizontal only; vertical boards were
  190x87 / 193x87 / 196x107 (gate meta wraps with qty) and the top
  level 121x87 vs 112x87 (chevron padding).
- 3.8.18 set each horizontal group's spine vars while pinning that
  group, in document order; pinning descendant groups afterwards grew
  ancestor li boxes and moved their centres, leaving ancestor spines
  stale/cut (MD-750 top spine 168.5..488.5 vs centres 188.5..528.5).

Fix contract pinned here (geometry itself is verified in a real
browser: every group equal to the pixel, spine == first/last centre,
page + feasibility + minimap + snapshot, edit mode on/off):
- pbsEqualizeSiblings runs for every live .pbs-tree, vertical and
  horizontal, hooked in pbsZoomInitAll (page + feasibility renders);
- four phases: clear all pins, measure all groups, pin all groups,
  then set spine vars from final centres;
- minimap/snapshot clones are excluded from equalizing (they inherit
  the inline pins + spine vars); snapshot re-equalizes before
  measuring; font loading re-equalizes without stealing user zoom;
- node content is flex-centred in both orientations; the vertical
  bar is one parent-colour line (--pbs-bar), drops/arrows keep the
  child colour, like the horizontal spine/stubs.
"""
import os

import pytest

INDEX = os.path.join(os.path.dirname(__file__), "..",
                     "app", "frontend", "index.html")


@pytest.fixture(scope="module")
def html():
    with open(INDEX, encoding="utf-8", newline="") as f:
        return f.read().replace("\r", "")


def _equalize_body(html):
    start = html.index("function pbsEqualizeSiblings(root){")
    end = html.index("/* Back-compat name", start)
    return html[start:end]


def test_equalize_both_orientations_hooked(html):
    assert "function pbsEqualizeSiblings(root){" in html
    # Hooked for every render that builds a diagram (page + feasibility
    # both funnel through pbsZoomInitAll).
    init = html[html.index("function pbsZoomInitAll(root){"):]
    init = init[:init.index("\n}\n")]
    assert "pbsEqualizeSiblings(root);" in init
    # Not gated on the horizontal class any more.
    body = _equalize_body(html)
    assert "querySelectorAll('.pbs-tree.pbs-horiz ul')" not in body
    assert "tree.classList.contains('pbs-horiz')" in body


def test_equalize_phase_order_spine_last(html):
    body = _equalize_body(html)
    clear = body.index("n.style.width='';n.style.height='';")
    measure = body.index("w=Math.max(w,n.offsetWidth)")
    pin = body.index("n.style.width=g.w+'px';n.style.height=g.h+'px';")
    spine = body.index("g.ul.style.setProperty('--pbs-spine-top'")
    assert clear < measure < pin < spine
    # Spine spans first-to-last node centre exactly; single child has
    # no spine (the two 16px stubs meet).
    assert "cy(g.nodes[0])" in body
    assert "cy(g.nodes[g.nodes.length-1])" in body
    assert "g.ul.classList.toggle('pbs-single',g.nodes.length<2)" in body


def test_clones_excluded_but_inherit_pins(html):
    body = _equalize_body(html)
    assert "tree.closest('.pbs-mini-clone')" in body
    assert "tree.closest('[data-pbs-snap-stage]')" in body
    # Snapshot re-equalizes the live tree before measuring/cloning and
    # marks its stage so the font hook cannot disturb the capture.
    snap = html[html.index("function pbsSnapRender(wEl){"):]
    snap = snap[:snap.index("function pbsSnapPdf")]
    assert "pbsEqualizeSiblings(container);" in snap
    assert snap.index("pbsEqualizeSiblings(container);") < \
        snap.index("var W=tree.offsetWidth")
    assert "stage.setAttribute('data-pbs-snap-stage','1');" in snap
    # Minimap clone sized from exact layout size, not rounded rect/scale.
    mini = html[html.index("function pbsMiniBuild(container){"):]
    mini = mini[:mini.index("function pbsMiniSync")]
    assert "var cw=target.offsetWidth;" in mini
    assert "getBoundingClientRect().width/s0" not in mini


def test_font_reload_reequalizes_without_stealing_zoom(html):
    assert "function pbsFontHook(){" in html
    assert "document.fonts.addEventListener('loadingdone',run)" in html
    assert "document.fonts.ready.then(run)" in html
    hook = html[html.index("function pbsFontReequalize(){"):]
    hook = hook[:hook.index("function pbsZoomInitAll")]
    assert "pbsEqualizeSiblings(document);" in hook
    # Refit only a view still exactly at its fit state.
    assert "Math.abs(st.s-st.fitS)" in hook
    assert "pbsMiniBuild(c);" in hook


def test_node_centred_and_vertical_bar_parent_colour(html):
    # Flex-centred content on the base node (both orientations), not
    # only under .pbs-horiz.
    assert ".pbs-node{position:relative;display:flex;" \
        "flex-direction:column;justify-content:center;" in html
    assert ".pbs-tree.pbs-horiz .pbs-node{display:flex" not in html
    # Vertical bar: parent colour captured on .pbs-kids; the drop
    # (border-left) and arrow keep the child colour.
    assert ".pbs-kids{position:relative;padding-top:32px;" \
        "--pbs-bar:var(--pbs-line,var(--border));}" in html
    assert "border-top:2px solid var(--pbs-bar," in html
    assert ".pbs-tree li::after{left:50%;width:50%;" \
        "border-left:2px solid var(--pbs-line,var(--border));}" in html
    # Horizontal spine/stub geometry unchanged: spine at right:-16,
    # stub 16px from node edge to spine, single-child spine hidden.
    assert ".pbs-tree.pbs-horiz ul::before{content:'';position:absolute;" \
        "right:-16px;top:var(--pbs-spine-top,50%);" in html
    assert ".pbs-tree.pbs-horiz ul.pbs-single::before{display:none;}" in html
    assert ".pbs-tree.pbs-horiz li::after{top:50%;margin-top:-1px;" \
        "height:0;border-top:2px solid var(--pbs-line,var(--border));" in html
