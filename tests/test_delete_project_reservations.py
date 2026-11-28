"""Regression: deleting a project must release its reservations.

Reservations are keyed by ``prjId``. The delete handler used to filter on
``projectId`` (a field that is never set), so the reservation rows survived
the delete and kept reducing ``availableOf()`` forever — the project page and
its order page are gone, so nothing in the UI could release them again.
"""
import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / 'app' / 'frontend' / 'index.html'


def delete_project_body():
    src = PAGE.read_text(encoding='utf-8')
    match = re.search(r'function askDeleteProject\(id\)\{(.*?)\n\}', src, re.S)
    assert match, 'askDeleteProject not found'
    return match.group(1)


def test_delete_project_releases_its_reservations():
    body = delete_project_body()
    assert 'state.reservations.filter(r=>r.prjId!==id)' in body
    assert 'projectId!==id' not in body


def test_delete_project_still_drops_its_bom_rows_and_project():
    body = delete_project_body()
    assert 'state.prjItems.filter(it=>it.prjId!==id)' in body
    assert 'state.projects.filter(x=>x.id!==id)' in body
