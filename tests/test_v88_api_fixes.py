"""v88 API fixes (backend): part images, Excel export, stock requests,
edit lock, sessions, BOM stock-code rule.

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened. Each test restores the app_state row it touched.

NOTE (2026-12-04): two fixes in this file intentionally change behaviour
that older tests encode, so those older files fail until they are updated
to the new behaviour (they were not touched here):
- A12 (same-user lock re-acquire returns the SAME token) contradicts
  tests/test_reload_lock.py::test_same_user_can_reacquire_edit_lock_after_reload
  (it asserts the second token differs).
- A31 (part-image fetch/upload 404 for a part that is not in state)
  contradicts tests/test_part_images.py, whose fetch/upload tests use
  part ids (p1..p14) that were never seeded into state.
"""
import base64
import copy
import io
import json
import os
import socket
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("v88-viewer", "viewer123")       # preview-only, can_edit=False
EDITOR = ("v88-editor", "editor123")       # non-admin editor, can_edit=True
OTHER = ("v88-other", "other123")          # preview-only, a second viewer

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")
LCSC_PAGE = "https://www.lcsc.com/product-detail/C145305.html"
LCSC_FRONT = ("https://assets.lcsc.com/images/lcsc/900x900/"
              "20220905_Vishay-Intertech-1N4001-E3-54_C145305_front.jpg")


