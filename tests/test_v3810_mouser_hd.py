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
        main._TEMP_BULK_STOP.set()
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
        with main._TEMP_BULK_LOCK:
            main._TEMP_BULK_STATE.update({
                "state": "idle", "total": 0, "done": 0, "ok": 0,
                "failed": 0, "existing": 0, "noUrl": 0, "upgraded": 0,
                "kept": 0, "skippedManual": 0, "upgrade": False,
                "current": "", "failures": [], "startedAt": "",
                "finishedAt": "", "message": ""})


def _seed(parts):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        ids = {p["id"] for p in parts}
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") not in ids] + parts
        row.data = json.dumps(data, ensure_ascii=False)
        db.commit()


def _wait_done(c, headers, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = c.get("/api/temp/mouser-bulk-images/status", headers=headers)
        assert r.status_code == 200, r.text
        if r.json()["state"] in ("done", "stopped", "error"):
            return r.json()
        time.sleep(0.05)
    raise AssertionError("bulk job did not finish")


def _img_url(name):
    return f"https://www.mouser.com/images/acme/images/{name}_SPL.jpg"


def test_bulk_upgrade_replaces_only_larger_mouser_images(client, monkeypatch):
    tag = uuid.uuid4().hex[:8]
    up_id, miss_id, manual_id, big_id, new_id = (
        f"t3810-{tag}-{n}" for n in ("up", "miss", "man", "big", "new"))
    _seed([
        _part(up_id, _img_url("UP")),
        _part(miss_id, _img_url("MISS")),
        _part(manual_id, _img_url("MAN")),
        _part(big_id, _img_url("BIG")),
        _part(new_id, _img_url("NEW")),
    ])
    with main.SessionLocal() as db:
        # Mouser thumbnails already stored (150px), one manual photo,
        # one Mouser image that is already large.
        main._store_part_image(db, up_id, _jpeg(150, 100), "image/jpeg",
                               _img_url("UP"))
        main._store_part_image(db, miss_id, _jpeg(150, 100), "image/jpeg",
                               _img_url("MISS"))
        main._store_part_image(db, manual_id, _jpeg(800, 600), "image/jpeg",
                               "")  # manual upload
        main._store_part_image(db, big_id, _jpeg(1200, 800), "image/jpeg",
                               _img_url("BIG").replace("/acme/images/",
                                                       "/acme/hd/"))
        before = {pid: (r.sha256, r.source_url) for pid, r in (
            (pid, db.query(main.PartImage).filter_by(part_id=pid).first())
            for pid in (miss_id, manual_id, big_id))}

    def fake_fetch(url, hd_only=False):
        if "/UP_" in url:
            assert hd_only  # upgrade tries HD only
            return _jpeg(1200, 800), main._mouser_hd_url(url)
        if "/MISS_" in url:
            return BLOCK, main._mouser_hd_url(url)  # no HD twin
        if "/BIG_" in url:
            return _jpeg(150, 100), main._mouser_hd_url(url)  # smaller
        if "/NEW_" in url:
            assert not hd_only
            return _jpeg(900, 600), main._mouser_hd_url(url)
        raise AssertionError("manual photo must never be fetched: " + url)

    monkeypatch.setattr(main, "_temp_bulk_fetch_image", fake_fetch)
    monkeypatch.setattr(main, "_TEMP_BULK_PACE_SECONDS", 0)
    headers = _login(client, ADMIN)
    r = client.post("/api/temp/mouser-bulk-images/start",
                    json={"upgrade": True}, headers=headers)
    assert r.status_code == 200, r.text
    status = _wait_done(client, headers)
    assert status["state"] == "done"
    assert status["upgrade"] is True
    assert status["total"] == 4  # manual part is not a target
    assert status["upgraded"] == 1
    assert status["kept"] == 2  # HD miss + smaller HD
    assert status["skippedManual"] == 1
    assert status["failed"] == 0
    assert status["ok"] == 2  # 1 upgraded + 1 newly filled
    with main.SessionLocal() as db:
        row = db.query(main.PartImage).filter_by(part_id=up_id).first()
        assert "/hd/" in row.source_url
        assert main._image_long_side(main._media_read(row)) == 1200
        row = db.query(main.PartImage).filter_by(part_id=new_id).first()
        assert row is not None and "/hd/" in row.source_url
        for pid, (sha, src) in before.items():
            row = db.query(main.PartImage).filter_by(part_id=pid).first()
            assert (row.sha256, row.source_url) == (sha, src), pid


def test_bulk_upgrade_default_off_keeps_existing(client, monkeypatch):
    tag = uuid.uuid4().hex[:8]
    have_id = f"t3810-{tag}-have"
    _seed([_part(have_id, _img_url("HAVE"))])
    with main.SessionLocal() as db:
        main._store_part_image(db, have_id, _jpeg(150, 100), "image/jpeg",
                               _img_url("HAVE"))
        sha_before = db.query(main.PartImage).filter_by(
            part_id=have_id).first().sha256

    def fake_fetch(url, hd_only=False):
        raise AssertionError("existing image must not be fetched by default")

    monkeypatch.setattr(main, "_temp_bulk_fetch_image", fake_fetch)
    monkeypatch.setattr(main, "_TEMP_BULK_PACE_SECONDS", 0)
    headers = _login(client, ADMIN)
    r = client.post("/api/temp/mouser-bulk-images/start", headers=headers)
    assert r.status_code == 200, r.text
    status = _wait_done(client, headers)
    assert status["upgrade"] is False
    assert status["upgraded"] == 0
    with main.SessionLocal() as db:
        row = db.query(main.PartImage).filter_by(part_id=have_id).first()
        assert row.sha256 == sha_before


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
