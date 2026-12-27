"""The warehouse log is served page by page instead of travelling with the
state payload. These tests pin the API contract, the Persian search
normalization, and the "a save never wipes the log" guarantee.
"""

import base64

import pytest
from fastapi.testclient import TestClient

import main


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def clean_state():
    """Snapshot/restore the shared database around a test.

    The log snapshot cache is keyed by the state version and this fixture
    rewinds that version, so the cache is dropped as well — otherwise the next
    test could read the previous test's rows from a same-numbered version.
    """
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        db.commit()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        saved = (row.data, row.version)
    yield
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        row.data, row.version = saved
        db.commit()


def login(client):
    response = client.post("/api/login", headers=auth())
    assert response.status_code == 200, response.text
    return {**auth(), "X-Session-Id": response.json()["session_id"]}


def edit_headers(client, headers):
    state = client.get("/api/state", headers=headers)
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    result = dict(headers)
    result["X-State-Version"] = state.headers["X-State-Version"]
    result["X-Edit-Token"] = lock.json()["token"]
    return result


def put_state(client, headers, **extra):
    edit = edit_headers(client, headers)
    payload = client.get("/api/state", headers=headers).json()
    payload.update(extra)
    response = client.put("/api/state", json=payload, headers=edit)
    assert response.status_code == 200, response.text
    return response


ROWS = [
    {"id": "a1", "ts": "2026-01-01T09:00:00.000Z", "user": "admin",
     "action": "in", "partId": "p1", "partName": "مقاومت ۱۰ کیلو", "qty": 5,
     "source": "فروشگاه تهران", "details": "کد انبار: R-10K"},
    {"id": "a2", "ts": "2026-01-02T09:00:00.000Z", "user": "ali",
     "action": "out", "partId": "p1", "partName": "مقاومت ۱۰ کیلو", "qty": 2,
     "project": "پروژه آلفا"},
    {"id": "a3", "ts": "2026-01-03T09:00:00.000Z", "user": "admin",
     "action": "edit", "partId": None, "partName": "پالت چوبی",
     "details": "نام: پالت ← پالت چوبی"},
]


def test_state_download_has_no_logs(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)
        state = client.get("/api/state", headers=headers).json()
        assert "logs" not in state
        assert state["parts"] is not None


def test_logs_are_paged_newest_first(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)

        first = client.get("/api/logs?page=1&per_page=2", headers=headers).json()
        assert first["total"] == 3
        assert first["pages"] == 2
        assert [row["id"] for row in first["rows"]] == ["a3", "a2"]
        assert first["counts"] == {"all": 3, "in": 1, "out": 1, "edit": 1}
        assert first["last_ts"] == "2026-01-03T09:00:00.000Z"

        second = client.get("/api/logs?page=2&per_page=2", headers=headers).json()
        assert [row["id"] for row in second["rows"]] == ["a1"]

        whole = client.get("/api/logs?per_page=0", headers=headers).json()
        assert whole["all"] is True and whole["pages"] == 1
        assert [row["id"] for row in whole["rows"]] == ["a3", "a2", "a1"]


def test_logs_filter_and_persian_search(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)

        out = client.get("/api/logs?action=out", headers=headers).json()
        assert [row["id"] for row in out["rows"]] == ["a2"]

        # Arabic yeh/kaf must match the Persian letters stored in the rows.
        found = client.get("/api/logs", params={"q": "مقاومت"}, headers=headers).json()
        assert [row["id"] for row in found["rows"]] == ["a2", "a1"]
        found = client.get("/api/logs", params={"q": "پروژه"}, headers=headers).json()
        assert [row["id"] for row in found["rows"]] == ["a2"]
        negated = client.get("/api/logs", params={"q": "مقاومت -پروژه"}, headers=headers).json()
        assert [row["id"] for row in negated["rows"]] == ["a1"]

        by_part = client.get("/api/logs", params={"part_id": "p1"}, headers=headers).json()
        assert [row["id"] for row in by_part["rows"]] == ["a2", "a1"]

        sorted_by_qty = client.get("/api/logs", params={"sort": "qty", "dir": "asc"},
                                   headers=headers).json()
        # Rows without a quantity sink to the bottom, like the grid.
        assert [row["id"] for row in sorted_by_qty["rows"]] == ["a2", "a1", "a3"]


