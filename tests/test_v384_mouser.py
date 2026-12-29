# -*- coding: utf-8 -*-
"""v3.8.4 -- Mouser Search API integration."""
import os

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = ("https://www.mouser.com/en/ProductDetail/onsemi/2N7002"
       "?qs=0dwsXDNhqlz66WJJhrTFjQ%3D%3D")

PART = {
    "MouserPartNumber": "512-2N7002",
    "ManufacturerPartNumber": "2N7002",
    "Manufacturer": "onsemi",
    "Description": "MOSFETs N-CHANNEL 60V 115mA",
    "Category": "MOSFETs",
    "Availability": "392509 In Stock",
    "AvailabilityInStock": "392509",
    "AvailabilityOnOrder": [],
    "LeadTime": "364 Days",
    "ROHSStatus": "RoHS Compliant",
    "Min": "1", "Mult": "1",
    "PriceBreaks": [{"Quantity": 1, "Price": "€0.91",
                     "RawPrice": 0.91, "Currency": "EUR"}],
    "ImagePath": "https://www.mouser.com/images/x.jpg",
    "DataSheetUrl": "https://www.mouser.com/datasheet/2/308/x.pdf",
    "ProductDetailUrl": URL,
    "ProductAttributes": [],
}


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def admin_h(client):
    r = client.post("/api/login", auth=ADMIN, headers={"X-Takeover": "true"})
    return {"X-Session-Id": r.json()["session_id"]}


def test_parse_link_and_pick():
    assert main._mouser_parse_link(URL) == ("onsemi", "2N7002")
    other = dict(PART, Manufacturer="Diotec",
                 ProductDetailUrl="https://www.mouser.com/x")
    assert main._mouser_pick([other, PART], URL, "2N7002", "onsemi") is PART
    out = main._mouser_normalize(PART)
    assert out["currency"] == "EUR" and out["price"] == 0.91
    assert out["stock"] == 392509


def test_config_masked_no_rates(client, admin_h):
    r = client.post("/api/mouser/config", auth=ADMIN, headers=admin_h,
                    json={"apiKey": "12345678-aaaa-bbbb-cccc-1234567890ab"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["hasKey"] is True
    assert "12345678-aaaa" not in str(body)
    assert "usdRate" not in body and "eurRate" not in body  # v3.8.32
    r = client.get("/api/mouser/config")
    assert r.status_code in (401, 403)


def test_part_lookup(client, admin_h, monkeypatch):
    monkeypatch.setattr(main, "_mouser_search",
                        lambda key, pn: [PART])
    r = client.post("/api/mouser/part", auth=ADMIN, headers=admin_h,
                    json={"url": URL})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["mouserPartNumber"] == "512-2N7002"
    assert d["currency"] == "EUR"
    assert "rates" not in d  # v3.8.32: Toman conversion removed


def test_mouser_ui_present():
    html = open(os.path.join(ROOT, "app/frontend/index.html"),
                encoding="utf-8").read()
    for needle in ("openMouserSettings", "openMouserPart",
                   "mouserPrice", "mouserStock", "img-src-tab",
                   "partImgFetchFromMouser", "mouserDownloadDatasheet",
                   "MOUSER_CURRENCY_SYMBOL"):
        assert needle in html, needle


def test_batch_lookup(client, admin_h, monkeypatch):
    calls = []
    def fake_search(key, pn):
        calls.append(pn)
        return [PART]
    monkeypatch.setattr(main, "_mouser_search", fake_search)
    with main.SessionLocal() as db:  # v3.8.35: start from a cold daily cache
        db.query(main.MouserDailyCache).delete(synchronize_session=False)
        db.commit()
    items = [{"id": "p%d" % i, "url": URL} for i in range(12)]
    r = client.post("/api/mouser/batch", auth=ADMIN, headers=admin_h,
                    json={"items": items})
    assert r.status_code == 200, r.text
    assert len(r.json()["results"]) == 12
    assert len(calls) == 1  # v3.8.35: identical identities fetch once


def test_pick_never_falls_back_to_first_result():
    # Internal warehouse stock code: search returns unrelated parts.
    assert main._mouser_pick([PART], "", "R-1206-154", "") is None
    # Batch chunk: first result belongs to another item in the chunk.
    other = dict(PART, ManufacturerPartNumber="NE555P",
                 MouserPartNumber="595-NE555P")
    assert main._mouser_pick([other, PART], "", "R-0402-110", "") is None
    # Known manufacturer must match too.
    assert main._mouser_pick([PART], "", "2N7002", "Diotec") is None
    assert main._mouser_pick([PART], "", "2N7002", "onsemi") is PART
    assert main._mouser_pick([], "", "2N7002", "") is None


def test_batch_skips_unmatched_internal_codes(client, admin_h, monkeypatch):
    monkeypatch.setattr(main, "_mouser_search",
                        lambda key, pn: [PART])
    items = [{"id": "a", "mpn": "R-1206-154"},
             {"id": "b", "url": URL}]
    r = client.post("/api/mouser/batch", auth=ADMIN, headers=admin_h,
                    json={"items": items})
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert "a" not in results
    assert results["b"]["mouserPartNumber"] == "512-2N7002"


def test_pick_accepts_same_product_under_other_locale():
    # User pasted an eu.mouser.com link without qs; the API returns
    # the www link with qs. Same manufacturer/MPN path = same part.
    eu = "https://eu.mouser.com/de/ProductDetail/onsemi/2N7002"
    assert main._mouser_pick([PART], eu, "2N7002", "onsemi") is PART
    # A different MPN under the same manufacturer must not match.
    other = dict(PART, ManufacturerPartNumber="2N7002K",
                 MouserPartNumber="512-2N7002K",
                 ProductDetailUrl="https://www.mouser.com/en/"
                                  "ProductDetail/onsemi/2N7002K?qs=x")
    assert main._mouser_pick([other], eu, "2N7002", "onsemi") is None


def test_pick_manufacturer_slug_vs_api_name():
    # Link slug "Microchip-Technology", API name "Microchip".
    part = dict(PART, Manufacturer="Microchip",
                ManufacturerPartNumber="PIC16F877A",
                MouserPartNumber="579-PIC16F877A",
                ProductDetailUrl="https://www.mouser.com/en/"
                                 "ProductDetail/Microchip-Technology/"
                                 "PIC16F877A?qs=y")
    assert main._mouser_pick(
        [part], "", "PIC16F877A", "Microchip Technology") is part
    assert main._mouser_pick(
        [part], "", "PIC16F877A", "Texas Instruments") is None
