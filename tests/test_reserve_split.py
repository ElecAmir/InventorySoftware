"""Regression: reserving production must not subtract reserved stock twice.

``rptData`` already stores the *available* quantity (physical − active
reservations) in ``row.stock``. Both reservation paths used to hand that
value back to ``availableOf()``, which subtracts the active reservations
again: a part already reserved elsewhere was under-reserved and the
shortage report was larger than reality.

v90 Q9 (DECIDED): the second reservation path — askReserveProduction,
the dead «رزرو برای تولید» flow — was deleted, so exactly one call site
remains: reserveOrderDo, the order page's «رزرو قطعات» action.
"""
import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / 'app' / 'frontend' / 'index.html'


def function(name):
    src = PAGE.read_text(encoding='utf-8')
    match = re.search(r'function ' + name + r'\([^)]*\)\{.*?\n\}', src, re.S)
    assert match, name
    return match.group(0)


def test_reservation_path_uses_the_shared_split():
    """v90 Q9: only one reservation path remains (reserveOrderDo); the
    dead askReserveProduction path was deleted with the dropped
    «رزرو برای تولید» button idea."""
    src = PAGE.read_text(encoding='utf-8')
    assert 'availableOf({id:r.partId' not in src
    assert src.count('const {active,pending}=reserveSplit(r);') == 1
    assert 'const {active,pending}=reserveSplit(r);' in function('reserveOrderDo')


def test_reserve_split_reuses_available_stock_without_resubtracting():
    body = function('reserveSplit')
    assert 'row.stock' in body
    assert 'reservedOf' not in body
    assert 'Math.min(need,avail)' in body.replace(' ', '')
