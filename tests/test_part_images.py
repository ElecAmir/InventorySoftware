"""Part images (v71, server side): storage, fetch, upload, GET, DELETE.

Covers the part_images table migration, the LCSC parser (og:image path and
gallery fallback path, against a fixture that mimics the real LCSC page
structure verified live on 2026-11-30), the Mouser/DigiKey rejection,
validation (non-image, oversize, unreachable host), upload, GET incl. the
thumbnail fallback and 404, DELETE idempotence, and auth on every endpoint.
HTTP is mocked at main._part_image_http_get (or at urllib.request.urlopen
for the oversize-page case); no test touches the real internet.
"""
import base64
import io
import json
import os
import urllib.error

import pytest
from fastapi.testclient import TestClient

import main

# 1x1 transparent PNG (magic bytes 89 50 4E 47 ...).
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")
# Minimal JPEG (SOI + JFIF header; Pillow is not needed to *store* it, only
# to thumbnail it — and the thumbnail path tolerates an undecodable image).
JPEG_MIN = bytes.fromhex(
    "ffd8ffe000104a46494600010101006000600000ffd9")
LCSC_PAGE = "https://www.lcsc.com/product-detail/C145305.html"
LCSC_FRONT = ("https://assets.lcsc.com/images/lcsc/900x900/"
              "20220905_Vishay-Intertech-1N4001-E3-54_C145305_front.jpg")
LCSC_BACK = ("https://assets.lcsc.com/images/lcsc/900x900/"
             "20220905_Vishay-Intertech-1N4001-E3-54_C145305_back.jpg")


def auth(username="admin", password="admin123", session_id=None):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}"}
    if session_id is not None:
        headers["X-Session-Id"] = session_id
    return headers


@pytest.fixture()
def clean_admin():
    # Bootstrap migrate+seed first: unlike the full suite, a standalone run
    # of this file has no earlier TestClient lifespan to create the tables.
    main.migrate_database()
    with main.SessionLocal() as db:
        main.seed_data(db)
        db.commit()
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.PartImage).delete()
        db.commit()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        # v88 (A31): image endpoints 404 for parts that are not in state, so
        # the p1..p14 ids used by the tests below must exist as real parts.
        data = json.loads(row.data)
        have = {str(p.get("id")) for p in data.get("parts", [])
                if isinstance(p, dict)}
        for i in range(1, 15):
            pid = "p%d" % i
            if pid not in have:
                data.setdefault("parts", []).append(_part(pid, "P-%d" % i))
        if "p5b" not in have:
            data.setdefault("parts", []).append(_part("p5b", "P-5b"))
        row.data = json.dumps(data)
        db.commit()
        saved = (row.data, row.version)
    yield
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.PartImage).delete()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        row.data, row.version = saved
        db.commit()


def _login(client):
    response = client.post("/api/login", headers=auth())
    assert response.status_code == 200, response.text
    return {**auth(), "X-Session-Id": response.json()["session_id"]}


def _fixture_html():
    path = os.path.join(os.path.dirname(__file__), "lcsc_product_fixture.html")
    with open(path, encoding="utf-8") as f:
        return f.read()


def _jpeg_bytes(width=400, height=300, color=(200, 30, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _rgba_png_bytes(width=400, height=300):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (width, height), (10, 20, 30, 128)).save(buf, "PNG")
    return buf.getvalue()


class _FakeHttp:
    """Stand-in for main._part_image_http_get: route by URL substring."""

    def __init__(self, routes):
        # routes: list of (substring, (data, content_type, final_url) or exc)
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=10):
        self.calls.append(url)
        for needle, result in self.routes:
            if needle in url:
                if isinstance(result, Exception):
                    raise result
                return result
        raise AssertionError(f"unexpected fetch URL: {url}")


def _lcsc_routes(page_html=None, image_data=None, image_ctype="image/jpeg"):
    page_html = _fixture_html() if page_html is None else page_html
    image_data = _jpeg_bytes() if image_data is None else image_data
    return [
        ("product-detail", (page_html.encode("utf-8"), "text/html; charset=utf-8", LCSC_PAGE)),
        ("assets.lcsc.com", (image_data, image_ctype, LCSC_FRONT)),
    ]


# ==== migration / table ====

def test_part_images_table_created_by_migration(clean_admin):
    main.migrate_database()
    with main.SessionLocal() as db:
        row = db.execute(main.text(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='part_images'"
        )).first()
        assert row is not None
        cols = {r[1] for r in db.execute(
            main.text("PRAGMA table_info(part_images)"))}
        assert {"part_id", "image", "mime", "source_url", "thumb",
                "created_at", "updated_at"} <= cols
        db.add(main.PartImage(part_id="p-mig", image=b"\xff\xd8\xff",
                              mime="image/jpeg", source_url="",
                              thumb=None))
        db.commit()
        assert db.query(main.PartImage).filter_by(part_id="p-mig").first() is not None


