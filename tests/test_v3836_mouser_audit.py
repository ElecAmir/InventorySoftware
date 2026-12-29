# -*- coding: utf-8 -*-
"""v3.8.36 -- Mouser audit fixes (mocked; no real key/quota).

Proven bugs fixed: cache-key skeleton collisions, lookalike-host
SSRF (mouser.evil.com), ambiguous exact-MPN picking, NaN/negative
normalize + malformed payload crashes, rate gate charging cache
reads, batch partial-failure discarding results, export rejecting
Mouser columns, key clear/change keeping stale cache, datasheet
truncation, stale frontend identity, show-all quota chain, error
toast loop, javascript: href XSS.
"""
import base64
import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(
    encoding="utf-8")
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


def _part(mpn, mfr="onsemi", price=0.91, stock=100, mouser_pn=None):
    return {"MouserPartNumber": mouser_pn or ("512-" + mpn),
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
        return [_part(x, "Texas Instruments" if x == "LM358" else "onsemi")
                for x in pn.split("|")]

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
        yield c, _login(c, ADMIN), calls


# ---- identity / cache key ----

def test_cache_key_punctuation_is_identity():
    a = main._mouser_cache_key("", "ABC-123", "onsemi")
    b = main._mouser_cache_key("", "ABC123", "onsemi")
    assert a != b
    assert a == main._mouser_cache_key("", " abc-123 ", "ON Semiconductor") \
        or a.split("|")[0] == "abc-123"


def test_cache_key_manufacturer_aliases_unify():
    assert main._mouser_cache_key("", "LM358", "TI") == \
        main._mouser_cache_key("", "LM358", "Texas Instruments")
    assert main._mouser_cache_key(
        "https://www.mouser.com/en/ProductDetail/"
        "Microchip-Technology/PIC16F877A", "", "") == \
        main._mouser_cache_key("", "PIC16F877A", "Microchip")


def test_lookalike_hosts_rejected():
    assert main._mouser_parse_link(
        "https://mouser.evil.com/en/ProductDetail/onsemi/2N7002") == ("", "")
    assert main._mouser_parse_link(
        "https://www.mouser.com/en/ProductDetail/onsemi/2N7002") == \
        ("onsemi", "2N7002")
    assert main._mouser_url_ok("https://www.mouser.co.uk/datasheet/x.pdf",
                               "/datasheet/")
    assert not main._mouser_url_ok("http://www.mouser.com/datasheet/x.pdf",
                                   "/datasheet/")
    assert not main._mouser_url_ok(
        "https://mouser.evil.com/datasheet/x.pdf", "/datasheet/")
    assert not main._mouser_url_ok(
        "https://www.mouser.com:8443/datasheet/x.pdf", "/datasheet/")


def test_pick_refuses_ambiguous():
    two_mfr = [_part("2N7002", "onsemi"), _part("2N7002", "Nexperia",
                                                mouser_pn="771-2N7002")]
    assert main._mouser_pick(two_mfr, "", "2N7002", "") is None
    assert main._mouser_pick(two_mfr, "", "2N7002", "Nexperia")[
        "Manufacturer"] == "Nexperia"
    variants = [_part("RC1", "Yageo", mouser_pn="603-RC1"),
                _part("RC1", "Yageo", mouser_pn="603-RC1T")]
    assert main._mouser_pick(variants, "", "RC1", "Yageo") is None
    link = "https://www.mouser.com/en/ProductDetail/Yageo/RC1"
    variants[0]["ProductDetailUrl"] = link
    assert main._mouser_pick(variants, link, "RC1", "Yageo") is variants[0]


def test_normalize_sanitizes():
    out = main._mouser_normalize({
        "AvailabilityInStock": "-5",
        "PriceBreaks": [{"Quantity": "x", "RawPrice": float("nan"),
                         "Currency": "USD"}, "junk", None],
        "ImagePath": "javascript:alert(1)",
        "DataSheetUrl": "https://mouser.evil.com/datasheet/x.pdf",
        "ProductDetailUrl": "https://www.mouser.com/en/ProductDetail/a/b",
        "ProductAttributes": [{"AttributeName": "V", "AttributeValue": 5},
                              "junk"]})
    assert out["stock"] == 0
    assert out["price"] is None
    assert out["imagePath"] == "" and out["dataSheetUrl"] == ""
    assert out["productDetailUrl"].startswith("https://www.mouser.com/")
    json.dumps(out)  # must be strict-JSON safe (no NaN)
    assert main._mouser_normalize("junk")["stock"] == 0
    assert main._mouser_normalize(None)["price"] is None


# ---- endpoints ----

def test_cache_reads_are_not_rate_gated(env):
    c, h, calls = env
    body = {"mpn": "2N7002", "manufacturer": "onsemi"}
    assert c.post("/api/mouser/part", headers=h, json=body).status_code == 200
    assert len(calls) == 1
    for _ in range(70):  # beyond the 60/min fetch gate: all cache hits
        r = c.post("/api/mouser/part", headers=h, json=body)
        assert r.status_code == 200 and r.json()["fromCache"] is True
    assert len(calls) == 1


def test_force_refresh_bypasses_cache(env):
    c, h, calls = env
    body = {"mpn": "2N7002", "manufacturer": "onsemi"}
    c.post("/api/mouser/part", headers=h, json=body)
    r = c.post("/api/mouser/part", headers=h, json={**body, "force": True})
    assert r.status_code == 200 and r.json()["fromCache"] is False
    assert len(calls) == 2


def test_alias_cache_hit_across_identity_forms(env):
    c, h, calls = env
    c.post("/api/mouser/part", headers=h,
           json={"mpn": "LM358", "manufacturer": "TI"})
    # fake returns onsemi part; alias stored under resolved identity
    r = c.post("/api/mouser/part", headers=h,
               json={"mpn": "LM358", "manufacturer": "Texas Instruments"})
    assert r.json()["fromCache"] is True
    assert len(calls) == 1


def test_batch_partial_failure_returns_progress(env, monkeypatch):
    c, h, calls = env
    real = main._mouser_search
    state = {"n": 0}

    def flaky(key, pn):
        state["n"] += 1
        if state["n"] == 2:
            raise main.HTTPException(status_code=502,
                                     detail="blocked-for-test")
        return real(key, pn)
    monkeypatch.setattr(main, "_mouser_search", flaky)
    items = [{"id": str(i), "mpn": "P%d" % i, "manufacturer": "onsemi"}
             for i in range(15)]  # two chunks of 10 + 5
    r = c.post("/api/mouser/batch", headers=h, json={"items": items})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["partial"] is True and d["error"] == "blocked-for-test"
    assert len(d["results"]) == 10


def test_clear_key_clears_cache(env):
    c, h, calls = env
    c.post("/api/mouser/part", headers=h,
           json={"mpn": "2N7002", "manufacturer": "onsemi"})
    r = c.post("/api/mouser/config", headers=h, json={"clearKey": True})
    assert r.status_code == 200 and r.json()["hasKey"] is False
    with main.SessionLocal() as db:
        assert db.query(main.MouserDailyCache).count() == 0
    r = c.post("/api/mouser/part", headers=h,
               json={"mpn": "2N7002", "manufacturer": "onsemi"})
    assert r.status_code == 400  # no key now


def test_datasheet_lookalike_host_rejected(env):
    c, h, _ = env
    r = c.get("/api/mouser/datasheet", headers=h,
              params={"url": "https://mouser.evil.com/datasheet/x.pdf"})
    assert r.status_code == 400
    r = c.get("/api/mouser/datasheet", headers=h,
              params={"url": "http://www.mouser.com/datasheet/x.pdf"})
    assert r.status_code == 400


def test_export_mouser_columns(env):
    c, h, _ = env
    pid = "mx-export-1"
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version)
        data = json.loads(row.data)
        data.setdefault("parts", []).append({
            "id": pid, "name": "MOSFET", "stockCode": "MX-1", "qty": 5,
            "unit": "عدد", "partNumber": "2N7002",
            "mouser": {"manufacturerPartNumber": "2N7002",
                       "manufacturer": "onsemi", "price": 9.99,
                       "currency": "USD", "stock": 7,
                       "fetchedAt": "2000-01-01T00:00:00"}})
        row.data = json.dumps(data, ensure_ascii=False)
        db.commit()
    try:
        c.post("/api/mouser/batch", headers=h, json={"items": [
            {"id": pid, "mpn": "2N7002", "manufacturer": "onsemi"}]})
        r = c.post("/api/parts/export", headers=h, json={
            "partIds": [pid], "listName": "قطعات", "view": "parts",
            "columns": "visible",
            "visibleColumns": [{"key": "name", "label": "نام"},
                               {"key": "mouserPrice",
                                "label": "قیمت Mouser"},
                               {"key": "mouserStock",
                                "label": "موجودی در Mouser"}]})
        assert r.status_code == 200, r.text[:300]
        import io
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(r.content)).active
        values = [str(c.value) for row in ws.iter_rows() for c in row
                  if c.value is not None]
        # today's daily cache wins over stale stored 9.99 / 7
        assert any("0.91" in v for v in values), values
        assert any(v == "100" for v in values), values
        assert not any("9.99" in v for v in values), values
    finally:
        with main.SessionLocal() as db:
            row = db.query(main.AppState).filter(
                main.AppState.id == 1).first()
            row.data, row.version = snap
            db.commit()


