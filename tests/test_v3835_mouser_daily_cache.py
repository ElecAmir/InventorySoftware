# -*- coding: utf-8 -*-
"""v3.8.35 -- Mouser daily cache (Tehran day) + preview access.

Whoever fetches first stores the confirmed exact-match result in
mouser_daily_cache; every other user that Tehran day reads it with
zero API calls. Previous-day rows are deleted lazily and on startup.
"""
import base64
import json
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
ADMIN = ("admin", "admin123")


def _basic(creds):
    return {"Authorization": "Basic " + base64.b64encode(
        ("%s:%s" % creds).encode()).decode()}


def _login(c, creds):
    device = "dev-" + uuid.uuid4().hex[:8]
    tab = "tab-" + uuid.uuid4().hex[:8]
    r = c.post("/api/login", headers={**_basic(creds),
                                      "X-Device-Id": device,
                                      "X-Tab-Id": tab, "X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"],
            "X-Device-Id": device, "X-Tab-Id": tab}


def _part(mpn, mfr="onsemi", price=0.91, stock=100):
    return {"MouserPartNumber": "512-" + mpn,
            "ManufacturerPartNumber": mpn, "Manufacturer": mfr,
            "Description": "x", "Category": "MOSFETs",
            "AvailabilityInStock": str(stock),
            "PriceBreaks": [{"Quantity": 1, "Price": "$%s" % price,
                             "RawPrice": price, "Currency": "USD"}],
            "ImagePath": "", "DataSheetUrl": "",
            "ProductDetailUrl": ("https://www.mouser.com/en/"
                                 "ProductDetail/%s/%s" % (mfr, mpn)),
            "ProductAttributes": []}


@pytest.fixture()
def env(monkeypatch):
    calls = []

    def fake_search(key, pn):
        calls.append(pn)
        return [_part(x) for x in pn.split("|")]

    monkeypatch.setattr(main, "_mouser_search", fake_search)
    main.migrate_database()
    main._MOUSER_RATE.clear()
    main._MOUSER_CALL_TIMES.clear()
    main._MOUSER_CLEANUP_DATE[0] = ""
    with main.SessionLocal() as db:
        db.query(main.MouserDailyCache).delete(
            synchronize_session=False)
        cfg = main._get_mouser_config(db)
        cfg.api_key = "test-key"
        db.commit()
    with TestClient(main.app) as c:
        admin_h = _login(c, ADMIN)
        creds = ("pv" + uuid.uuid4().hex[:8], "pw123456")
        r = c.post("/api/users", headers=admin_h, json={
            "username": creds[0], "password": creds[1],
            "can_edit": False})
        assert r.status_code == 200, r.text
        yield c, admin_h, _login(c, creds), calls


