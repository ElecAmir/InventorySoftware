"""Excel export view mapping (v87 regression): the smoke found that the
main-list export always failed with HTTP 400 «نوع فهرست نامعتبر است».

partsXlsxContext('inv') returned view:'inv', but POST /api/parts/export
only accepts view 'parts'|'low'|'unas'|'idle'|'pallet' -- so the main
Parts list, the most-used export, could never download. The other four
contexts (pallet/unas/idle/low) already returned valid server views.
These assertions pin the client-side mapping so a later edit cannot
reintroduce an invalid view string: every `return {view:...}` inside
partsXlsxContext must be one the server accepts.
"""

import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / "app" / "frontend" / "index.html"
SERVER_VIEWS = {"parts", "low", "unas", "idle", "pallet"}


def source():
    return PAGE.read_text(encoding="utf-8")


def test_export_context_views_are_server_valid():
    fn = re.search(r"function partsXlsxContext\(view\)\{.*?\n\}", source(), re.S)
    assert fn, "partsXlsxContext not found"
    views = re.findall(r"return \{view:'(\w+)'", fn.group(0))
    assert len(views) == 5, f"expected 5 export contexts, got {views}"
    assert set(views) == SERVER_VIEWS, views


def test_export_context_inv_maps_to_parts():
    # The regression: 'inv' is the UI tab key, 'parts' is the server view.
    fn = re.search(r"function partsXlsxContext\(view\)\{.*?\n\}", source(), re.S)
    assert fn
    assert "return {view:'parts',listName:'قطعات'" in fn.group(0)
    assert "return {view:'inv'" not in fn.group(0)
