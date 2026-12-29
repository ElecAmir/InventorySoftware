"""v3.8.10: Mouser HD image twin first, thumbnail fallback.

The Search API only exposes the ~150px thumbnail ImagePath
(/images/<manufacturer>/images/<file>_SPL.jpg); the site zoom view
serves a high-quality twin under /hd/ (found by Amirhosein
2026-12-24, verified live: sample 1200x800, twin existed for 11/20
random cached parts, misses return HTML). _mouser_fetch_image tries
HD first (apex-first with www fallback, v3.8.8) and falls back to
the thumbnail. The TEMP bulk tool gains an upgrade mode that
re-fetches Mouser-sourced existing images HD-only and replaces them
only with a strictly larger image; manual/other-source photos are
never touched. All network here is mocked.
"""
import base64
import io
import json
import time
import urllib.error
import urllib.request
import uuid

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
THUMB = "https://www.mouser.com/images/dfrobot/images/FIT1035_SPL.jpg"
HD = "https://www.mouser.com/images/dfrobot/hd/FIT1035_SPL.jpg"
HD_APEX = "https://mouser.com/images/dfrobot/hd/FIT1035_SPL.jpg"
THUMB_APEX = "https://mouser.com/images/dfrobot/images/FIT1035_SPL.jpg"
BLOCK = b"<!DOCTYPE html><html><title>Access denied</title></html>"


def _jpeg(w, h, colour=(30, 120, 200)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, "JPEG")
    return buf.getvalue()


class _Resp:
    def __init__(self, data):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self._data[:n] if n and n > 0 else self._data


def _fake_urlopen(monkeypatch, behaviour, seen):
    def fake(req, timeout=None):
        url = req.full_url
        seen.append(url)
        result = behaviour[url]
        if isinstance(result, Exception):
            raise result
        return _Resp(result)
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    # v3.8.36: _mouser_fetch uses a redirect-validating opener
    class _Opener:
        def open(self, req, timeout=None):
            return fake(req, timeout=timeout)
    monkeypatch.setattr(urllib.request, "build_opener",
                        lambda *a, **k: _Opener())


# ---- HD derivation ----------------------------------------------------

def test_hd_derivation_matching():
    assert main._mouser_hd_url(THUMB) == HD
    assert main._mouser_hd_url(THUMB_APEX) == HD_APEX
    assert main._mouser_hd_url(THUMB + "?qs=abc") == HD + "?qs=abc"


def test_hd_derivation_non_matching_unchanged():
    for url in (
        HD,  # already HD
        "https://www.mouser.com/images/ok.jpg",  # no manufacturer segment
        "https://www.mouser.com/images/dfrobot/FIT1035_SPL.jpg",
        "https://www.mouser.de/images/dfrobot/images/FIT1035_SPL.jpg",
        "https://assets.lcsc.com/images/dfrobot/images/FIT1035_SPL.jpg",
        "https://www.mouser.com/datasheet/3/1/x.pdf",
        "",
    ):
        assert main._mouser_hd_url(url) == url, url


# ---- HD-first fetch ---------------------------------------------------

def test_fetch_image_hd_first_success(monkeypatch):
    seen = []
    hd = _jpeg(1200, 800)
    _fake_urlopen(monkeypatch, {HD_APEX: hd}, seen)
    data, source = main._mouser_fetch_image(THUMB)
    assert data == hd
    assert source == HD
    assert seen == [HD_APEX]  # thumbnail never requested


def test_fetch_image_hd_miss_falls_back_to_thumbnail(monkeypatch):
    seen = []
    thumb = _jpeg(150, 100)
    _fake_urlopen(monkeypatch,
                  {HD_APEX: BLOCK, HD: BLOCK, THUMB_APEX: thumb}, seen)
    data, source = main._mouser_fetch_image(THUMB)
    assert data == thumb
    assert source == THUMB
    assert seen == [HD_APEX, HD, THUMB_APEX]