# ---- frontend invariants ----

def test_frontend_identity_and_safety_invariants():
    assert "mpn:p.partNumber" in INDEX  # current identity first
    assert "mouserIdentityKey" in INDEX
    assert "delete MOUSER_DISPLAY[p.id]" in INDEX  # edit invalidation
    assert "_mouserFailUntil" in INDEX  # error backoff, no toast loop
    assert "need.slice(0,500)" in INDEX  # show-all cap
    assert "mouserSafeHref" in INDEX
    assert "serverNowMs" in INDEX.split("function mouserTehranToday")[1][:300]
    assert "_mouserPartSeq" in INDEX  # popup race token
    assert "force:!!force" in INDEX
    assert "mouserClearKey" in INDEX
    # stale stored stock must not export/display as current
    assert "p.mouser&&p.mouser.stock" not in INDEX


def test_link_identity_wins_over_mismatched_mpn(env):
    c, h, calls = env
    r = c.post("/api/mouser/part", headers=h, json={
        "url": "https://www.mouser.com/en/ProductDetail/onsemi/2N7002",
        "mpn": "NE555", "manufacturer": "TI"})
    assert r.status_code == 200, r.text
    assert r.json()["manufacturerPartNumber"] == "2N7002"
    assert calls == ["2N7002"]  # NE555 never searched, cache not poisoned