def auth(username="admin", password="admin123", session_id=None):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}"}
    if session_id is not None:
        headers["X-Session-Id"] = session_id
    return headers


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    main.migrate_database()
    with main.SessionLocal() as db:
        main.seed_data(db)
        db.commit()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None
        time_row = db.query(main.ServerTime).filter(main.ServerTime.id == 1).first()
        time_snap = (time_row.clock_ok if time_row else None)
    names = (VIEWER[0], EDITOR[0], OTHER[0])

    def clean():
        with main.SessionLocal() as db:
            db.query(main.StockRequest).filter(
                main.StockRequest.requester.in_(names)).delete(
                synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username.in_(names)).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username.in_(names)).delete(
                synchronize_session=False)
            db.query(main.PartImage).delete(synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            if snap is not None:
                row = db.query(main.AppState).filter(main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            if time_snap is None:
                db.query(main.ServerTime).filter(main.ServerTime.id == 1).delete(
                    synchronize_session=False)
            else:
                trow = db.query(main.ServerTime).filter(main.ServerTime.id == 1).first()
                if trow is not None:
                    trow.clock_ok = time_snap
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
    r = c.post("/api/login", headers=auth(creds[0], creds[1]))
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _login_headers(c, creds):
    return {**auth(creds[0], creds[1]), **_session(c, creds)}


def _ensure_user(c, admin_h, creds, can_edit):
    r = c.post("/api/users", headers=admin_h,
               json={"username": creds[0], "password": creds[1],
                     "can_edit": can_edit})
    assert r.status_code in (200, 409), r.text


def _part(pid, code, qty=10):
    return {"id": pid, "stockCode": code, "name": "قطعه " + code,
            "value": "", "locationId": None, "palletId": None,
            "projectRef": None, "qty": qty, "unit": "عدد", "buyDate": "",
            "source": "", "price": None, "note": "", "attrs": {}, "lowMin": None}


def _seed_parts(parts):
    """Replace the state's parts list with the given parts (direct DB write)."""
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [copy.deepcopy(p) for p in parts]
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()


def _state():
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        return json.loads(row.data)


def _jpeg_bytes(width=400, height=300, color=(200, 30, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _fixture_html():
    path = os.path.join(os.path.dirname(__file__), "lcsc_product_fixture.html")
    with open(path, encoding="utf-8") as f:
        return f.read()


class _FakeHttp:
    """Stand-in for main._part_image_http_get: route by URL substring."""

    def __init__(self, routes):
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


def _lcsc_routes(page_html=None, image_data=None):
    page_html = _fixture_html() if page_html is None else page_html
    image_data = _jpeg_bytes() if image_data is None else image_data
    return [
        ("product-detail", (page_html.encode("utf-8"), "text/html; charset=utf-8", LCSC_PAGE)),
        ("assets.lcsc.com", (image_data, "image/jpeg", LCSC_FRONT)),
    ]


def _edit_headers(client, headers):
    state = client.get("/api/state", headers=headers)
    assert state.status_code == 200, state.text
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    return edit


def _set_clock_ok(value):
    with main.SessionLocal() as db:
        row = db.query(main.ServerTime).filter(main.ServerTime.id == 1).first()
        if row is None:
            row = main.ServerTime(id=1, clock_ok=value)
            db.add(row)
        else:
            row.clock_ok = value
        db.commit()


def _export_body(ids, **kw):
    body = {"partIds": ids, "columns": "visible",
            "visibleColumns": [{"key": "name", "label": "نام"},
                               {"key": "qty", "label": "تعداد"}]}
    body.update(kw)
    return body


def _headers_of(ws):
    return [c.value for c in ws[3]]  # v3.8.26 unified: title/date rows above header


# ==== A5 — SSRF allow-list for part-image fetching ====

def test_fetch_internal_url_rejected_without_network_attempt(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("v88-p1", "V88-1")])
    monkeypatch.setattr(main, "_part_image_http_get",
                        lambda url, timeout=10: (_ for _ in ()).throw(
                            AssertionError("blocked URL must not be fetched")))
    for url in ("http://127.0.0.1:8000/api/state",
                "http://localhost:8000/api/state",
                "http://169.254.169.254/latest/meta-data/",
                "http://192.168.1.1/admin",
                "https://evil.example.com/product.jpg"):
        resp = client.post("/api/part-image/fetch", headers=admin_h,
                           json={"partId": "v88-p1", "url": url})
        assert resp.status_code == 400, (url, resp.text)


def test_fetch_non_lcsc_public_host_rejected(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("v88-p1", "V88-1")])
    monkeypatch.setattr(main, "_part_image_http_get",
                        lambda url, timeout=10: (_ for _ in ()).throw(
                            AssertionError("blocked URL must not be fetched")))
    resp = client.post("/api/part-image/fetch", headers=admin_h,
                       json={"partId": "v88-p1",
                             "url": "https://example.com/product/123"})
    assert resp.status_code == 400, resp.text
    assert "LCSC" in resp.json()["detail"]


def test_fetch_og_image_to_internal_host_rejected(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("v88-p1", "V88-1")])
    html = ('<html><head><meta property="og:image" '
            'content="http://127.0.0.1:8000/secret.jpg"></head></html>')
    fake = _FakeHttp([("product-detail",
                       (html.encode("utf-8"), "text/html", LCSC_PAGE))])
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    resp = client.post("/api/part-image/fetch", headers=admin_h,
                       json={"partId": "v88-p1", "url": LCSC_PAGE})
    assert resp.status_code == 400, resp.text
    # Only the page was fetched; the internal image URL never was.
    assert fake.calls == [LCSC_PAGE]


def test_part_image_http_get_refuses_blocked_ip(client, monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("127.0.0.1", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=10: (_ for _ in ()).throw(
                            AssertionError("blocked IP must not be fetched")))
    import fastapi
    with pytest.raises(fastapi.HTTPException) as excinfo:
        main._part_image_http_get("https://www.lcsc.com/page")
    assert excinfo.value.status_code == 400


def test_redirect_handler_refuses_internal_and_foreign_targets():
    handler = main._PartImageRedirectHandler()
    req = urllib.request.Request("https://www.lcsc.com/page")
    import fastapi
    for target in ("http://127.0.0.1:8000/api/state",
                   "http://169.254.169.254/latest/",
                   "https://evil.example.com/x.jpg"):
        with pytest.raises(fastapi.HTTPException) as excinfo:
            handler.redirect_request(req, None, 302, "Found", {}, target)
        assert excinfo.value.status_code == 400
    # An LCSC target is still followed.
    out = handler.redirect_request(req, None, 302, "Found", {},
                                   "https://assets.lcsc.com/img.jpg")
    assert out.full_url == "https://assets.lcsc.com/img.jpg"


def test_fetch_lcsc_still_works_after_allow_list(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("v88-p1", "V88-1")])
    fake = _FakeHttp(_lcsc_routes())
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    resp = client.post("/api/part-image/fetch", headers=admin_h,
                       json={"partId": "v88-p1", "url": LCSC_PAGE})
    assert resp.status_code == 200, resp.text
    assert resp.json()["partId"] == "v88-p1"


# ==== A6 — part-image writes need edit permission + confirmed clock ====

def test_preview_user_cannot_write_part_images(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    _seed_parts([_part("v88-p1", "V88-1")])
    # The preview user can still READ an image the admin stored.
    up = client.post("/api/part-image/v88-p1", headers=admin_h,
                     files={"file": ("t.png", PNG_1X1, "image/png")})
    assert up.status_code == 200, up.text
    assert client.get("/api/part-image/v88-p1", headers=viewer_h).status_code == 200
    # ...but cannot upload, fetch, or delete one.
    resp = client.post("/api/part-image/v88-p1", headers=viewer_h,
                       files={"file": ("t.png", PNG_1X1, "image/png")})
    assert resp.status_code == 403, resp.text
    fake = _FakeHttp(_lcsc_routes())
    monkeypatch.setattr(main, "_part_image_http_get", fake)
    resp = client.post("/api/part-image/fetch", headers=viewer_h,
                       json={"partId": "v88-p1", "url": LCSC_PAGE})
    assert resp.status_code == 403, resp.text
    assert fake.calls == []  # refused before any network attempt
    resp = client.delete("/api/part-image/v88-p1", headers=viewer_h)
    assert resp.status_code == 403, resp.text
    assert client.get("/api/part-image/v88-p1", headers=admin_h).status_code == 200


def test_part_image_write_blocked_when_clock_not_ok(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("v88-p1", "V88-1")])
    _set_clock_ok(False)
    try:
        resp = client.post("/api/part-image/v88-p1", headers=admin_h,
                           files={"file": ("t.png", PNG_1X1, "image/png")})
        assert resp.status_code == 423, resp.text
        fake = _FakeHttp(_lcsc_routes())
        monkeypatch.setattr(main, "_part_image_http_get", fake)
        resp = client.post("/api/part-image/fetch", headers=admin_h,
                           json={"partId": "v88-p1", "url": LCSC_PAGE})
        assert resp.status_code == 423, resp.text
        assert fake.calls == []
        resp = client.delete("/api/part-image/v88-p1", headers=admin_h)
        assert resp.status_code == 423, resp.text
    finally:
        _set_clock_ok(True)


# ==== A9 — Pillow-missing export 503 ====

def test_export_images_without_pillow_only_is_503(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("px-000", "PX-000")])
    monkeypatch.setattr(main, "_PILImage", None)  # only Pillow blocked
    assert main._XLImage is not None  # openpyxl guards its own PIL import
    resp = client.post("/api/parts/export", auth=ADMIN,
                       headers=admin_h,
                       json=_export_body(["px-000"], includeImages=True))
    assert resp.status_code == 503, resp.text
    assert "Pillow" in resp.json()["detail"]