# ==== parser (unit) ====

def test_extract_og_image_first_from_fixture():
    url = main._extract_product_image_url(_fixture_html(), LCSC_PAGE)
    assert url == LCSC_FRONT


def test_extract_gallery_fallback_skips_logo():
    html = _fixture_html()
    # Strip the og:image tags: the gallery fallback must find the front
    # photo, not the logo image that appears first in the <img> list.
    import re
    html = re.sub(r'<meta[^>]+og:image[^>]+>', "", html)
    url = main._extract_product_image_url(html, LCSC_PAGE)
    assert url == LCSC_FRONT


def test_extract_no_image_returns_none():
    assert main._extract_product_image_url("<html><body>no pictures</body></html>",
                                           LCSC_PAGE) is None


def test_canonicalise_strips_lcsc_tracking_params():
    tracked = (LCSC_PAGE + "?s_z=n_q_1N4001%2520&spm=wm.fly.bg.0.stp"
               "&lcsc_vid=EVEKAVEFQwAPVwACQwJeU11RFVNeVQVQRlBaXlVQRgMxVlNfQVFbV1ReRlVdUzsOAxUeFF5JWBYZEEoKFBINSQcJGk4eFQsCAgIaSgADAwAHC0slQFJeU1dTWQkaCgg%3D")
    assert main._canonicalise_part_image_url(tracked) == LCSC_PAGE


# ==== fetch (mocked HTTP) ====

def test_fetch_lcsc_og_image_stores_and_serves(clean_admin, monkeypatch):
    fake = _FakeHttp(_lcsc_routes())
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    with TestClient(main.app) as client:
        headers = _login(client)
        tracked = LCSC_PAGE + "?s_z=n_q_1N4001%2520&spm=wm.fly.bg.0.stp&lcsc_vid=XYZ"
        resp = client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p1", "url": tracked})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["partId"] == "p1"
        assert body["mime"] == "image/jpeg"
        assert body["sourceUrl"] == LCSC_PAGE  # tracking params stripped
        assert body["hasThumb"] is True  # Pillow present in the test venv
        assert fake.calls[0] == LCSC_PAGE  # page fetched canonicalised
        assert fake.calls[1] == LCSC_FRONT  # first og:image downloaded
        got = client.get("/api/part-image/p1", headers=headers)
        assert got.status_code == 200
        assert got.headers["content-type"].startswith("image/jpeg")
        assert got.content[:2] == b"\xff\xd8"  # v3.7.0: fetched image is recompressed
        assert got.headers.get("etag")
        assert "max-age=86400" in got.headers.get("cache-control", "")
        thumb = client.get("/api/part-image/p1?thumb=1", headers=headers)
        assert thumb.status_code == 200
        assert thumb.headers["content-type"].startswith("image/")
        assert len(thumb.content) < len(got.content)


def test_fetch_gallery_fallback_when_no_og_image(clean_admin, monkeypatch):
    import re
    html = re.sub(r'<meta[^>]+og:image[^>]+>', "", _fixture_html())
    fake = _FakeHttp(_lcsc_routes(page_html=html))
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p2", "url": LCSC_PAGE})
        assert resp.status_code == 200, resp.text
        assert resp.json()["mime"] == "image/jpeg"
        assert fake.calls[1] == LCSC_FRONT


def test_fetch_mouser_and_digikey_rejected_in_persian(clean_admin, monkeypatch):
    calls = []
    monkeypatch.setattr(main, "_part_image_http_get",
                        lambda url, timeout=10: calls.append(url) or (_ for _ in ()).throw(
                            AssertionError("blocked host must not be fetched")))
    with TestClient(main.app) as client:
        headers = _login(client)
        for url, needle in (
                ("https://www.mouser.com/ProductDetail/123", "Mouser"),
                ("https://www.digikey.com/en/products/detail/abc/123", "DigiKey"),
                ("https://eu.mouser.com/ProductDetail/123", "Mouser"),
                ("https://www.digikey.co.uk/en/products/detail/abc/123", "DigiKey")):
            resp = client.post("/api/part-image/fetch", headers=headers,
                               json={"partId": "p3", "url": url})
            assert resp.status_code == 400, (url, resp.text)
            assert needle in resp.json()["detail"]
        assert calls == []  # no HTTP attempt at all for blocked hosts