def test_pipe_in_link_rejected(env):
    c, h, calls = env
    r = c.post("/api/mouser/part", headers=h, json={
        "url": "https://www.mouser.com/ProductDetail/Acme/ABC%7CDEF"})
    assert r.status_code == 400
    assert calls == []


def test_negative_cache_no_quota_respend(env, monkeypatch):
    c, h, calls = env
    monkeypatch.setattr(main, "_mouser_search", lambda k, pn: [])
    body = {"mpn": "NOPE-1", "manufacturer": "onsemi"}
    assert c.post("/api/mouser/part", headers=h,
                  json=body).status_code == 404
    assert c.post("/api/mouser/part", headers=h,
                  json=body).status_code == 404
    r = c.post("/api/mouser/batch", headers=h, json={"items": [
        {"id": "x", "mpn": "NOPE-1", "manufacturer": "onsemi"}]})
    assert r.status_code == 200 and r.json()["results"] == {}
    assert r.json()["calls"] == 0


def test_batch_one_bad_item_does_not_kill_batch(env):
    c, h, calls = env
    r = c.post("/api/mouser/batch", headers=h, json={"items": [
        {"id": "bad", "mpn": "A|B", "manufacturer": "onsemi"},
        {"id": "bad", "mpn": "2N7002", "manufacturer": "onsemi"},
        {"id": "good", "mpn": "2N7002", "manufacturer": "onsemi"},
        {"id": "", "mpn": "2N7002", "manufacturer": "onsemi"}]})
    assert r.status_code == 200, r.text
    assert list(r.json()["results"].keys()) == ["good"]
