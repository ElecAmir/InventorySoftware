"""Excel export of parts lists (v87, item 5): POST /api/parts/export.

Covers: auth required, any logged-in user (no admin gate — the non-admin
Amir can export), all filtered rows (never just the visible page),
display order, visible vs all-attributes columns, real embedded images,
invalid ids rejected, the graceful missing-dependency path (503 telling
the user to run server.bat setup [6] once), the Persian filename with the
Jalali date, and the Jalali conversion itself (checked against the
frontend's own toJalaali anchors).

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened.
"""
import base64
import io
import json
import zipfile
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
AMIR = ("amir", "am1r-pass")  # non-admin editor, like test_license_revoke.py

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")


def _jpeg_bytes(width=400, height=300, color=(200, 30, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _part(i):
    return {
        "id": f"px-{i:03d}",
        "name": f"قطعه {i}",
        "stockCode": f"PX-{i:03d}",
        "value": "10k",
        "qty": 10,
        "unit": "عدد",
        "locationId": "g1",
        "palletId": "pal1",
        "projectRef": "prj:prj1",
        "source": "LCSC",
        "buyDate": "2026-01-15",
        "price": 1.5,
        "lowMin": 2,
        "note": "یادداشت",
        "imgLink": "https://www.lcsc.com/product-detail/C145305.html",
        "attrs": {"ولتاژ": "50V", "توان": "1W"} if i % 2 == 0 else {},
    }


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None

    def clean():
        with main.SessionLocal() as db:
            db.query(main.PartImage).delete(synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username == AMIR[0]).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username == AMIR[0]).delete(
                synchronize_session=False)
            if snap is not None:
                row = db.query(main.AppState).filter(main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()

    clean()
    yield
    clean()


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _seed(client, admin_h, n=65):
    """65 parts (px-000..px-064), a group/pallet/project, one reservation
    (px-000: 3 reserved of 10 on hand -> available 7), and one warehouse
    log row for px-001 (2025-06-15, newer than its 2020 buyDate)."""
    parts = [_part(i) for i in range(n)]
    parts[0]["attrs"] = {"ولتاژ": "50V", "توان": "1W", "جریان": "2A"}
    parts[1]["buyDate"] = "2020-01-01"
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = parts
        data["tree"] = [{"id": "g1", "name": "الکترونیک", "parentId": None}]
        data["pallets"] = [{"id": "pal1", "name": "پالت A"}]
        data["projects"] = [{"id": "prj1", "name": "پروژه یک"}]
        data["prjGroups"] = []
        data["reservations"] = [{"partId": "px-000", "qty": 3,
                                 "status": "done"}]
        data["logs"] = []
        db.query(main.WarehouseLog).filter(
            main.WarehouseLog.part_id == "px-001").delete(
            synchronize_session=False)
        main._insert_warehouse_logs(db, [
            {"id": "log1", "ts": "2025-06-15T10:30:00Z", "user": "admin",
             "action": "in", "partId": "px-001", "partName": "قطعه 1",
             "details": ""}])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                    json={"username": AMIR[0], "password": AMIR[1],
                          "can_edit": True})
    assert r.status_code in (200, 409), r.text
    with main.SessionLocal() as db:
        for pid in ("px-000", "px-001"):
            db.add(main.PartImage(part_id=pid, image=_jpeg_bytes(),
                                  mime="image/jpeg", source_url="",
                                  thumb=_jpeg_bytes(120, 80)))
        db.commit()
    return [p["id"] for p in parts]


def _export(client, creds, headers, body):
    return client.post("/api/parts/export", auth=creds, headers=headers,
                       json=body)


def _workbook(resp):
    import openpyxl
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    wb = openpyxl.load_workbook(io.BytesIO(resp.content))
    return wb, wb.active


def _headers_of(ws):
    return [c.value for c in ws[3]]  # v3.8.26 unified: title/date rows above header


# ==== auth ====

def test_export_requires_auth(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    r = client.post("/api/parts/export", json={"partIds": ids[:3]})
    assert r.status_code == 401, r.text


def test_export_non_admin_can_export(client):
    """No admin gate: any logged-in user who can see the list can export."""
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    amir_h = _session(client, AMIR)
    r = _export(client, AMIR, amir_h,
                {"partIds": ids[:3], "listName": "قطعات", "view": "parts",
                 "columns": "all", "includeImages": False})
    wb, ws = _workbook(r)
    assert ws.max_row == 6  # title + date/count + header + 3 parts
    assert r.headers["X-Parts-Exported"] == "3"


# ==== all rows, display order, filename ====

def test_export_all_rows_not_just_the_page(client):
    """65 ids in (page size 50 in the UI would show only 50) -> all 65."""
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids, "listName": "قطعات", "view": "parts",
                 "columns": "all", "includeImages": False})
    wb, ws = _workbook(r)
    assert ws.max_row == 68  # title + date/count + header + 65 parts
    assert r.headers["X-Parts-Exported"] == "65"
    assert ws.sheet_view.rightToLeft is True
    assert ws.freeze_panes == "A4"