def test_fetch_image_hd_network_error_falls_back(monkeypatch):
    seen = []
    thumb = _jpeg(150, 100)
    _fake_urlopen(monkeypatch,
                  {HD_APEX: urllib.error.URLError("boom"),
                   HD: urllib.error.URLError("boom"),
                   THUMB_APEX: thumb}, seen)
    data, source = main._mouser_fetch_image(THUMB)
    assert data == thumb
    assert source == THUMB


def test_fetch_image_hd_only_miss_returns_block_body(monkeypatch):
    # Upgrade path: no thumbnail re-fetch; caller counts this as kept.
    seen = []
    _fake_urlopen(monkeypatch, {HD_APEX: BLOCK, HD: BLOCK}, seen)
    data, source = main._mouser_fetch_image(THUMB, hd_only=True)
    assert data == BLOCK
    assert source == HD
    assert seen == [HD_APEX, HD]


def test_fetch_image_non_mouser_pattern_unchanged(monkeypatch):
    seen = []
    jpeg = _jpeg(150, 100)
    url = "https://www.mouser.com/images/ok.jpg"
    _fake_urlopen(monkeypatch,
                  {"https://mouser.com/images/ok.jpg": jpeg}, seen)
    data, source = main._mouser_fetch_image(url)
    assert data == jpeg
    assert source == url
    assert seen == ["https://mouser.com/images/ok.jpg"]


# ---- TEMP bulk upgrade ------------------------------------------------

def _basic(creds):
    tok = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return {"Authorization": f"Basic {tok}"}


def _login(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=creds[0]).delete(
            synchronize_session=False)
        db.query(main.Lock).filter_by(user=creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", headers=_basic(creds))
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _part(pid, image_url=None):
    part = {
        "id": pid, "name": "قطعه تست 3810", "stockCode": "T3810-" + pid[-6:],
        "value": "", "locationId": None, "palletId": None,
        "projectRef": None, "qty": 5, "unit": "عدد", "buyDate": "",
        "source": "Mouser", "price": 1.5, "note": "", "attrs": {},
        "lowMin": None, "imgLink": "",
        "imgLink2": "https://www.mouser.com/ProductDetail/X/Y?qs=zz",
    }
    if image_url:
        part["mouser"] = {"imagePath": image_url,
                          "mouserPartNumber": "000-" + pid[-6:]}
    return part


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        with main.SessionLocal() as db:
            row = db.query(main.AppState).filter(main.AppState.id == 1).first()
            snap = (row.data, row.version) if row else None
            img_ids = {pid for (pid,) in db.query(main.PartImage.part_id).all()}
        yield c
        with main.SessionLocal() as db:
            db.query(main.PartImage).filter(
                ~main.PartImage.part_id.in_(img_ids or {""})).delete(
                synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            if snap is not None:
                row = db.query(main.AppState).filter(
                    main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()


def _seed(parts):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        ids = {p["id"] for p in parts}
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") not in ids] + parts
        row.data = json.dumps(data, ensure_ascii=False)
        db.commit()


def _img_url(name):
    return f"https://www.mouser.com/images/acme/images/{name}_SPL.jpg"


def test_mouser_image_endpoint_stores_hd(client, monkeypatch):
    tag = uuid.uuid4().hex[:8]
    pid = f"t3810-{tag}-one"
    _seed([_part(pid, THUMB)])
    monkeypatch.setattr(main, "mouser_part",
                        lambda payload, db=None, user=None:
                        {"imagePath": THUMB})
    seen = []
    _fake_urlopen(monkeypatch, {HD_APEX: _jpeg(1200, 800)}, seen)
    headers = _login(client, ADMIN)
    r = client.post("/api/mouser/image",
                    json={"partId": pid, "url": "https://www.mouser.com/x"},
                    headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["sourceUrl"] == HD
    with main.SessionLocal() as db:
        row = db.query(main.PartImage).filter_by(part_id=pid).first()
        assert row.source_url == HD
        assert main._image_long_side(main._media_read(row)) == 1200
    assert seen == [HD_APEX]
