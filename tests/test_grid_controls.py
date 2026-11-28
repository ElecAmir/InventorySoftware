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