# ==== A10 — includeImages appends the image column when missing ====

def test_export_images_appends_image_column_when_missing(client):
    import openpyxl
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("px-000", "PX-000")])
    with main.SessionLocal() as db:
        db.add(main.PartImage(part_id="px-000", image=_jpeg_bytes(),
                              mime="image/jpeg", source_url="",
                              thumb=_jpeg_bytes(120, 80)))
        db.commit()
    # No "image" in visibleColumns (the low-stock list never has one).
    resp = client.post("/api/parts/export", auth=ADMIN,
                       headers=admin_h,
                       json=_export_body(["px-000"], includeImages=True))
    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Images-Embedded"] == "1"
    wb = openpyxl.load_workbook(io.BytesIO(resp.content))
    assert "تصویر" in _headers_of(wb.active)


# ==== A25 — duplicate visibleColumns are exported once ====

def test_export_dedupes_visible_columns(client):
    import openpyxl
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("px-000", "PX-000")])
    resp = client.post("/api/parts/export", auth=ADMIN,
                       headers=admin_h,
                       json={"partIds": ["px-000"], "columns": "visible",
                             "visibleColumns": [
                                 {"key": "name", "label": "نام"},
                                 {"key": "name", "label": "نام again"},
                                 {"key": "qty", "label": "تعداد"}]})
    assert resp.status_code == 200, resp.text
    wb = openpyxl.load_workbook(io.BytesIO(resp.content))
    assert _headers_of(wb.active) == ["ردیف", "نام", "تعداد"]