def test_export_keeps_display_order(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    order = [ids[5], ids[2], ids[60], ids[0]]
    r = _export(client, ADMIN, admin_h,
                {"partIds": order, "listName": "قطعات", "view": "parts",
                 "columns": "visible",
                 "visibleColumns": [{"key": "name", "label": "نام"}],
                 "includeImages": False})
    wb, ws = _workbook(r)
    names = [ws.cell(row=i, column=2).value for i in range(4, 8)]
    assert names == ["قطعه 5", "قطعه 2", "قطعه 60", "قطعه 0"]
    numbers = [ws.cell(row=i, column=1).value for i in range(4, 8)]
    assert numbers == [1, 2, 3, 4]


def test_export_filename_is_persian_with_jalali_date(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:2], "listName": "قطعات", "view": "parts",
                 "columns": "all", "includeImages": False})
    assert r.status_code == 200, r.text
    cd = r.headers["content-disposition"]
    assert "attachment" in cd
    assert "filename*=UTF-8''" in cd
    import urllib.parse
    name = urllib.parse.unquote(cd.split("filename*=UTF-8''", 1)[1])
    jalali = main._parts_export_jalali_dash(main.server_now())
    assert name == f"قطعات-{jalali}.xlsx", name


# ==== columns ====

def test_export_visible_columns_match_the_list(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    cols = [{"key": "name", "label": "نام"},
            {"key": "stockCode", "label": "کد انبار"},
            {"key": "qty", "label": "تعداد"}]
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:2], "listName": "قطعات", "view": "parts",
                 "columns": "visible", "visibleColumns": cols,
                 "includeImages": False})
    wb, ws = _workbook(r)
    assert _headers_of(ws) == ["ردیف", "نام", "کد انبار", "تعداد"]
    # visible «تعداد» in the main list shows the AVAILABLE quantity:
    # px-000 has 10 on hand, 3 reserved -> 7.
    assert ws.cell(row=4, column=4).value == 7
    assert ws.cell(row=5, column=4).value == 10  # px-001: nothing reserved


def test_export_visible_image_column_dropped_without_images(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    cols = [{"key": "name", "label": "نام"},
            {"key": "image", "label": "تصویر"}]
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:2], "listName": "قطعات", "view": "parts",
                 "columns": "visible", "visibleColumns": cols,
                 "includeImages": False})
    wb, ws = _workbook(r)
    assert _headers_of(ws) == ["ردیف", "نام"]


def test_export_all_columns_include_everything(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:3], "listName": "قطعات", "view": "parts",
                 "columns": "all", "includeImages": False})
    wb, ws = _workbook(r)
    headers = _headers_of(ws)
    for label in ("نام", "کد انبار", "مقدار", "تعداد", "موجودی قابل دسترس",
                  "رزرو شده", "واحد", "گروه", "پالت", "پروژه مرتبط",
                  "فروشگاه", "تاریخ خرید", "قیمت", "حد هشدار", "یادداشت",
                  "لینک LCSC"):
        assert label in headers, headers
    assert "تصویر" not in headers  # images off -> no image column
    # attr union: ولتاژ/توان on every even part, جریان only on px-000.
    for label in ("ولتاژ", "توان", "جریان"):
        assert label in headers, headers
    # all-mode «تعداد» is the on-hand quantity; available is its own column.
    row2 = {h: ws.cell(row=4, column=i + 1).value
            for i, h in enumerate(headers)}
    assert row2["تعداد"] == 10
    assert row2["موجودی قابل دسترس"] == 7
    assert row2["رزرو شده"] == 3
    assert row2["گروه"] == "الکترونیک"
    assert row2["پالت"] == "پالت A"
    assert "پروژه یک" in str(row2["پروژه مرتبط"])
    assert row2["تاریخ خرید"] == "1404/10/25"  # 2026-01-15
    assert row2["قیمت"] == 1.5
    assert row2["جریان"] == "2A"
    assert row2["ولتاژ"] == "50V"


def test_export_low_view_qty_is_on_hand(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    cols = [{"key": "name", "label": "نام"},
            {"key": "qty", "label": "تعداد"},
            {"key": "avail", "label": "موجودی قابل دسترس"}]
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:1], "listName": "هشدار حداقل موجودی",
                 "view": "low", "columns": "visible",
                 "visibleColumns": cols, "includeImages": False})
    wb, ws = _workbook(r)
    assert _headers_of(ws) == ["ردیف", "نام", "تعداد", "موجودی قابل دسترس"]
    assert ws.cell(row=4, column=3).value == 10  # on-hand in the low list
    assert ws.cell(row=4, column=4).value == 7   # available


