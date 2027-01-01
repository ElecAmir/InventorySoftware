"""v3.8.12: stock-in date cap, purchase-order code, calendar and refresh.

The stock-in form no longer asks for a price; instead it records a
free-text purchase-order code (duplicates allowed) on the warehouse-log
row. A future buy date is refused by the form and by the API.
"""

import base64
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

INDEX = Path(__file__).resolve().parents[1] / "app" / "frontend" / "index.html"


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def clean_state():
    with TestClient(main.app):
        pass  # lifespan migrates/seeds the throwaway test database
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        db.commit()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        saved = (row.data, row.version)
        cols = [c.name for c in main.WarehouseLog.__table__.columns]
        saved_logs = [{c: getattr(r, c) for c in cols}
                      for r in db.query(main.WarehouseLog).all()]
    yield
    main._LOG_CACHE = dict(main._LOG_CACHE_EMPTY)
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.Lock).filter_by(resource="edit").delete()
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        row.data, row.version = saved
        db.query(main.WarehouseLog).delete()
        for values in saved_logs:
            db.add(main.WarehouseLog(**values))
        db.commit()


def login(client):
    response = client.post("/api/login", headers=auth())
    assert response.status_code == 200, response.text
    return {**auth(), "X-Session-Id": response.json()["session_id"]}


def put_stock_in(client, headers, parts, log_row):
    state = client.get("/api/state", headers=headers)
    lock = client.post("/api/lock/edit", headers=headers)
    assert lock.status_code == 200, lock.text
    edit = dict(headers)
    edit["X-State-Version"] = state.headers["X-State-Version"]
    edit["X-Edit-Token"] = lock.json()["token"]
    payload = state.json()
    payload["parts"] = parts
    payload["logsAppend"] = [log_row]
    return client.put("/api/state", json=payload, headers=edit)


def part(pid, qty, buy_date=""):
    return {"id": pid, "name": "قطعه " + pid, "qty": qty,
            "buyDate": buy_date, "price": 1234}


def log_row(pid, buy_date, code="PO-3812"):
    row = {"id": "log-" + pid + "-" + code, "ts": "2026-01-01T09:00:00.000Z",
           "user": "admin", "action": "in", "partId": pid,
           "partName": "قطعه " + pid, "qty": 5, "source": "فروشگاه",
           "purchaseOrderCode": code}
    if buy_date is not None:
        row["buyDate"] = buy_date
    return row


def test_future_stock_in_date_rejected_by_api(clean_state):
    today = main.server_now().date()
    future = (today + timedelta(days=30)).isoformat()
    with TestClient(main.app) as client:
        headers = login(client)
        response = put_stock_in(client, headers,
                                [part("p3812a", 5, future)],
                                log_row("p3812a", future))
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "تاریخ خرید نمی‌تواند در آینده باشد"
        found = client.get("/api/logs", params={"q": "PO-3812"},
                           headers=headers).json()
        assert found["total"] == 0


def test_future_stock_in_rejected_for_old_client_without_log_date(clean_state):
    today = (main.server_now() + main.TEHRAN_OFFSET).date()
    future = (today + timedelta(days=1)).isoformat()
    with TestClient(main.app) as client:
        headers = login(client)
        # Seed the part at qty 0 with no date, then an old client stocks
        # in: qty rises and buyDate moves into the future, log has no date.
        seed = put_stock_in(client, headers, [part("p3812b", 0)],
                            {"id": "seed-3812", "ts": "2026-01-01T09:00:00.000Z",
                             "user": "admin", "action": "edit",
                             "partId": "p3812b", "partName": "قطعه p3812b"})
        assert seed.status_code == 200, seed.text
        response = put_stock_in(client, headers,
                                [part("p3812b", 5, future)],
                                log_row("p3812b", None))
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "تاریخ خرید نمی‌تواند در آینده باشد"


def test_today_allowed_and_po_code_reused_across_parts(clean_state):
    today = (main.server_now() + main.TEHRAN_OFFSET).date().isoformat()
    with TestClient(main.app) as client:
        headers = login(client)
        first = put_stock_in(client, headers,
                             [part("p3812c", 5, today), part("p3812d", 0)],
                             log_row("p3812c", today))
        assert first.status_code == 200, first.text
        second = put_stock_in(client, headers,
                              [part("p3812c", 5, today), part("p3812d", 5, today)],
                              log_row("p3812d", today))
        assert second.status_code == 200, second.text

        found = client.get("/api/logs", params={"q": "PO-3812"},
                           headers=headers).json()
        assert found["total"] == 2
        assert {r["partId"] for r in found["rows"]} == {"p3812c", "p3812d"}
        assert all(r["purchaseOrderCode"] == "PO-3812" for r in found["rows"])
        assert all(r["buyDate"] == today for r in found["rows"])
        # The stored unit price is untouched by stock-in.
        state = client.get("/api/state", headers=headers).json()
        assert all(p["price"] == 1234 for p in state["parts"])


def test_stock_in_form_source():
    src = INDEX.read_text(encoding="utf-8")
    start = src.index("function openStockIn(id){")
    form = src[start:src.index("function openStockOut(id){", start)]
    assert "کد سفارش خرید" in form
    assert "maxToday:true" in form
    assert "{key:'price',label:'قیمت واحد (اختیاری)'" in form  # v3.8.42: unit price recorded
    assert "save(savedOk=>" in form


def test_calendar_arrows_and_in_place_render_source():
    src = INDEX.read_text(encoding="utf-8")
    assert 'onclick="jcalStep(-1)" title="ماه قبل">▶</button>' in src
    assert 'onclick="jcalStep(1)" title="ماه بعد"' in src and '>◀</button>' in src
    assert 'onclick="purCalStep(-1)" title="ماه قبل">▶</button>' in src
    assert 'onclick="purCalStep(1)" title="ماه بعد">◀</button>' in src
    # Month stepping reuses the open popup node in both calendars.
    assert src.count("var reuse=!!(old&&old.getAttribute('data-jcal')") == 2
