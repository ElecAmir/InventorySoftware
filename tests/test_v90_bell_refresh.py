"""v90 W6 regression tests: smooth periodic refresh of the reviewer bell.

The bug: reqCheckNew() polls GET /api/stock-requests/new every 4s and
returns early on empty rows WITHOUT reqFetch(), so when ANOTHER reviewer
fulfils/rejects a request, no new rows arrive, REQ.rows stays stale and
the floating bell keeps the old count until the desk reopens. The fix is
a ~30s async refresh (reqRefreshCount) that re-fetches the full pending
list and lets reqRenderFloat() reconcile the bell invisibly.

Static tests pin the refresh's shape in index.html; API tests pin the
server contract the refresh relies on: GET /api/stock-requests returns
only pending rows, so a fulfil/reject by reviewer A makes reviewer B's
next refresh see one fewer row — while the /new feed returns nothing
(the exact trigger of the old bug).

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened.
"""
import json
import os
import re

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
VIEWER = ("v90_viewer", "viewer123")       # preview-only, files requests
EDITOR = ("v90_editor", "editor123")       # second reviewer (B)
PART = {"id": "part-v90-bell", "name": "قطعه زنگوله v90",
        "stockCode": "V90-1", "qty": 40, "unit": "عدد", "value": "",
        "attrs": {}}

INDEX = os.path.join(os.path.dirname(__file__), "..",
                     "app", "frontend", "index.html")


@pytest.fixture(scope="module")
def html():
    with open(INDEX, encoding="utf-8", newline="") as f:
        return f.read().replace("\r", "")


def _fn_body(html, name):
    m = re.search(r"function %s\(\)\{" % re.escape(name), html)
    assert m, name + " not found in index.html"
    start = m.start()
    nxt = html.find("\nfunction ", start + 1)
    return html[start:(nxt if nxt != -1 else len(html))]


# ==== static: the refresh's shape ====

def test_refresh_is_async_xhr_with_short_timeout(html):
    body = _fn_body(html, "reqRefreshCount")
    assert "xhr.open('GET','/api/stock-requests',true)" in body, body
    assert "xhr.timeout=5000" in body, body
    assert "apiJSON(" not in body, "refresh must not use sync apiJSON"


def test_refresh_never_advances_last_seen_id_and_never_toasts(html):
    # lastSeenId belongs to the 4s feed: advancing it here would swallow
    # the chime/toast for a request filed between two refresh cycles.
    # A failed refresh keeps the last known count silently (no toast).
    body = _fn_body(html, "reqRefreshCount")
    assert "lastSeenId" not in body, body
    assert "toast(" not in body, body


def test_refresh_pauses_when_hidden_and_never_runs_locked(html):
    body = _fn_body(html, "reqRefreshCount")
    assert "if(document.hidden)return;" in body, body
    assert "_licLockMode==='locked'" in body, body
    listeners = re.findall(r"document\.addEventListener\('visibilitychange',"
                           r"function\(\)\{(.*?)\}\);", html, re.DOTALL)
    assert listeners, "visibilitychange listener missing"
    mine = [b for b in listeners if "reqStopRefresh()" in b]
    assert mine, "no visibilitychange listener pauses the refresh: %r" % (
        listeners,)
    assert "reqStartRefresh();reqRefreshCount();" in mine[0], mine[0]


def test_refresh_rides_the_polling_lifecycle(html):
    assert "refreshTimer:null" in html, "REQ.refreshTimer field missing"
    assert "refreshInFlight:false" in html, "REQ.refreshInFlight missing"
    assert "REQ.timer=setInterval(reqCheckNew,4000);" in html
    assert "REQ_REFRESH_MS=30000" in html
    assert "setInterval(reqRefreshCount,REQ_REFRESH_MS)" in html
    start = _fn_body(html, "reqStartPolling")
    assert "reqStartRefresh();" in start, start
    stop = _fn_body(html, "reqStopPolling")
    assert "reqStopRefresh();" in stop, stop


