"""Behavioral regression for all Grid table enhancements."""
import json
import re
import subprocess
from pathlib import Path

PAGE = Path(__file__).parents[1] / 'app' / 'frontend' / 'index.html'


def function(name):
    src = PAGE.read_text(encoding='utf-8')
    match = re.search(r'function ' + name + r'\([^)]*\)\{.*?\n\}', src, re.S)
    assert match, name
    return match.group(0)


def test_all_grids_have_row_numbers_and_no_frozen_columns():
    html = PAGE.read_text(encoding='utf-8')
    assert function('prepareGrids')
    assert 'syncPinnedGrids' not in html
    assert 'grid-pin' not in html


def test_scrolling_buttons_follow_actual_boundaries_and_equal_steps():
    src = function('syncGridControls')
    assert 'scrollWidth' in src and 'clientWidth' in src
    assert 'scrollLeft' in src
    assert 'gridStep' in PAGE.read_text(encoding='utf-8')


def test_feasibility_controls_share_modal_stacking_context():
    html = PAGE.read_text(encoding='utf-8')
    assert 'body.light .grid-arrow:hover,body.light .grid-arrow:focus-visible' in html
    assert '.grid-arrow.feas-grid-arrow' in html
    assert "floatRoot=scope===view?document.body:scope.closest('.overlay')" in html
    assert "buttonRoot=wrapper.closest('.overlay')||document.body" in html
    assert 'syncStickyGridHeaders();' in html.split('function openFeasibilityModal(){',1)[1]


def test_sticky_header_tracks_vertical_scroller_and_table_end():
    src = function('syncStickyGridHeaders')
    assert 'grid.getBoundingClientRect()' in src
    assert 'Math.min' in src
    # The floating copy follows the horizontally scrolled table through an
    # absolute left/width pair (plus refreshFloatCopy for per-column changes),
    # not a single table-wide transform any more.
    assert 'copy.style.left' in src
    assert 'refreshFloatCopy' in src
    assert 'modal-body' in src


def test_bom_card_header_and_buttons_stay_above_floating_header():
    html = PAGE.read_text(encoding='utf-8')
    assert '.prj-use>.t{position:sticky;top:0;z-index:26;' in html
    assert '.ghf-wrap{position:fixed;z-index:25;' in html
    assert '.ghf-card::after' in html and '.ghf-card::before' in html
    src = function('syncStickyGridHeaders')
    assert 'cgHead' in src
    assert 'visBot' in src
    sched = function('scheduleStickyListOffset')
    assert "view.addEventListener('scroll',()=>{syncStickyGridHeaders();" in sched


def test_ui_fixes_banner_tabs_export_toolbar_corners_and_mobile():
    html = PAGE.read_text(encoding='utf-8')
    assert 'id="modeBanner"' not in html
    assert '.banner.preview' not in html and '.banner.edit' not in html
    assert html.index('id="tab-pur"') < html.index('id="tab-set"')
    assert '<button class="primary" onclick="openPartsXlsx(\'${view}\')"' in html
    assert '>⬆ Export in Excel</button>`' in html
    assert 'margin-right:auto;justify-content:flex-end;' in html
    assert ".ghf-wrap::before,.ghf-wrap::after{content:\"\";position:absolute;top:-1px;width:11px;height:11px;z-index:2;}" in html
    assert ".overlay .req-table-wrap" in function('syncStickyGridHeaders')
    assert "grid.closest('.prj-use,.history-section,.modal,.detail-card')" in function('syncStickyGridHeaders')
    # Item 10: the mobile sidebar is the floating glass card, not an opaque
    # full-height drawer.
    assert "#sideBar .side-inner{top:calc(var(--topbar-h,59px) + 10px);bottom:10px;right:10px;width:min(86vw,340px);padding:12px}" in html
    assert "background:var(--glass-bg)" in html
    assert ".unas-main,.idle-main{width:100%;max-width:100%;min-width:0;}" in html