# ==== EXPORT-DUP-IDS — one row per requested id occurrence ====

def test_export_emits_one_row_per_requested_id_occurrence(client):
    import openpyxl
    admin_h = _login_headers(client, ADMIN)
    _seed_parts([_part("px-dup", "PX-DUP")])
    with main.SessionLocal() as db:
        db.add(main.PartImage(part_id="px-dup", image=_jpeg_bytes(),
                              mime="image/jpeg", source_url="",
                              thumb=_jpeg_bytes(120, 80)))
        db.commit()
    resp = client.post("/api/parts/export", auth=ADMIN,
                       headers=admin_h,
                       json=_export_body(["px-dup", "px-dup", "px-dup"],
                                         includeImages=True))
    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Parts-Exported"] == "3"
    assert resp.headers["X-Images-Embedded"] == "3"
    wb = openpyxl.load_workbook(io.BytesIO(resp.content))
    ws = wb.active
    assert ws.max_row == 6  # title + date/count + header + 3 identical rows
    names = [ws.cell(row=r, column=2).value for r in (4, 5, 6)]
    assert names == ["قطعه PX-DUP"] * 3


# ==== A31 — part-image fetch/upload 404 for unknown parts ====

def test_fetch_unknown_part_404_before_network(client, monkeypatch):
    admin_h = _login_headers(client, ADMIN)
    monkeypatch.setattr(main, "_part_image_http_get",
                        lambda url, timeout=10: (_ for _ in ()).throw(
                            AssertionError("unknown part must not be fetched")))
    resp = client.post("/api/part-image/fetch", headers=admin_h,
                       json={"partId": "no-such-part", "url": LCSC_PAGE})
    assert resp.status_code == 404, resp.text
    with main.SessionLocal() as db:
        assert db.query(main.PartImage).filter_by(part_id="no-such-part").first() is None


def test_upload_unknown_part_404(client):
    admin_h = _login_headers(client, ADMIN)
    resp = client.post("/api/part-image/no-such-part", headers=admin_h,
                       files={"file": ("t.png", PNG_1X1, "image/png")})
    assert resp.status_code == 404, resp.text
    with main.SessionLocal() as db:
        assert db.query(main.PartImage).filter_by(part_id="no-such-part").first() is None


# ==== A11 — self-reject is forbidden like self-fulfil ====

def _file_request(c, creds, headers, part_id, qty=2):
    r = c.post("/api/stock-requests", headers=headers,
               json={"partId": part_id, "qty": qty})
    assert r.status_code == 200, r.text
    return r.json()["row"]["id"]


def test_self_reject_forbidden_like_self_fulfil(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, EDITOR, can_edit=True)
    editor_h = _login_headers(client, EDITOR)
    _seed_parts([_part("v88-req", "V88-REQ", qty=40)])
    rid = _file_request(client, EDITOR, editor_h, "v88-req")
    # (v89: the editor's own lock is needed to reach the self-checks.)
    editor_lock = _edit_headers(client, editor_h)
    resp = client.post(f"/api/stock-requests/{rid}/reject", headers=editor_lock)
    assert resp.status_code == 403, resp.text
    resp = client.post(f"/api/stock-requests/{rid}/fulfill", headers=editor_lock)
    assert resp.status_code == 403, resp.text
    # Another reviewer may still reject it.
    assert client.delete("/api/lock/edit", headers=editor_lock).status_code == 200
    resp = client.post(f"/api/stock-requests/{rid}/reject",
                       headers=_edit_headers(client, admin_h))
    assert resp.status_code == 200, resp.text
    assert resp.json()["row"]["status"] == "rejected"


