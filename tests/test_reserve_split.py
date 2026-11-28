"""Regression: reserving production must not subtract reserved stock twice.

``rptData`` already stores the *available* quantity (physical − active
reservations) in ``row.stock``. Both reservation paths used to hand that
value back to ``availableOf()``, which subtracts the active reservations
again: a part already reserved elsewhere was under-reserved and the
shortage report was larger than reality.
"""
import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / 'app' / 'frontend' / 'index.html'


def function(name):
    src = PAGE.read_text(encoding='utf-8')
    match = re.search(r'function ' + name + r'\([^)]*\)\{.*?\n\}', src, re.S)
    assert match, name
    return match.group(0)


def test_both_reservation_paths_use_the_shared_split():
    src = PAGE.read_text(encoding='utf-8')
    assert 'availableOf({id:r.partId' not in src
    assert src.count('const {active,pending}=reserveSplit(r);') == 2


def test_reserve_split_reuses_available_stock_without_resubtracting():
    body = function('reserveSplit')
    assert 'row.stock' in body
    assert 'reservedOf' not in body
    assert 'Math.min(need,avail)' in body.replace(' ', '')