def test_append_keeps_old_rows_and_plain_save_keeps_everything(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)

        new_row = {"id": "a4", "ts": "2026-01-04T09:00:00.000Z", "user": "admin",
                   "action": "in", "partName": "خازن", "qty": 1}
        put_state(client, headers, logsAppend=[new_row])

        # A save that says nothing about logs must not wipe them.
        put_state(client, headers)

        page = client.get("/api/logs?per_page=0", headers=headers).json()
        assert [row["id"] for row in page["rows"]] == ["a4", "a3", "a2", "a1"]


def test_logs_sort_by_time_both_directions(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)

        newest = client.get("/api/logs?sort=ts&dir=desc&per_page=2", headers=headers).json()
        assert [row["id"] for row in newest["rows"]] == ["a3", "a2"]
        oldest = client.get("/api/logs?sort=ts&dir=asc&per_page=2", headers=headers).json()
        assert [row["id"] for row in oldest["rows"]] == ["a1", "a2"]


def test_history_page_mode_can_show_everything(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        whole = client.get("/api/history?page=1&per_page=0", headers=headers).json()
        assert whole["all"] is True
        assert whole["pages"] == 1 and whole["page"] == 1
        assert whole["per_page"] == 0
        assert len(whole["rows"]) == whole["total"]
        # A normal page still works next to it.
        first = client.get("/api/history?page=1&per_page=5", headers=headers).json()
        assert first["all"] is False
        assert len(first["rows"]) <= 5


def test_legacy_empty_logs_does_not_wipe_history(clean_state):
    """An old cached client reads /api/state (no log) and saves an empty list."""
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)
        put_state(client, headers, logs=[])
        page = client.get("/api/logs?per_page=0", headers=headers).json()
        assert page["total"] == 3
        # v3.7.0: a plain list from an old client appends (deduped by id),
        # it can never wipe history; only admin logsReplace replaces.
        put_state(client, headers, logs=ROWS[:1])
        page = client.get("/api/logs?per_page=0&export=1", headers=headers).json()
        assert page["total"] == 3


def test_meta_summary(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)
        meta = client.get("/api/logs/meta", headers=headers).json()
        assert meta["total"] == 3
        assert meta["counts"]["all"] == 3
        assert meta["last_ts"] == "2026-01-03T09:00:00.000Z"
        assert "فروشگاه تهران" in meta["sources"]
        assert "پروژه آلفا" in meta["projects"]


def test_logs_require_login(clean_state):
    with TestClient(main.app) as client:
        assert client.get("/api/logs").status_code in (401, 403)
        assert client.get("/api/logs/meta").status_code in (401, 403)


def test_category_filter_matches_the_reported_kinds(clean_state):
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=ROWS)

        parts = client.get("/api/logs?kind=parts", headers=headers).json()
        assert [row["id"] for row in parts["rows"]] == ["a2", "a1"]
        assert parts["total"] == 2

        incoming = client.get("/api/logs?kind=part_in", headers=headers).json()
        assert [row["id"] for row in incoming["rows"]] == ["a1"]

        # A row whose family cannot be derived stays reachable from «همه».
        whole = client.get("/api/logs?per_page=0", headers=headers).json()
        assert [row["kind"] for row in whole["rows"]] == ["other", "part_out", "part_in"]

        meta = client.get("/api/logs/meta", headers=headers).json()
        assert meta["kinds"]["part_in"] == 1 and meta["kinds"]["part_out"] == 1


def test_project_chip_shows_one_project_only(clean_state):
    rows = [
        {"id": "p1", "ts": "2026-01-01T09:00:00.000Z", "user": "admin",
         "action": "bom", "actionType": "project_bom", "entityType": "projects",
         "entityId": "pr1", "partName": "پروژه یک", "details": "تغییر BOM — پروژه: پروژه یک"},
        {"id": "p2", "ts": "2026-01-02T09:00:00.000Z", "user": "admin",
         "action": "add", "actionType": "project_order_add", "entityType": "projects",
         "entityId": "pr2", "partName": "پروژه دو", "details": "سفارش جدید — پروژه: پروژه دو"},
    ]
    with TestClient(main.app) as client:
        headers = login(client)
        put_state(client, headers, logsReplace=rows)

        only = client.get("/api/logs?kind=project:pr1", headers=headers).json()
        assert [row["id"] for row in only["rows"]] == ["p1"]
        assert only["total"] == 1

        umbrella = client.get("/api/logs?kind=projects", headers=headers).json()
        assert umbrella["total"] == 2

        meta = client.get("/api/logs/meta", headers=headers).json()
        assert meta["project_kinds"] == {"pr1": 1, "pr2": 1}
        assert meta["kinds"]["project_order_add"] == 1
