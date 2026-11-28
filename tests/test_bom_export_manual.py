"""Regression: BOM export must keep manual lines and must never crash.

A manual line is a BOM row whose part is not registered in the warehouse:
either it was added with the «دستی» toggle, or its part was deleted from the
warehouse and ``archiveDeletedPartInBom`` turned the row into a manual one.

The export used to reference an undefined ``Z`` inside the name cell, so any
BOM containing such a row aborted with ``ReferenceError`` before the download
started. Manual rows must stay in the BOM (not be dropped), and must be
exported as parts that simply have no stock code.
"""
import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / 'app' / 'frontend' / 'index.html'


def function(name):
    src = PAGE.read_text(encoding='utf-8')
    match = re.search(r'function ' + name + r'\([^)]*\)\{.*?\n\}', src, re.S)
    assert match, name
    return match.group(0)


def test_bom_export_has_no_undefined_separator():
    src = PAGE.read_text(encoding='utf-8')
    assert "'+Z+'" not in src
    assert 'function bomExport()' in src


def test_bom_export_keeps_manual_lines_without_code():
    body = function('bomExport')
    assert "it.manual?'':" in body          # manual row: empty stock code
    assert "it.manual?(it.name||'')" in body


def test_deleted_part_is_archived_as_manual_bom_line():
    body = function('archiveDeletedPartInBom')
    assert 'it.manual=true' in body
    assert "it.code=''" in body
    assert 'delete it.partId' in body
    assert 'state.prjItems.forEach' in body
