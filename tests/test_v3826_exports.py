"""3.8.26: visible admin-float close button + unified Excel exports."""
import io
import pathlib

import pytest
from fastapi.testclient import TestClient

import main

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "app/frontend/index.html").read_text(encoding="utf-8")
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


def _wb(resp):
    import openpyxl
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return openpyxl.load_workbook(io.BytesIO(resp.content))


# ---- close button: hover-only (v3.8.28, owner request), never clipped ----
def test_close_button_hover_only_not_clipped():
    assert "contain:layout paint" not in HTML.split(".req-float{")[1][:400]
    rf_x = HTML.split(".req-float .rf-x{")[1].split("}")[0]
    assert "opacity:0" in rf_x and "pointer-events:none" in rf_x
    assert "top:-11px;right:-11px" in rf_x
    assert "width:27px;height:27px" in rf_x
    assert ".req-float:hover .rf-x,.req-float:focus-within .rf-x{opacity:1;pointer-events:auto}" in HTML


# ---- unified export endpoint ----
def test_unified_export_requires_auth(client):
    r = client.post("/api/export/xlsx", json={"sheets": [
        {"headers": ["الف"], "rows": [[1]]}]})
    assert r.status_code == 401


def test_unified_export_structure_numbers_and_formula_safety(client):
    h = _session(client)
    r = client.post("/api/export/xlsx", auth=ADMIN, headers=h, json={
        "filename": "تست.xlsx",
        "sheets": [{"name": "لیست", "title": "عنوان تست",
                    "meta": [["دامنه", "همه"]],
                    "headers": ["ردیف", "نام", "تعداد", "قیمت"],
                    "rows": [[1, "قطعه الف", 12, 1.5],
                             [2, "=SUM(A1:A9)", 0, 2000]]}]})
    wb = _wb(r)
    ws = wb.active
    assert ws.sheet_view.rightToLeft is True
    assert ws["A1"].value == "عنوان تست"
    assert "تاریخ خروجی" in str(ws["A2"].value)
    assert ws["C2"].value == "تعداد رکورد: 2"
    assert [c.value for c in ws[4]] == ["ردیف", "نام", "تعداد", "قیمت"]
    assert ws.freeze_panes == "A5"
    assert ws.auto_filter.ref == "A4:D4"
    assert ws.cell(row=5, column=3).value == 12
    assert isinstance(ws.cell(row=5, column=3).value, int)
    assert ws.cell(row=5, column=4).value == 1.5
    # formula-looking text stays text
    assert ws.cell(row=6, column=2).value == "'=SUM(A1:A9)"
    assert "filename*=UTF-8''" in r.headers["content-disposition"]


def test_unified_export_aoa_and_multi_sheet(client):
    h = _session(client)
    r = client.post("/api/export/xlsx", auth=ADMIN, headers=h, json={
        "filename": "multi.xlsx",
        "sheets": [
            {"name": "BOM", "headerIndex": 2, "aoa": [
                ["BOM", "پروژه تست", ""], ["تاریخ", "1405/01/01", ""],
                ["کد", "نام", "تعداد"], ["PX-001", "قطعه", 3]]},
            {"name": "کسری", "title": "کسری", "headers": ["نام"],
             "rows": [["قطعه ب"]]}]})
    wb = _wb(r)
    assert wb.sheetnames == ["BOM", "کسری"]
    ws = wb["BOM"]
    assert [c.value for c in ws[5]] == ["کد", "نام", "تعداد"]
    assert ws.cell(row=6, column=3).value == 3


def test_unified_export_rejects_bad_payload(client):
    h = _session(client)
    for body in ({"sheets": []}, {"sheets": [{"rows": "x"}]},
                 {"sheets": [{"headers": ["الف"] * 65, "rows": []}]}):
        r = client.post("/api/export/xlsx", auth=ADMIN, headers=h, json=body)
        assert r.status_code == 400, r.text


# ---- frontend: no CSV labelled Excel, one export path ----
def test_no_csv_exports_left():
    assert "text/csv" not in HTML
    # no .csv DOWNLOAD names (import accept=".csv" stays legitimate)
    assert ".csv';a.click" not in HTML and "download=" not in HTML.split(".csv")[0][-40:]
    assert "خروجی CSV" not in HTML
    # only the two import-template downloads still use SheetJS
    assert HTML.count("XLSX.writeFile") == 2
    assert "قالب-افزودن-گروهی.xlsx" in HTML
    assert "قالب-BOM-پروژه.xlsx" in HTML
    # every former CSV/SheetJS exporter routes through the unified path
    for fn in ("exportCsvAsXlsx(out,'reserved-parts.xlsx'",
               "exportCsvAsXlsx(out,'empty-pallets.xlsx'",
               "exportCsvAsXlsx(out,'pallets-by-types.xlsx'",
               "exportSheetsXlsx([", "function lmXlsx(title,head,rows,file){"):
        assert fn in HTML, fn
    assert "fetch('/api/export/xlsx'" in HTML