def test_new_request_path_intact(html):
    # The 30s refresh is purely for the count going DOWN; the 4s feed,
    # its chime and its toast for genuinely NEW requests must survive.
    body = _fn_body(html, "reqCheckNew")
    assert "reqChime();" in body, body
    # v3.5.0 Stage C: the toast label is kind-aware — a supply row rings
    # «درخواست تامین جدید», a deduction row «درخواست کسر جدید».
    assert "'درخواست تامین جدید'" in body, body
    assert "'درخواست کسر جدید'" in body, body
    assert "toast('🔔 '+label" in body, body
    assert "reqFetch();reqRenderFloat();" in body, body


# ==== API contract the refresh relies on ====

@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        snap = (row.data, row.version) if row else None
    names = (VIEWER[0], EDITOR[0])

    def clean():
        with main.SessionLocal() as db:
            db.query(main.Lock).delete(synchronize_session=False)
            db.query(main.StockRequest).filter(
                main.StockRequest.requester.in_(names)).delete(
                synchronize_session=False)
            db.query(main.UserSession).filter(
                main.UserSession.username.in_(names)).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username.in_(names)).delete(
                synchronize_session=False)
            time_row = db.query(main.ServerTime).filter(
                main.ServerTime.id == 1).first()
            if time_row is not None:
                time_row.clock_ok = True
            if snap is not None:
                row = db.query(main.AppState).filter(
                    main.AppState.id == 1).first()
                if row:
                    row.data, row.version = snap
            db.commit()

    clean()
    yield
    clean()


def _basic(creds):
    import base64
    token = base64.b64encode(
        ("%s:%s" % creds).encode()).decode()
    return {"Authorization": "Basic %s" % token}


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def _lock(c, headers):
    r = c.post("/api/lock/edit", headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Edit-Token": r.json()["token"]}


def _setup(client, admin_h):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [p for p in data.get("parts", [])
                         if p.get("id") != PART["id"]] + [dict(PART)]
        data.setdefault("projects", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    for creds, can_edit in ((VIEWER, False), (EDITOR, True)):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1],
                              "can_edit": can_edit})
        assert r.status_code in (200, 409), r.text


def _file(client, creds, headers, qty=2):
    r = client.post("/api/stock-requests", auth=creds, headers=headers,
                    json={"partId": PART["id"], "qty": qty, "projectId": "",
                          "note": "v90"})
    assert r.status_code == 200, r.text
    return r.json()["row"]["id"]


def _pending(client, headers):
    r = client.get("/api/stock-requests", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def test_fulfil_by_other_reviewer_shrinks_pending_list(client):
    """The refresh's input: after A fulfils, B's next full fetch sees
    one fewer pending row — while the /new feed (the old code's only
    trigger) returns nothing, which is exactly why the bell went stale."""
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    editor_h = _session(client, EDITOR)
    rid1 = _file(client, VIEWER, viewer_h)
    rid2 = _file(client, VIEWER, viewer_h)

    before = _pending(client, editor_h)
    assert {r["id"] for r in before} == {rid1, rid2}

    # B has now "seen" everything: the /new feed is empty from here on.
    new = client.get("/api/stock-requests/new?after=%d" % max(rid1, rid2),
                     headers=editor_h)
    assert new.status_code == 200 and new.json()["rows"] == []

    admin_lock = _lock(client, admin_h)
    ok = client.post("/api/stock-requests/%d/fulfill" % rid1,
                     auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text

    # No new rows for the feed — but the full list lost the fulfilled one.
    new = client.get("/api/stock-requests/new?after=%d" % max(rid1, rid2),
                     headers=editor_h)
    assert new.status_code == 200 and new.json()["rows"] == []
    after = _pending(client, editor_h)
    assert [r["id"] for r in after] == [rid2]


def test_reject_by_other_reviewer_shrinks_pending_list(client):
    admin_h = _session(client, ADMIN)
    _setup(client, admin_h)
    viewer_h = _session(client, VIEWER)
    editor_h = _session(client, EDITOR)
    rid1 = _file(client, VIEWER, viewer_h)
    rid2 = _file(client, VIEWER, viewer_h)
    assert len(_pending(client, editor_h)) == 2

    admin_lock = _lock(client, admin_h)
    ok = client.post("/api/stock-requests/%d/reject" % rid1,
                     auth=ADMIN, headers=admin_lock)
    assert ok.status_code == 200, ok.text
    assert [r["id"] for r in _pending(client, editor_h)] == [rid2]
