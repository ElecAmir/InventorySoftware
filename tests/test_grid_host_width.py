"""Regression checks for internally scrolling, fixed-column inventory tables."""
import re
from pathlib import Path

FRONTEND = Path(__file__).parents[1] / 'app' / 'frontend' / 'index.html'


def test_table_scroll_does_not_expand_parent_card():
    html = FRONTEND.read_text(encoding='utf-8')
    assert '.prj-use-list>.rpt-table{max-width:100%;overflow-x:auto;' in html
    assert '.prj-use.grid-host-wide' not in html
    assert 'syncWideGridHosts' not in html
    assert '.grid-arrow' in html
    assert 'grid-pin' not in html


def test_column_visibility_remains_user_configurable():
    html = FRONTEND.read_text(encoding='utf-8')
    for section, keys in [('COLS',['value','qty']),
                          ('BOM_COLS',['value','qty','stock']),
                          ('FEAS_COLS',['value','stock']),
                          ('NEED_COLS',['value','need','stock']),
                          ('OPART_COLS',['value','qty'])]:
        block = html.split('const '+section+'=[')[1].split('];',1)[0]
        for key in keys:
            assert re.search(r"\{key:'"+key+r"',[^\n]*\}",block), (section,key)
    assert "case 'value':return esc(r.value||'—');" in html


def test_modal_and_view_both_receive_table_controls():
    html=FRONTEND.read_text(encoding='utf-8')
    assert "prepareGrids(document.getElementById('view'))" in html
    assert 'prepareGrids(root);' in html
    assert 'prepareGrids(body);' in html

