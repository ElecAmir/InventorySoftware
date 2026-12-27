"""v89 desk-list visibility regression tests.

Only reviewers (admin / can_edit) see ALL pending stock requests on the
desk (GET /api/stock-requests) and in the bell feed
(GET /api/stock-requests/new). A preview-only user sees ONLY their own
requests from both endpoints — still HTTP 200, just a filtered list.

Users are named v89_amir (can_edit, reviewer) and v89_ali (preview-only)
to avoid colliding with other test files sharing the hermetic DB.

Runs against the hermetic DB from conftest.py; production inventory.db is
never opened.
"""
import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
AMIR = ("v89_amir", "amir1234")
ALI = ("v89_ali", "ali1234")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate(client):
    names = (AMIR[0], ALI[0])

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
    r = c.post("/api/login", auth=creds)
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _setup(client, admin_h):
    """Create the two users and seed pending requests from both of them.

    Returns the seeded ids as (ali_ids, amir_ids); one extra done row from
    Ali proves the pending-only filter still applies to preview users too.
    """
    for creds, can_edit in ((AMIR, True), (ALI, False)):
        r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                        json={"username": creds[0], "password": creds[1],
                              "can_edit": can_edit})
        assert r.status_code in (200, 409), r.text
    with main.SessionLocal() as db:
        # Exact-set assertions need a clean desk: other test files share
        # this hermetic DB and leave pending rows behind (same precedent
        # as test_deduct_requests.py, which deletes all rows before seeding).
        db.query(main.StockRequest).delete(synchronize_session=False)
        db.commit()
        ali_ids, amir_ids = [], []
        for i, (requester, bucket) in enumerate(
                ((ALI[0], ali_ids), (ALI[0], ali_ids), (AMIR[0], amir_ids))):
            row = main.StockRequest(
                part_id="part-v89", part_code="V89-1", part_name="مقاومت v89",
                unit="عدد", qty=1, project_id="", project_name="بدون پروژه هدف",
                note="v89-%d" % i, requester=requester,
                created_at=main.server_now(), status="pending")
            db.add(row)
            db.flush()
            bucket.append(row.id)
        db.add(main.StockRequest(
            part_id="part-v89", part_code="V89-1", part_name="مقاومت v89",
            unit="عدد", qty=1, project_id="", project_name="بدون پروژه هدف",
            note="v89-done", requester=ALI[0], created_at=main.server_now(),
            status="done", approved_by=ADMIN[0], approved_at=main.server_now()))
        db.commit()
    return ali_ids, amir_ids


def test_admin_sees_all_pending_requests(client):
    admin_h = _session(client, ADMIN)
    ali_ids, amir_ids = _setup(client, admin_h)
    r = client.get("/api/stock-requests", auth=ADMIN, headers=admin_h)
    assert r.status_code == 200, r.text
    got = {row["id"] for row in r.json()["rows"]}
    assert got == set(ali_ids) | set(amir_ids)
    assert r.json()["visible"] == 3


def test_editor_sees_all_pending_requests(client):
    admin_h = _session(client, ADMIN)
    ali_ids, amir_ids = _setup(client, admin_h)
    amir_h = _session(client, AMIR)
    r = client.get("/api/stock-requests", auth=AMIR, headers=amir_h)
    assert r.status_code == 200, r.text
    got = {row["id"] for row in r.json()["rows"]}
    assert got == set(ali_ids) | set(amir_ids)
    assert r.json()["visible"] == 3


def test_preview_sees_only_own_requests_on_desk(client):
    admin_h = _session(client, ADMIN)
    ali_ids, amir_ids = _setup(client, admin_h)
    ali_h = _session(client, ALI)
    r = client.get("/api/stock-requests", auth=ALI, headers=ali_h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert {row["id"] for row in body["rows"]} == set(ali_ids)
    assert body["visible"] == 2
    assert all(row["requester"] == ALI[0] for row in body["rows"])
    assert not any(row["id"] in amir_ids for row in body["rows"])


def test_preview_bell_feed_sees_only_own_requests(client):
    admin_h = _session(client, ADMIN)
    ali_ids, amir_ids = _setup(client, admin_h)
    ali_h = _session(client, ALI)
    amir_h = _session(client, AMIR)

    feed = client.get("/api/stock-requests/new?after=0", auth=ALI, headers=ali_h)
    assert feed.status_code == 200, feed.text
    assert [row["id"] for row in feed.json()["rows"]] == ali_ids
    assert feed.json()["maxId"] == max(ali_ids)

    # A reviewer still gets everybody's rows from the same feed.
    feed_all = client.get("/api/stock-requests/new?after=0", auth=AMIR,
                          headers=amir_h)
    assert feed_all.status_code == 200, feed_all.text
    assert {row["id"] for row in feed_all.json()["rows"]} == (
        set(ali_ids) | set(amir_ids))

    # after= filters within the preview user's own rows only.
    later = client.get("/api/stock-requests/new?after=%d" % ali_ids[0],
                       auth=ALI, headers=ali_h)
    assert [row["id"] for row in later.json()["rows"]] == ali_ids[1:]


def test_preview_with_no_requests_gets_empty_200(client):
    admin_h = _session(client, ADMIN)
    ali_ids, amir_ids = _setup(client, admin_h)
    # A second preview-only user who filed nothing: 200 with empty lists,
    # not a 403 — the desk is filtered, not forbidden.
    other = ("v89_other", "other1234")
    r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                    json={"username": other[0], "password": other[1],
                          "can_edit": False})
    assert r.status_code in (200, 409), r.text
    try:
        other_h = _session(client, other)
        desk = client.get("/api/stock-requests", auth=other, headers=other_h)
        assert desk.status_code == 200, desk.text
        assert desk.json()["rows"] == []
        feed = client.get("/api/stock-requests/new?after=0", auth=other,
                          headers=other_h)
        assert feed.status_code == 200, feed.text
        assert feed.json()["rows"] == []
    finally:
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter(
                main.UserSession.username == other[0]).delete(
                synchronize_session=False)
            db.query(main.User).filter(
                main.User.username == other[0]).delete(
                synchronize_session=False)
            db.commit()