# ==== A27 — admin/reviewer may cancel any pending request ====

def test_admin_and_reviewer_can_cancel_others_request(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    _ensure_user(client, admin_h, EDITOR, can_edit=True)
    _ensure_user(client, admin_h, OTHER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    editor_h = _login_headers(client, EDITOR)
    other_h = _login_headers(client, OTHER)
    _seed_parts([_part("v88-req", "V88-REQ", qty=40)])
    # A preview user who is not the owner cannot cancel.
    rid = _file_request(client, VIEWER, viewer_h, "v88-req")
    resp = client.post(f"/api/stock-requests/{rid}/cancel", headers=other_h)
    assert resp.status_code == 403, resp.text
    # An editor (reviewer) can — (v89) with their own edit lock.
    editor_lock = _edit_headers(client, editor_h)
    resp = client.post(f"/api/stock-requests/{rid}/cancel", headers=editor_lock)
    assert resp.status_code == 200, resp.text
    assert resp.json()["row"]["status"] == "canceled"
    # The admin can too.
    assert client.delete("/api/lock/edit", headers=editor_lock).status_code == 200
    rid2 = _file_request(client, VIEWER, viewer_h, "v88-req")
    resp = client.post(f"/api/stock-requests/{rid2}/cancel",
                       headers=_edit_headers(client, admin_h))
    assert resp.status_code == 200, resp.text
    assert resp.json()["row"]["status"] == "canceled"
    # And the owner still can.
    rid3 = _file_request(client, VIEWER, viewer_h, "v88-req")
    resp = client.post(f"/api/stock-requests/{rid3}/cancel", headers=viewer_h)
    assert resp.status_code == 200, resp.text


# ==== A36 — float quantities are deducted exactly ====

def test_fulfil_deducts_float_qty_exactly(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    _seed_parts([_part("v88-req", "V88-REQ", qty=10)])
    rid = _file_request(client, VIEWER, viewer_h, "v88-req", qty=2.5)
    resp = client.post(f"/api/stock-requests/{rid}/fulfill",
                       headers=_edit_headers(client, admin_h))
    assert resp.status_code == 200, resp.text
    assert resp.json()["part"]["qty"] == 7.5
    assert resp.json()["row"]["status"] == "done"
    stored = _state()
    part = next(p for p in stored["parts"] if p["id"] == "v88-req")
    assert part["qty"] == 7.5


def test_create_request_accepts_float_qty(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    _seed_parts([_part("v88-req", "V88-REQ", qty=10)])
    r = client.post("/api/stock-requests", headers=viewer_h,
                    json={"partId": "v88-req", "qty": 2.5})
    assert r.status_code == 200, r.text
    assert r.json()["row"]["qty"] == 2.5


def test_fulfil_rejects_when_float_qty_exceeds_available(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    _seed_parts([_part("v88-req", "V88-REQ", qty=2)])
    rid = _file_request(client, VIEWER, viewer_h, "v88-req", qty=2.5)
    resp = client.post(f"/api/stock-requests/{rid}/fulfill",
                       headers=_edit_headers(client, admin_h))
    assert resp.status_code == 409, resp.text
    stored = _state()
    part = next(p for p in stored["parts"] if p["id"] == "v88-req")
    assert part["qty"] == 2  # stock untouched, never negative


# ==== A12 — same-user lock re-acquire returns the existing token ====

def test_same_user_reacquire_returns_existing_token(client):
    admin_h = _login_headers(client, ADMIN)
    first = client.post("/api/lock/edit", headers=admin_h)
    assert first.status_code == 200, first.text
    first_token = first.json()["token"]
    second = client.post("/api/lock/edit", headers=admin_h)
    assert second.status_code == 200, second.text
    assert second.json()["token"] == first_token
    # The first tab's edit session still works: renew with the old token.
    renew = client.post("/api/lock/edit/renew", headers={
        **admin_h, "X-Edit-Token": first_token})
    assert renew.status_code == 200, renew.text


def test_other_user_gets_own_edit_capability(client):
    # v3.8.22: the edit lock is a per-tab capability, not a global
    # exclusion — a second editor enters edit mode in parallel and
    # gets their own token; safety comes from transactional writes
    # and the 3-way state merge.
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, EDITOR, can_edit=True)
    editor_h = _login_headers(client, EDITOR)
    first = client.post("/api/lock/edit", headers=admin_h)
    assert first.status_code == 200, first.text
    resp = client.post("/api/lock/edit", headers=editor_h)
    assert resp.status_code == 200, resp.text
    assert resp.json()["token"] != first.json()["token"]


# ==== A16 — stale sessions are cleaned up on the 409 login path ====

def test_stale_sessions_cleaned_up_on_409_login(client):
    _ensure_user(client, _login_headers(client, ADMIN), VIEWER, can_edit=False)
    now = datetime.utcnow()
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=VIEWER[0]).delete()
        db.add(main.UserSession(id="v88-stale", username=VIEWER[0],
                                last_seen=now - timedelta(seconds=main.SESSION_TTL + 60)))
        db.add(main.UserSession(id="v88-active", username=VIEWER[0],
                                last_seen=now))
        db.commit()
    resp = client.post("/api/login", headers=auth(VIEWER[0], VIEWER[1]))
    assert resp.status_code == 409, resp.text
    with main.SessionLocal() as db:
        remaining = [s.id for s in db.query(main.UserSession).filter_by(
            username=VIEWER[0]).all()]
    assert "v88-stale" not in remaining  # cleaned up despite the 409
    assert "v88-active" in remaining     # the live session is untouched


# ==== A29 — X-Takeover is case-insensitive and accepts "1" ====

def test_takeover_accepts_case_variants_and_1(client):
    _ensure_user(client, _login_headers(client, ADMIN), VIEWER, can_edit=False)
    first = client.post("/api/login", auth=VIEWER)
    assert first.status_code == 200, first.text
    for value in ("TRUE", "True", "1"):
        resp = client.post("/api/login",
                           headers={**auth(VIEWER[0], VIEWER[1]),
                                    "X-Takeover": value})
        assert resp.status_code == 200, (value, resp.text)
    # A value that is not a takeover still refuses the second device.
    resp = client.post("/api/login",
                       headers={**auth(VIEWER[0], VIEWER[1]),
                                "X-Takeover": "yes"})
    assert resp.status_code == 409, resp.text


# ==== A28 — online_count counts distinct users ====

def test_users_online_count_counts_distinct_users(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    _ensure_user(client, admin_h, EDITOR, can_edit=True)
    now = datetime.utcnow()
    with main.SessionLocal() as db:
        # Other suites may leave live sessions behind; start from a clean
        # slate so the count below is exactly the sessions planted here.
        db.query(main.UserSession).delete(synchronize_session=False)
        db.commit()
    # Re-login: the wipe above removed the admin session too.
    admin_h = _login_headers(client, ADMIN)
    with main.SessionLocal() as db:
        # Two live sessions for the viewer, one for the editor.
        db.add(main.UserSession(id="v88-s1", username=VIEWER[0], last_seen=now))
        db.add(main.UserSession(id="v88-s2", username=VIEWER[0], last_seen=now))
        db.add(main.UserSession(id="v88-s3", username=EDITOR[0], last_seen=now))
        db.commit()
    resp = client.get("/api/users", headers=admin_h)
    assert resp.status_code == 200, resp.text
    rows = {r["username"]: r for r in resp.json()}
    # The admin's own login session is online too.
    assert rows[VIEWER[0]]["online_count"] == 3
    assert rows[EDITOR[0]]["online_count"] == 3
    assert rows[VIEWER[0]]["active_sessions"] == 2
    assert rows[EDITOR[0]]["active_sessions"] == 1


# ==== A26 — password change keeps the current session ====

def test_password_change_keeps_current_session(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    sid = viewer_h["X-Session-Id"]
    with main.SessionLocal() as db:
        db.add(main.UserSession(id="v88-other-device", username=VIEWER[0]))
        db.commit()
    resp = client.put("/api/password",
                      json={"old_password": VIEWER[1], "new_password": "new-viewer-pass"},
                      headers=viewer_h)
    assert resp.status_code == 200, resp.text
    with main.SessionLocal() as db:
        remaining = [s.id for s in db.query(main.UserSession).filter_by(
            username=VIEWER[0]).all()]
    assert sid in remaining
    assert "v88-other-device" not in remaining
    # The new password works for the next login (takeover: the kept
    # session is still active, so a plain second login is a 409).
    resp = client.post("/api/login",
                       headers={**auth(VIEWER[0], "new-viewer-pass"),
                                "X-Takeover": "true"})
    assert resp.status_code == 200, resp.text


def test_password_change_without_session_header_is_401_and_keeps_sessions(client):
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    sid = viewer_h["X-Session-Id"]
    resp = client.put("/api/password",
                      json={"old_password": VIEWER[1], "new_password": "new-viewer-pass"},
                      headers=auth(VIEWER[0], VIEWER[1]))
    assert resp.status_code == 401, resp.text
    with main.SessionLocal() as db:
        remaining = [s.id for s in db.query(main.UserSession).filter_by(
            username=VIEWER[0]).all()]
    assert sid in remaining  # nothing was deleted


# ==== A36 follow-up — server-tables backup/restore accepts float qty ====

def test_backup_restore_round_trips_float_request_qty(client):
    """A float request qty (2.5) exports as 2.0/2.5 and restores cleanly.

    Regression: after the qty column became Float, the restore validator
    still required isinstance(int) and rejected every backup that held a
    request (its exported qty is a float).
    """
    admin_h = _login_headers(client, ADMIN)
    _ensure_user(client, admin_h, VIEWER, can_edit=False)
    viewer_h = _login_headers(client, VIEWER)
    _seed_parts([_part("v88-req", "V88-REQ", qty=10)])
    rid = _file_request(client, VIEWER, viewer_h, "v88-req", qty=2.5)
    saved = client.get("/api/backup/server-tables", headers=admin_h).json()
    row = next(x for x in saved["stock_requests"] if x["id"] == rid)
    assert row["qty"] == 2.5
    with main.SessionLocal() as db:
        db.query(main.StockRequest).filter(main.StockRequest.id == rid).delete(
            synchronize_session=False)
        db.commit()
    # An old-style backup row with an int qty must restore too.
    old_row = dict(row)
    old_row["id"] = rid + 1000
    old_row["qty"] = 3
    saved["stock_requests"].append(old_row)
    resp = client.put("/api/backup/server-tables", headers=admin_h,
                      json={"tables": saved})
    assert resp.status_code == 200, resp.text
    assert resp.json()["restored"]["stock_requests"] >= 2
    with main.SessionLocal() as db:
        restored = db.query(main.StockRequest).filter_by(id=rid).one()
        assert restored.qty == 2.5
        assert db.query(main.StockRequest).filter_by(id=rid + 1000).one().qty == 3


# ==== C-M4 — leaf BOM row may not use its own/ancestor stock code ====

def _pbs_fixture(base):
    """Root R --assembly node-1--> sub S --assembly node-2--> child C."""
    base["projects"] = list(base.get("projects") or []) + [
        {"id": "bom88-root", "name": "ریشه آزمون BOM-88"},
        {"id": "bom88-sub", "name": "زیرشاخه آزمون BOM-88",
         "pbsParent": {"type": "node", "id": "bom88-node-1"}},
        {"id": "bom88-child", "name": "زیرشاخه فرزند آزمون BOM-88",
         "pbsParent": {"type": "node", "id": "bom88-node-2"}},
    ]
    base["prjItems"] = list(base.get("prjItems") or []) + [
        {"id": "bom88-node-1", "prjId": "bom88-root", "name": "مجموعه",
         "qty": 1, "parentId": None, "kind": "assembly"},
        {"id": "bom88-node-2", "prjId": "bom88-sub", "name": "زیرمجموعه",
         "qty": 1, "parentId": None, "kind": "assembly"},
    ]
    base["parts"] = list(base.get("parts") or []) + [
        _part("bom88-part-free", "BOM88-FREE-1"),
    ]
    return base


def _plant_link(part_id, sub_id):
    """Link a part as a sub-branch's stock code straight into stored state."""
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") != part_id]
        part = _part(part_id, "BOM88-" + part_id.upper())
        part["projectRef"] = "prj:" + sub_id
        data["parts"].append(part)
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()


def _add_leaf_row(base, row_id, prj_id, part_id):
    base["prjItems"] = list(base.get("prjItems") or []) + [
        {"id": row_id, "prjId": prj_id, "partId": part_id, "qty": 1, "note": ""},
    ]
    return base


def test_rejects_leaf_row_with_own_branch_stock_code(client):
    headers = _login_headers(client, ADMIN)
    edit = _edit_headers(client, headers)
    base = _pbs_fixture(client.get("/api/state", headers=headers).json())
    save = client.put("/api/state", json=base, headers=edit)
    assert save.status_code == 200, save.text
    _plant_link("bom88-part-sub", "bom88-sub")
    edit = _edit_headers(client, headers)
    payload = _add_leaf_row(
        client.get("/api/state", headers=headers).json(),
        "bom88-leaf-new", "bom88-sub", "bom88-part-sub")
    resp = client.put("/api/state", json=payload, headers=edit)
    assert resp.status_code == 400, resp.text
    stored = client.get("/api/state", headers=headers).json()
    assert not any(r.get("id") == "bom88-leaf-new"
                   for r in stored.get("prjItems") or [])


def test_rejects_leaf_row_with_ancestor_branch_stock_code(client):
    headers = _login_headers(client, ADMIN)
    edit = _edit_headers(client, headers)
    base = _pbs_fixture(client.get("/api/state", headers=headers).json())
    save = client.put("/api/state", json=base, headers=edit)
    assert save.status_code == 200, save.text
    _plant_link("bom88-part-root", "bom88-root")
    edit = _edit_headers(client, headers)
    payload = _add_leaf_row(
        client.get("/api/state", headers=headers).json(),
        "bom88-leaf-new", "bom88-child", "bom88-part-root")
    resp = client.put("/api/state", json=payload, headers=edit)
    assert resp.status_code == 400, resp.text


def test_allows_leaf_row_with_unrelated_part(client):
    headers = _login_headers(client, ADMIN)
    edit = _edit_headers(client, headers)
    base = _pbs_fixture(client.get("/api/state", headers=headers).json())
    save = client.put("/api/state", json=base, headers=edit)
    assert save.status_code == 200, save.text
    _plant_link("bom88-part-sub", "bom88-sub")
    edit = _edit_headers(client, headers)
    payload = _add_leaf_row(
        client.get("/api/state", headers=headers).json(),
        "bom88-leaf-new", "bom88-child", "bom88-part-free")
    resp = client.put("/api/state", json=payload, headers=edit)
    assert resp.status_code == 200, resp.text


def test_grandfathered_bad_leaf_row_still_saves(client):
    headers = _login_headers(client, ADMIN)
    edit = _edit_headers(client, headers)
    base = _pbs_fixture(client.get("/api/state", headers=headers).json())
    save = client.put("/api/state", json=base, headers=edit)
    assert save.status_code == 200, save.text
    _plant_link("bom88-part-sub", "bom88-sub")
    # Plant the bad leaf row straight into the stored state.
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["prjItems"] = list(data.get("prjItems") or []) + [
            {"id": "bom88-leaf-bad", "prjId": "bom88-sub",
             "partId": "bom88-part-sub", "qty": 1, "note": ""},
        ]
        row.data = json.dumps(data)
        db.commit()
    # An unrelated change on top of the planted bad row still saves.
    edit = _edit_headers(client, headers)
    payload = client.get("/api/state", headers=headers).json()
    for r in payload["prjItems"]:
        if r["id"] == "bom88-node-1":
            r["qty"] = 2
    resp = client.put("/api/state", json=payload, headers=edit)
    assert resp.status_code == 200, resp.text
