"""v3.8.8: Mouser file downloads go through the apex domain.

www.mouser.com answers Python clients with an Akamai HTML block page
(HTTP 200, not an image/PDF); the same path on mouser.com serves the
real file (verified live 2026-12-24 for images and a datasheet).
_mouser_fetch tries apex first and falls back once to the original
www URL. All network here is mocked.
"""
import io
import urllib.error
import urllib.request

import pytest

import main

IMG = "https://www.mouser.com/images/stmicroelectronics/images/X_SPL.jpg"
APEX = "https://mouser.com/images/stmicroelectronics/images/X_SPL.jpg"
BLOCK = b"<!DOCTYPE html><html><title>Access denied</title></html>"


def _jpeg_bytes():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (24, 18), (30, 120, 200)).save(buf, "JPEG")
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
    """behaviour: dict url -> bytes | Exception."""
    def fake(req, timeout=None):
        url = req.full_url
        seen.append(url)
        result = behaviour[url]
        if isinstance(result, Exception):
            raise result
        return _Resp(result)
    monkeypatch.setattr(urllib.request, "urlopen", fake)


def test_apex_rewrite_only_exact_www_host():
    assert main._mouser_apex_url(IMG) == APEX
    assert main._mouser_apex_url(APEX) == APEX
    assert main._mouser_apex_url(
        "https://www.mouser.de/images/x.jpg") == \
        "https://www.mouser.de/images/x.jpg"
    assert main._mouser_apex_url(
        "https://api.mouser.com/api/v1/search") == \
        "https://api.mouser.com/api/v1/search"
    assert main._mouser_apex_url("") == ""


def test_fetch_apex_success_no_fallback(monkeypatch):
    seen = []
    jpeg = _jpeg_bytes()
    _fake_urlopen(monkeypatch, {APEX: jpeg}, seen)
    data = main._mouser_fetch(IMG, "image/*", 30,
                              main.PART_IMAGE_MAX_BYTES,
                              main._mouser_image_ok)
    assert data == jpeg
    assert seen == [APEX]


def test_fetch_block_page_falls_back_to_www(monkeypatch):
    seen = []
    jpeg = _jpeg_bytes()
    _fake_urlopen(monkeypatch, {APEX: BLOCK, IMG: jpeg}, seen)
    data = main._mouser_fetch(IMG, "image/*", 30,
                              main.PART_IMAGE_MAX_BYTES,
                              main._mouser_image_ok)
    assert data == jpeg
    assert seen == [APEX, IMG]


def test_fetch_apex_error_falls_back_to_www(monkeypatch):
    seen = []
    jpeg = _jpeg_bytes()
    _fake_urlopen(monkeypatch,
                  {APEX: urllib.error.URLError("boom"), IMG: jpeg}, seen)
    data = main._mouser_fetch(IMG, "image/*", 30,
                              main.PART_IMAGE_MAX_BYTES,
                              main._mouser_image_ok)
    assert data == jpeg
    assert seen == [APEX, IMG]


def test_fetch_both_blocked_returns_block_body(monkeypatch):
    # Caller keeps its existing "block page" message, so the body is
    # returned rather than raising.
    seen = []
    _fake_urlopen(monkeypatch, {APEX: BLOCK, IMG: BLOCK}, seen)
    data = main._mouser_fetch(IMG, "image/*", 30,
                              main.PART_IMAGE_MAX_BYTES,
                              main._mouser_image_ok)
    assert data == BLOCK
    assert seen == [APEX, IMG]


def test_fetch_both_error_raises_last(monkeypatch):
    # Caller keeps its existing network/VPN message.
    seen = []
    _fake_urlopen(monkeypatch,
                  {APEX: urllib.error.URLError("apex down"),
                   IMG: urllib.error.URLError("www down")}, seen)
    with pytest.raises(urllib.error.URLError):
        main._mouser_fetch(IMG, "image/*", 30,
                           main.PART_IMAGE_MAX_BYTES,
                           main._mouser_image_ok)
    assert seen == [APEX, IMG]


def test_temp_bulk_fetch_uses_apex_first(monkeypatch):
    # v3.8.10: HD twin first (apex), thumbnail only as fallback.
    seen = []
    jpeg = _jpeg_bytes()
    hd_apex = "https://mouser.com/images/stmicroelectronics/hd/X_SPL.jpg"
    _fake_urlopen(monkeypatch, {hd_apex: jpeg}, seen)
    data, source = main._temp_bulk_fetch_image(IMG)
    assert data == jpeg
    assert source == ("https://www.mouser.com/images/"
                      "stmicroelectronics/hd/X_SPL.jpg")
    assert seen == [hd_apex]


def test_datasheet_pdf_validation(monkeypatch):
    url = "https://www.mouser.com/datasheet/3/2620/1/X.pdf"
    apex = "https://mouser.com/datasheet/3/2620/1/X.pdf"
    seen = []
    _fake_urlopen(monkeypatch, {apex: b"%PDF-1.7 fake"}, seen)
    data = main._mouser_fetch(url, "application/pdf,*/*", 60,
                              30 * 1024 * 1024,
                              lambda body: body.startswith(b"%PDF"))
    assert data.startswith(b"%PDF")
    assert seen == [apex]