def test_fetch_no_image_on_page_404(clean_admin, monkeypatch):
    fake = _FakeHttp([("product-detail", (b"<html><body>empty</body></html>",
                                          "text/html", LCSC_PAGE))])
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p4", "url": LCSC_PAGE})
        assert resp.status_code == 404, resp.text
        assert "تصویر" in resp.json()["detail"]


def test_fetch_non_image_content_rejected(clean_admin, monkeypatch):
    fake = _FakeHttp(_lcsc_routes(image_data=b"<html>not an image</html>",
                                  image_ctype="text/html"))
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p5", "url": LCSC_PAGE})
        assert resp.status_code == 415, resp.text


def test_fetch_wrong_magic_bytes_rejected(clean_admin, monkeypatch):
    fake = _FakeHttp(_lcsc_routes(image_data=b"this is not image bytes",
                                  image_ctype="image/jpeg"))
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p5b", "url": LCSC_PAGE})
        assert resp.status_code == 415, resp.text


def test_fetch_unreachable_host_502(clean_admin, monkeypatch):
    def boom(url, timeout=10):
        raise urllib.error.URLError("Name or service not known")
    monkeypatch.setattr(main, "_part_image_http_get", boom)
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p6", "url": LCSC_PAGE})
        assert resp.status_code == 502, resp.text
        assert "ممکن نشد" in resp.json()["detail"]


def test_fetch_oversize_image_rejected(clean_admin, monkeypatch):
    # Exercise the real cap inside _part_image_http_get via a fake urlopen.
    big = b"\xff\xd8\xff" + b"x" * (main.PART_IMAGE_MAX_BYTES + 1)

    class Resp:
        headers = {"Content-Type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return big[:n] if n and n > 0 else big

        def geturl(self):
            return LCSC_FRONT

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10: Resp())
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p7", "url": LCSC_PAGE})
        # The page fetch itself hits the cap first (the fake returns the big
        # body for every URL), so either way the request must fail with 413.
        assert resp.status_code == 413, resp.text


def test_fetch_replaces_existing_image(clean_admin, monkeypatch):
    fake = _FakeHttp(_lcsc_routes())
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    with TestClient(main.app) as client:
        headers = _login(client)
        for _ in range(2):
            resp = client.post("/api/part-image/fetch", headers=headers,
                               json={"partId": "p8", "url": LCSC_PAGE})
            assert resp.status_code == 200, resp.text
        with main.SessionLocal() as db:
            assert db.query(main.PartImage).filter_by(part_id="p8").count() == 1


def test_fetch_invalid_url_and_missing_part_id(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        assert client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p9", "url": "not a url"}).status_code == 400
        assert client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "", "url": LCSC_PAGE}).status_code == 400
        assert client.post("/api/part-image/fetch", headers=headers,
                           json={"partId": "p9", "url": ""}).status_code == 400


# ==== thumbnails ====

def test_thumbnail_rules():
    thumb, mime = main._make_part_image_thumb(_jpeg_bytes(), "image/jpeg")
    assert thumb is not None and mime == "image/jpeg"
    from PIL import Image
    with Image.open(io.BytesIO(thumb)) as im:
        assert max(im.size) <= 200
    thumb, mime = main._make_part_image_thumb(_rgba_png_bytes(), "image/png")
    assert thumb is not None and mime == "image/png"  # transparency -> PNG
    with Image.open(io.BytesIO(thumb)) as im:
        assert max(im.size) <= 200


def test_thumbnail_degrades_without_pillow(monkeypatch):
    monkeypatch.setattr(main, "_PILImage", None)
    thumb, mime = main._make_part_image_thumb(_jpeg_bytes(), "image/jpeg")
    assert (thumb, mime) == (None, None)


def test_thumb_param_falls_back_to_full_image_without_pillow(clean_admin, monkeypatch):
    monkeypatch.setattr(main, "_PILImage", None)
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/p10", headers=headers,
                           files={"file": ("t.png", PNG_1X1, "image/png")})
        assert resp.status_code == 200, resp.text
        assert resp.json()["hasThumb"] is False
        got = client.get("/api/part-image/p10?thumb=1", headers=headers)
        assert got.status_code == 200
        assert got.content == PNG_1X1  # fallback: full image, never 404


# ==== upload / GET / DELETE ====

def test_upload_valid_png_and_get(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/p11", headers=headers,
                           files={"file": ("t.png", PNG_1X1, "image/png")})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["mime"] == "image/png" and body["size"] == len(PNG_1X1)
        assert body["sourceUrl"] == ""
        got = client.get("/api/part-image/p11", headers=headers)
        assert got.status_code == 200 and got.content == PNG_1X1
        assert got.headers["content-type"].startswith("image/png")
        # ETag revalidation: same ETag -> 304.
        etag = got.headers["etag"]
        again = client.get("/api/part-image/p11", headers={**headers, "If-None-Match": etag})
        assert again.status_code == 304


