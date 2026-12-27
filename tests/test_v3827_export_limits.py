"""3.8.27: unified Excel export endpoint input limits.

Proved defects fixed: meta rows escaped the 100k row cap (200k meta
rows built a file) and invalid column widths crashed with a 500
instead of a clean Persian 400. Sibling abuse holes swept too:
total cells, headerIndex type, title/subtitle/name types and
lengths, nested cell values, over-long cell text, NaN/Inf cells.
"""
import io

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _session(client):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == ADMIN[0]).delete(
            synchronize_session=False)
        db.commit()
    r = client.post("/api/login", auth=ADMIN)
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _post(client, h, sheet, **kw):
    body = {"sheets": [sheet]}
    body.update(kw)
    return client.post("/api/export/xlsx", auth=ADMIN, headers=h, json=body)


def test_meta_rows_capped_and_counted(client):
    h = _session(client)
    # 200k meta rows: previously accepted and built
    r = _post(client, h, {"headers": ["الف"], "rows": [[1]],
                          "meta": [["x"]] * 200000})
    assert r.status_code == 400, r.text[:200]
    assert "ردیف‌های توضیحی" in r.json()["detail"]
    # meta counts toward the 100k total: 50 meta + 100k rows is over
    r = _post(client, h, {"headers": ["الف"],
                          "rows": [[1]] * 100000,
                          "meta": [["x"]] * 50})
    assert r.status_code == 400
    # normal meta still works
    r = _post(client, h, {"headers": ["الف"], "rows": [[1]],
                          "meta": [["دامنه", "همه"]]})
    assert r.status_code == 200, r.text[:200]


def test_invalid_widths_clean_persian_400(client):
    h = _session(client)
    for widths in (["wide"], [None], [True], [[10]], [{"w": 1}]):
        r = _post(client, h, {"headers": ["الف"], "rows": [[1]],
                              "widths": widths})
        assert r.status_code == 400, (widths, r.text[:200])
        assert "عرض ستون" in r.json()["detail"]
    # out-of-range numbers are clamped, not crashed
    r = _post(client, h, {"headers": ["الف", "ب"], "rows": [[1, 2]],
                          "widths": [-50, 100000]})
    assert r.status_code == 200, r.text[:200]
    import openpyxl
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
    assert ws.column_dimensions["A"].width == 2.0
    assert ws.column_dimensions["B"].width == 80.0


def test_sibling_input_holes(client):
    h = _session(client)
    bad_sheets = [
        {"headers": ["الف"], "rows": [[1]], "headerIndex": "x"},
        {"headers": ["الف"], "rows": [[1]], "headerIndex": -1},
        {"headers": ["الف"], "rows": [[1]], "title": "x" * 301},
        {"headers": ["الف"], "rows": [[1]], "subtitle": 5},
        {"headers": ["الف"], "rows": [[1]], "name": "x" * 101},
        {"headers": ["الف"], "rows": [[{"a": 1}]]},
        {"headers": ["الف"], "rows": [[["nested"]]]},
        {"headers": ["الف"], "rows": [["x" * 10001]]},
        {"headers": ["الف"], "rows": [[1]], "meta": "x"},
        {"headers": ["الف"], "rows": [[1]], "meta": [["x"] * 65]},
        {"aoa": "x", "rows": [[1]]},
    ]
    for sheet in bad_sheets:
        r = _post(client, h, sheet)
        assert r.status_code == 400, (str(sheet)[:80], r.text[:200])
    r = _post(client, h, {"headers": ["الف"], "rows": [[1]]},
              filename=123)
    assert r.status_code == 400


def test_total_cells_capped(client):
    h = _session(client)
    # 20k rows x 64 cols = 1.28M cells, under the row cap
    r = _post(client, h, {"headers": ["الف"] * 64,
                          "rows": [[1] * 64] * 20000})
    assert r.status_code == 400
    assert "حجم خروجی" in r.json()["detail"]


def test_nan_inf_cells_neutralised(client):
    h = _session(client)
    # JSON cannot carry NaN/Inf through httpx json= portably; send raw
    import json as _json
    body = _json.dumps({"sheets": [{"headers": ["الف", "ب"],
                                    "rows": [[float("nan"),
                                              float("inf")]]}]})
    r = client.post("/api/export/xlsx", auth=ADMIN,
                    headers={**h, "Content-Type": "application/json"},
                    content=body)
    assert r.status_code == 200, r.text[:200]
    import openpyxl
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
    assert ws.cell(row=4, column=1).value in (None, "")
    assert ws.cell(row=4, column=2).value in (None, "")


def test_normal_export_unchanged(client):
    h = _session(client)
    r = _post(client, h, {"name": "لیست", "title": "عنوان",
                          "meta": [["دامنه", "همه"]],
                          "headers": ["ردیف", "نام", "تعداد"],
                          "widths": [8, 30, 12],
                          "rows": [[1, "قطعه", 5], [2, "=1+1", 0]]},
              filename="تست.xlsx")
    assert r.status_code == 200, r.text[:200]
    import openpyxl
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
    assert ws.sheet_view.rightToLeft is True
    assert ws["A1"].value == "عنوان"
    assert ws.cell(row=5, column=3).value == 5
    assert ws.cell(row=6, column=2).value == "'=1+1"
    assert ws.column_dimensions["B"].width == 30.0