def test_preview_user_popup_and_columns_and_shared_cache(env):
    c, admin_h, pv_h, calls = env
    # Preview user fetches first: popup works, one API call, stored.
    r = c.post("/api/mouser/part", headers=pv_h,
               json={"mpn": "2N7002", "manufacturer": "onsemi"})
    assert r.status_code == 200, r.text
    assert r.json()["price"] == 0.91 and r.json()["fromCache"] is False
    assert len(calls) == 1
    # Admin second: zero new calls, served from today's cache.
    r = c.post("/api/mouser/part", headers=admin_h,
               json={"mpn": "2N7002", "manufacturer": "onsemi"})
    assert r.status_code == 200 and r.json()["fromCache"] is True
    assert len(calls) == 1
    # Preview columns: cached part free, missing part fetched+stored.
    r = c.post("/api/mouser/batch", headers=pv_h, json={"items": [
        {"id": "a", "mpn": "2N7002", "manufacturer": "onsemi"},
        {"id": "b", "mpn": "BC547", "manufacturer": "onsemi"}]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d["results"]) == {"a", "b"}
    assert d["cached"] == 1 and d["fetched"] == 1 and d["calls"] == 1
    assert len(calls) == 2
    # Whole page warm now: zero calls for anyone.
    r = c.post("/api/mouser/batch", headers=admin_h, json={"items": [
        {"id": "a", "mpn": "2N7002", "manufacturer": "onsemi"},
        {"id": "b", "mpn": "BC547", "manufacturer": "onsemi"}]})
    assert r.json()["calls"] == 0 and r.json()["cached"] == 2
    assert len(calls) == 2


def test_page_change_fetches_only_missing(env):
    c, admin_h, pv_h, calls = env
    page1 = [{"id": "p%d" % i, "mpn": "MPN%d" % i,
              "manufacturer": "onsemi"} for i in range(50)]
    r = c.post("/api/mouser/batch", headers=pv_h, json={"items": page1})
    assert r.json()["calls"] == 5  # 50 parts, 10 per call
    # Page 2 (next 50): only those are fetched, page 1 untouched.
    page2 = [{"id": "p%d" % i, "mpn": "MPN%d" % i,
              "manufacturer": "onsemi"} for i in range(50, 100)]
    r = c.post("/api/mouser/batch", headers=pv_h, json={"items": page2})
    assert r.json()["calls"] == 5 and len(r.json()["results"]) == 50
    # Back to page 1: zero calls.
    r = c.post("/api/mouser/batch", headers=pv_h, json={"items": page1})
    assert r.json()["calls"] == 0
    assert len(calls) == 10


def test_yesterday_rows_deleted_lazily_and_on_startup(env):
    c, admin_h, pv_h, calls = env
    with main.SessionLocal() as db:
        db.add(main.MouserDailyCache(
            cache_key="old|onsemi", tehran_date="2000-01-01",
            payload_json=json.dumps({"price": 1}), fetched_at="",
            fetched_by="x"))
        db.commit()
    # First Mouser request of the day cleans yesterday's rows.
    r = c.post("/api/mouser/batch", headers=pv_h, json={"items": [
        {"id": "a", "mpn": "2N7002", "manufacturer": "onsemi"}]})
    assert r.status_code == 200
    with main.SessionLocal() as db:
        dates = {row.tehran_date for row in
                 db.query(main.MouserDailyCache).all()}
    assert dates == {main._mouser_tehran_date()}
    # Startup migration (restart) also deletes previous-day rows.
    with main.SessionLocal() as db:
        db.add(main.MouserDailyCache(
            cache_key="old2|onsemi", tehran_date="2000-01-01",
            payload_json="{}", fetched_at="", fetched_by="x"))
        db.commit()
    main.migrate_database()
    with main.SessionLocal() as db:
        keys = {row.cache_key for row in
                db.query(main.MouserDailyCache).all()}
    assert "old2|onsemi" not in keys


def test_cache_read_performance_500(env):
    c, admin_h, pv_h, calls = env
    items = [{"id": "p%d" % i, "mpn": "PERF%d" % i,
              "manufacturer": "onsemi"} for i in range(500)]
    with main.SessionLocal() as db:
        for it in items:
            main._mouser_cache_put(
                db, main._mouser_cache_key("", it["mpn"], "onsemi"),
                {"price": 1.0, "stock": 5, "fetchedAt": "x"}, "seed")
    t0 = time.perf_counter()
    r = c.post("/api/mouser/batch", headers=pv_h, json={"items": items})
    ms = (time.perf_counter() - t0) * 1000
    assert r.json()["calls"] == 0 and r.json()["cached"] == 500
    assert ms < 1000, ms  # one indexed query, no N+1


def test_config_still_admin_only_and_frontend_contract(env):
    c, admin_h, pv_h, calls = env
    assert c.get("/api/mouser/config", headers=pv_h).status_code in (
        401, 403)
    # Paging auto-fetch + save-image hidden for non-warehouse_full.
    assert "function mouserAutoPage" in INDEX
    assert "mouserAutoPage(_mpage" in INDEX
    assert "mouserAutoPage(pageRows" in INDEX
    assert "permWarehouseFull()&&ui.editMode)h+='<button onclick=\"mouserSaveImage" \
        in INDEX
    assert "function mouserFresh" in INDEX
