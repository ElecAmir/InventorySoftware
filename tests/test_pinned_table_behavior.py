"""Regression for the table chrome shared by parts, BOM and feasibility."""
import re
from pathlib import Path

FRONTEND=Path(__file__).parents[1]/'app'/'frontend'/'index.html'


def test_grid_preparation_numbers_rows_idempotently():
    html=FRONTEND.read_text(encoding='utf-8')
    match=re.search(r'function prepareGrids\(root\)\{.*?\n\}',html,re.S)
    assert match
    assert "head.firstElementChild?.textContent.trim()!=='ردیف'" in match.group()
    assert 'row.prepend(td)' in match.group()
    assert 'head.prepend(th)' in match.group()
    assert 'syncGridControls(wrapper)' in match.group()


def test_pins_removed_from_all_tables():
    assert 'grid-pin' not in FRONTEND.read_text(encoding='utf-8')