def test_upload_wrong_type_rejected(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/p12", headers=headers,
                           files={"file": ("t.txt", b"hello", "text/plain")})
        assert resp.status_code == 415, resp.text
        # Declared image/* but the bytes are not an image.
        resp = client.post("/api/part-image/p12", headers=headers,
                           files={"file": ("t.png", b"hello", "image/png")})
        assert resp.status_code == 415, resp.text


def test_upload_oversize_rejected(clean_admin):
    big = b"\xff\xd8\xff" + b"x" * (main.PART_IMAGE_MAX_BYTES + 1)
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.post("/api/part-image/p13", headers=headers,
                           files={"file": ("big.jpg", big, "image/jpeg")})
        assert resp.status_code == 413, resp.text


def test_get_missing_image_404(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        resp = client.get("/api/part-image/no-such-part", headers=headers)
        assert resp.status_code == 404, resp.text


def test_delete_idempotent(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        client.post("/api/part-image/p14", headers=headers,
                    files={"file": ("t.png", PNG_1X1, "image/png")})
        resp = client.delete("/api/part-image/p14", headers=headers)
        assert resp.status_code == 200 and resp.json() == {"ok": True, "deleted": True}
        resp = client.delete("/api/part-image/p14", headers=headers)
        assert resp.status_code == 200 and resp.json() == {"ok": True, "deleted": False}
        assert client.get("/api/part-image/p14", headers=headers).status_code == 404


# ==== orphan pruning (part deleted via PUT /api/state) ====

def _edit_headers(client, headers):
    state = client.get("/api/state", headers=headers)
    assert state.status_code == 200, state.text
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    return edit


def _part(pid, code):
    return {"id": pid, "stockCode": code, "name": "قطعه " + code,
            "value": "", "locationId": None, "palletId": None,
            "projectRef": None, "qty": 10, "unit": "عدد", "buyDate": "",
            "source": "", "price": None, "note": "", "attrs": {}, "lowMin": None}


def test_deleting_part_prunes_its_image(clean_admin):
    with TestClient(main.app) as client:
        headers = _login(client)
        base = client.get("/api/state", headers=headers).json()
        base["parts"] = list(base.get("parts") or []) + [
            _part("orph-part-1", "ORPH-1"), _part("orph-part-2", "ORPH-2")]
        edit = _edit_headers(client, headers)
        resp = client.put("/api/state", json=base, headers=edit)
        assert resp.status_code == 200, resp.text
        for pid in ("orph-part-1", "orph-part-2"):
            up = client.post(f"/api/part-image/{pid}", headers=headers,
                             files={"file": ("t.png", PNG_1X1, "image/png")})
            assert up.status_code == 200, up.text
        # Delete only the first part through a state save.
        state = client.get("/api/state", headers=headers).json()
        state["parts"] = [p for p in state["parts"] if p["id"] != "orph-part-1"]
        edit = _edit_headers(client, headers)
        resp = client.put("/api/state", json=state, headers=edit)
        assert resp.status_code == 200, resp.text
        assert client.get("/api/part-image/orph-part-1", headers=headers).status_code == 404
        assert client.get("/api/part-image/orph-part-2", headers=headers).status_code == 200
        with main.SessionLocal() as db:
            assert db.query(main.PartImage).filter_by(part_id="orph-part-1").first() is None
            assert db.query(main.PartImage).filter_by(part_id="orph-part-2").first() is not None


# ==== auth ====

def test_part_image_endpoints_require_session(clean_admin, monkeypatch):
    fake = _FakeHttp(_lcsc_routes())
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    with TestClient(main.app) as client:
        with main.SessionLocal() as db:
            db.query(main.UserSession).delete()
            db.commit()
        no_session = auth()  # Basic auth, but no X-Session-Id
        assert client.get("/api/part-image/p1", headers=no_session).status_code == 401
        assert client.post("/api/part-image/fetch", headers=no_session,
                           json={"partId": "p1", "url": LCSC_PAGE}).status_code == 401
        assert client.post("/api/part-image/p1", headers=no_session,
                           files={"file": ("t.png", PNG_1X1, "image/png")}).status_code == 401
        assert client.delete("/api/part-image/p1", headers=no_session).status_code == 401
        # And with a valid session they all answer (fetch path proves it).
        headers = _login(client)
        assert client.get("/api/part-image/p1", headers=headers).status_code == 404
