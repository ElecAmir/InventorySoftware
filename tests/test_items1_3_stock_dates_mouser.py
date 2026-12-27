"""Items 1-3 of Amirhosein's 12-item list (no version bump yet).

Item 1: Jalali date selects render day/month/year in RTL visual order
(day right, month middle, year left) and stock-in defaults to today.
"""

from pathlib import Path

INDEX = Path(__file__).resolve().parents[1] / "app" / "frontend" / "index.html"
MAIN = Path(__file__).resolve().parents[1] / "app" / "main.py"


def test_jalali_date_select_order_is_day_month_year():
    src = INDEX.read_text(encoding="utf-8")
    start = src.index("function jalaliDatePickers(key,iso,opts){")
    fn = src[start:src.index("function readJalaliDate(key){", start)]
    # RTL flex: first DOM child is rightmost, so DOM order must be
    # day, month, year for day-right/month-middle/year-left.
    assert fn.index('id="${key}-d"') < fn.index('id="${key}-m"') \
        < fn.index('id="${key}-y"')
    assert 'aria-label="روز"' in fn
    assert 'aria-label="ماه"' in fn
    assert 'aria-label="سال"' in fn


def test_stock_in_defaults_to_today_not_stale_buy_date():
    src = INDEX.read_text(encoding="utf-8")
    start = src.index("function openStockIn(id){")
    form = src[start:src.index("function openStockOut(id){", start)]
    assert "const todayIso=serverTodayIso();" in form
    assert "maxToday:true,value:todayIso" in form
    assert "p.buyDate&&p.buyDate<=todayIso" not in form


def test_today_is_tehran_calendar_date_on_client_and_server():
    src = INDEX.read_text(encoding="utf-8")
    assert "function serverTodayIso(){" in src
    assert "serverNowMs()+210*60000" in src
    main = MAIN.read_text(encoding="utf-8")
    assert "(server_now() + TEHRAN_OFFSET).date().isoformat()" in main


# ---- Item 2: stock-out exit date -------------------------------------

import base64
from datetime import timedelta

from fastapi.testclient import TestClient

import main
from test_v3812_stock_in import clean_state, login, part, put_stock_in  # noqa: F401


def _out_row(pid, exit_date, code="EXIT-ITEM2"):
    return {"id": "log-out-" + pid + "-" + code,
            "ts": "2026-01-02T09:00:00.000Z", "user": "admin",
            "action": "out", "partId": pid, "partName": "قطعه " + pid,
            "qty": 2, "qtyBefore": 10, "qtyAfter": 8, "delta": -2,
            "project": "پروژه تست", "exitDate": exit_date,
            "note": code}


def test_stock_out_past_exit_date_persists_and_is_searchable(clean_state):
    past = (main.server_now() + main.TEHRAN_OFFSET).date() - timedelta(days=3)
    with TestClient(main.app) as client:
        headers = login(client)
        response = put_stock_in(
            client, headers, [part("pitem2a", 8)],
            _out_row("pitem2a", past.isoformat()))
        assert response.status_code == 200, response.text
        found = client.get("/api/logs", params={"q": past.isoformat()},
                           headers=headers).json()
        assert found["total"] == 1
        assert found["rows"][0]["exitDate"] == past.isoformat()
        assert found["rows"][0]["qtyAfter"] == 8
        # Excel/detail text carries the Jalali exit date too.
        assert "تاریخ خروج:" in main._log_detail_text(found["rows"][0])


def test_stock_out_future_exit_date_rejected_by_api(clean_state):
    future = (main.server_now() + main.TEHRAN_OFFSET).date() \
        + timedelta(days=2)
    with TestClient(main.app) as client:
        headers = login(client)
        response = put_stock_in(
            client, headers, [part("pitem2b", 8)],
            _out_row("pitem2b", future.isoformat(), "EXIT-FUTURE"))
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == \
            "تاریخ خروج نمی‌تواند در آینده باشد"
        found = client.get("/api/logs", params={"q": "EXIT-FUTURE"},
                           headers=headers).json()
        assert found["total"] == 0


def test_stock_out_form_source_same_calendar_as_stock_in():
    src = INDEX.read_text(encoding="utf-8")
    start = src.index("function openStockOut(id){")
    form = src[start:src.index("function askDeletePart(id){", start)]
    assert "{key:'exitDate',label:'تاریخ خروج (شمسی)',type:'jalalidate'," \
           "maxToday:true,value:todayIso}" in form
    assert "تاریخ خروج نمی‌تواند در آینده باشد" in form
    assert "exitDate:v.exitDate||''" in form
    assert "exitDate:extra.exitDate||''" in src
    assert "add('تاریخ خروج'" in src


# ---- Item 3: clean Persian Mouser errors, no raw HTML -----------------

import io
import json as _json
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from fastapi import HTTPException


def _fake_urlopen(monkeypatch, behavior):
    monkeypatch.setattr(urllib.request, "urlopen", behavior)


def test_mouser_403_block_page_never_leaks_html(monkeypatch):
    html = b"<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY>no</BODY></HTML>"

    def blocked(req, timeout=30):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {},
                                     io.BytesIO(html))
    _fake_urlopen(monkeypatch, blocked)
    with pytest.raises(HTTPException) as caught:
        main._mouser_search("key", "2N7002")
    detail = caught.value.detail
    assert "<" not in detail and "Access Denied" not in detail
    assert "VPN" in detail and "اینترنت" in detail


def test_mouser_network_failure_guidance(monkeypatch):
    def down(req, timeout=30):
        raise urllib.error.URLError("no route")
    _fake_urlopen(monkeypatch, down)
    with pytest.raises(HTTPException) as caught:
        main._mouser_search("key", "2N7002")
    assert "اینترنت" in caught.value.detail
    assert "VPN" in caught.value.detail


def test_mouser_api_error_text_classified_not_shown(monkeypatch):
    payload = {"Errors": [{"Message": "Invalid API key supplied <b>x</b>"}]}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return _json.dumps(payload).encode()
    _fake_urlopen(monkeypatch, lambda req, timeout=30: Resp())
    with pytest.raises(HTTPException) as caught:
        main._mouser_search("key", "2N7002")
    detail = caught.value.detail
    assert "Invalid" not in detail and "<" not in detail
    assert "کلید API" in detail and "تنظیمات" in detail


def test_mouser_no_key_points_to_settings(monkeypatch):
    monkeypatch.setattr(main, "_get_mouser_config",
                        lambda db: SimpleNamespace(api_key=""))
    for call in (lambda: main.mouser_part({}, db=None, user=None),
                 lambda: main.mouser_batch({}, db=None, user=None),
                 lambda: main.mouser_test({}, db=None, admin=None)):
        with pytest.raises(HTTPException) as caught:
            call()
        assert "تنظیم نشده" in caught.value.detail
        assert "تب تنظیمات" in caught.value.detail