def test_export_idle_view_lastuse_and_age(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:2], "listName": "قطعات راکد",
                 "view": "idle", "columns": "all", "includeImages": False})
    wb, ws = _workbook(r)
    headers = _headers_of(ws)
    assert "آخرین فعالیت" in headers and "مدت رکود" in headers
    row3 = {h: ws.cell(row=5, column=i + 1).value
            for i, h in enumerate(headers)}
    # px-001: buyDate 2020-01-01, last log 2025-06-15 10:30 UTC -> the log wins.
    assert row3["آخرین فعالیت"] == "1404/03/25 - 10:30", row3
    assert isinstance(row3["مدت رکود"], str) and row3["مدت رکود"]
    assert "سال" in row3["مدت رکود"] or "ماه" in row3["مدت رکود"]


# ==== images ====

def test_export_images_embedded(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:3], "listName": "قطعات", "view": "parts",
                 "columns": "all", "includeImages": True})
    wb, ws = _workbook(r)
    assert "تصویر" in _headers_of(ws)
    assert r.headers["X-Images-Embedded"] == "2"  # px-000, px-001 only
    assert len(ws._images) == 2
    assert ws.row_dimensions[4].height == 45  # image row sized to fit
    assert ws.row_dimensions[5].height == 45
    assert ws.row_dimensions[6].height is None  # px-002 has no image
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    media = [n for n in names if n.startswith("xl/media/")]
    assert len(media) == 2, names


def test_export_without_images_has_no_media(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:3], "listName": "قطعات", "view": "parts",
                 "columns": "all", "includeImages": False})
    wb, ws = _workbook(r)
    assert len(ws._images) == 0
    assert r.headers["X-Images-Embedded"] == "0"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert not [n for n in names if n.startswith("xl/media/")]


# ==== validation ====

def test_export_rejects_invalid_ids(client):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    for body in (
            {"partIds": [], "columns": "all"},
            {"partIds": ["no-such-part"], "columns": "all"},
            {"partIds": ids[:1] + ["no-such-part"], "columns": "all"},
            {"partIds": [123], "columns": "all"},
            {"partIds": ids[:1], "columns": "bogus"},
            {"partIds": ids[:1], "columns": "visible",
             "visibleColumns": []},
            {"partIds": ids[:1], "columns": "visible",
             "visibleColumns": [{"key": "nope", "label": "؟"}]},
            {"partIds": ids[:1], "view": "bogus", "columns": "all"},
    ):
        r = _export(client, ADMIN, admin_h, body)
        assert r.status_code == 400, (body, r.status_code, r.text)


# ==== missing dependencies ====

def test_export_missing_openpyxl_is_503_with_setup_hint(client, monkeypatch):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    monkeypatch.setattr(main, "_openpyxl", None)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:1], "columns": "all"})
    assert r.status_code == 503, r.text
    assert "openpyxl" in r.json()["detail"]
    assert "server.bat" in r.json()["detail"]
    assert "[6]" in r.json()["detail"]


def test_export_images_without_pillow_is_503(client, monkeypatch):
    admin_h = _session(client, ADMIN)
    ids = _seed(client, admin_h)
    monkeypatch.setattr(main, "_XLImage", None)
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:1], "columns": "all", "includeImages": True})
    assert r.status_code == 503, r.text
    assert "Pillow" in r.json()["detail"]
    assert "server.bat" in r.json()["detail"]
    # ...but the same export without images still works.
    r = _export(client, ADMIN, admin_h,
                {"partIds": ids[:1], "columns": "all", "includeImages": False})
    assert r.status_code == 200, r.text


# ==== Jalali conversion (anchors from the frontend's own toJalaali) ====

@pytest.mark.parametrize("gregorian,jalali", [
    ((2026, 3, 21), (1405, 1, 1)),
    ((2026, 12, 4), (1405, 9, 13)),
    ((2026, 12, 6), (1405, 9, 15)),
    ((2025, 3, 21), (1404, 1, 1)),
    ((2024, 3, 20), (1403, 1, 1)),
    ((2023, 3, 21), (1402, 1, 1)),
])
def test_jalali_conversion_matches_frontend(gregorian, jalali):
    assert main._to_jalali(*gregorian) == {"jy": jalali[0], "jm": jalali[1],
                                           "jd": jalali[2]}


def test_normalize_jalali_slash_buy_date():
    assert main._parts_export_normalize_date("۱۴۰۵/۰۹/۱۳") == "2026-12-04"
    assert main._parts_export_normalize_date("2026-01-15") == "2026-01-15"
    assert main._parts_export_normalize_date("") == ""
    assert main._parts_export_normalize_date("not a date") == ""
