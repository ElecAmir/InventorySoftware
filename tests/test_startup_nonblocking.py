import base64
import threading
import time

from fastapi.testclient import TestClient

import main  # noqa: E402  (conftest.py puts app/ on sys.path)


def test_slow_clock_sync_does_not_delay_application_startup(monkeypatch):
    """A slow/unreachable time server must not hold `Waiting for application startup`.

    The lifespan used to call sync_time_from_internet() synchronously, so a
    network timeout (NTP 4s + two HTTP sources x 5s) kept uvicorn in startup
    for ~14s. The fix closes the write gate immediately and finishes the sync
    on a daemon thread.
    """
    monkeypatch.delenv("INVENTORY_NO_TIMESYNC", raising=False)
    entered = threading.Event()
    finished = threading.Event()

    def slow_sync(db, timeout=None, prefer=None, mark_unconfirmed=False):
        entered.set()
        time.sleep(2)
        finished.set()
        return True, "fake sync"

    monkeypatch.setattr(main, "sync_time_from_internet", slow_sync)

    started = time.monotonic()
    with TestClient(main.app) as client:
        elapsed = time.monotonic() - started
        assert elapsed < 1.0, "startup waited for the clock sync thread"
        # GET /api/version requires a session (M1): log in first, then probe
        # with the session headers. Login keeps working while the write gate
        # is closed, so this does not wait for the background sync either.
        with main.SessionLocal() as db:
            db.query(main.UserSession).filter_by(username="admin").delete()
            db.commit()
        token = base64.b64encode(b"admin:admin123").decode()
        r = client.post("/api/login", headers={"Authorization": f"Basic {token}"})
        assert r.status_code == 200, r.text
        headers = {"Authorization": f"Basic {token}",
                   "X-Session-Id": r.json()["session_id"]}
        assert client.get("/api/version", headers=headers).status_code == 200
        with main.SessionLocal() as db:
            row = db.query(main.ServerTime).filter_by(id=1).first()
            assert row is not None and row.clock_ok is False, \
                "write gate must be closed while the clock is unconfirmed"

    assert entered.wait(3), "background sync never started"
    assert finished.wait(3), "background sync did not finish"
