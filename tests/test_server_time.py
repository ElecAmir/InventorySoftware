import base64
import json
import struct
import urllib.error
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect as _sa_inspect

import main

# The one readable Persian sentence _friendly_time_error returns for a failed
# internet sync (app/main.py). Pinned here so a wording change fails loudly
# instead of silently drifting from what the settings tab shows.
FRIENDLY_TIME_ERROR = ("دسترسی به سرویس ساعت اینترنتی ممکن نشد؛ "
                       "اتصال اینترنت را بررسی کنید و دوباره تلاش کنید")


def auth(username="admin", password="admin123"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def login_headers(client, username="admin", password="admin123"):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter_by(username=username).delete()
        db.commit()
    r = client.post("/api/login", headers=auth(username, password))
    assert r.status_code == 200, r.text
    return {**auth(username, password), "X-Session-Id": r.json()["session_id"]}


def _reset_server_time_row():
    """Restore the whole ServerTime row: offset, source, clock gate,
    provider and clock source. A test that leaves the clock in admin-pc
    mode (or with the gate closed after a failed startup sync) used to
    leak into the next test, which reads the row at entry; restoring
    before AND after each test keeps every test order-independent."""
    # The fixture also runs before the first TestClient lifespan has
    # migrated the temp DB; there is no row to restore yet, and the
    # lifespan seeds the defaults (offset 0, system, gate open).
    if not _sa_inspect(main.engine).has_table("server_time"):
        return
    with main.SessionLocal() as db:
        main._save_time_state(db, 0.0, "system")
        main._save_provider(db, "ntp.time.ir")
        main._save_clock_source(db, "internet")
        db.query(main.UserSession).filter_by(username="admin").delete()
        db.query(main.UserSession).filter_by(username="tmpviewer").delete()
        db.commit()
    # _save_time_state re-opens the gate; keep it explicit for isolation.
    with main.SessionLocal() as db:
        row = db.query(main.ServerTime).filter_by(id=1).first()
        assert row is not None
        assert row.offset_seconds == 0.0
        assert row.source == "system"
        assert row.clock_ok is True
        assert row.provider == "ntp.time.ir"
        assert row.clock_source == "internet"
        assert main._is_clock_ok(db) is True


@pytest.fixture(autouse=True)
def _reset_clock():
    _reset_server_time_row()
    yield
    _reset_server_time_row()


class FakeResp:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode()

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_time_get_shape_visible_to_all_logged_in_users():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        body = client.get("/api/time", headers=admin).json()
        for key in ("now_utc", "now_tehran", "offset_seconds", "source", "synced_at", "last_error",
                    "provider", "providers", "clock_ok"):
            assert key in body, key
        assert body["clock_ok"] is True
        assert body["now_utc"].endswith("Z")
        assert isinstance(body["offset_seconds"], float)

        # A plain viewer may read the clock but not change it.
        with main.SessionLocal() as db:
            db.query(main.User).filter_by(username="tmpviewer").delete()
            db.commit()
        assert client.post("/api/users", json={"username": "tmpviewer", "password": "x1y2z3a4"},
                           headers=admin).status_code == 200
        viewer = login_headers(client, "tmpviewer", "x1y2z3a4")
        assert client.get("/api/time", headers=viewer).status_code == 200
        assert client.post("/api/time", json={"action": "sync"}, headers=viewer).status_code == 403
        assert client.post("/api/time", json={"action": "manual", "tehran": "2026-10-15T20:35"},
                           headers=viewer).status_code == 403
        with main.SessionLocal() as db:
            db.query(main.User).filter_by(username="tmpviewer").delete()
            db.commit()


def test_manual_set_applies_offset_persists_and_stamps_logs():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        target = datetime.utcnow() + timedelta(hours=1) + main.TEHRAN_OFFSET
        r = client.post("/api/time", json={"action": "manual", "tehran": target.strftime("%Y-%m-%dT%H:%M")},
                        headers=admin)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["source"] == "manual"
        assert abs(body["offset_seconds"] - 3600) < 120

        with main.SessionLocal() as db:
            row = db.query(main.ServerTime).filter_by(id=1).first()
            assert row is not None and row.source == "manual"
            assert abs(row.offset_seconds - 3600) < 120
            # New history rows use the effective server time, proving the
            # setting actually takes effect in the software.
            main.log_action(db, "admin", "test_clock")
            stamped = db.query(main.Log).filter_by(action_type="test_clock").order_by(main.Log.id.desc()).first()
            assert stamped is not None
            assert abs((stamped.timestamp - datetime.utcnow()).total_seconds() - 3600) < 120


def test_manual_rejects_bad_input():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        assert client.post("/api/time", json={"action": "manual", "tehran": "not-a-date"},
                           headers=admin).status_code == 400
        assert client.post("/api/time", json={"action": "manual", "tehran": "1999-01-01T00:00"},
                           headers=admin).status_code == 400
        assert client.post("/api/time", json={"action": "manual", "tehran": "2026-13-45T99:99"},
                           headers=admin).status_code == 400
        assert client.post("/api/time", json={"action": "nonsense"}, headers=admin).status_code == 400


def _ntp_reply(moment_utc):
    pkt = bytearray(48)
    stamp = int((moment_utc - datetime(1970, 1, 1)).total_seconds()) + main.NTP_EPOCH_OFFSET
    struct.pack_into("!I", pkt, 40, stamp)
    return bytes(pkt)


def _run_fake_ntp_server(reply):
    import socket as _socket
    import threading as _threading
    srv = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.settimeout(5)

    def serve():
        try:
            _data, addr = srv.recvfrom(48)
            srv.sendto(reply, addr)
        except Exception:
            pass
        finally:
            srv.close()

    _threading.Thread(target=serve, daemon=True).start()
    return port


def test_ntp_client_reads_local_fake_server():
    # Proves the NTP client logic with real UDP but no internet: a fake
    # server on loopback answers with a canned transmit timestamp.
    moment = datetime(2026, 10, 15, 17, 4, 32)
    port = _run_fake_ntp_server(_ntp_reply(moment))
    assert main.fetch_ntp_utc("127.0.0.1", timeout=4, port=port) == moment


def test_ntp_unreachable_fails_fast():
    import time as _time
    start = _time.monotonic()
    with pytest.raises(Exception):
        main.fetch_ntp_utc("127.0.0.1", timeout=1, port=9)  # nothing answers here
    assert _time.monotonic() - start < 3


def test_sync_prefers_ntp_and_names_provider(monkeypatch):
    monkeypatch.setattr(main, "fetch_ntp_utc", lambda host, timeout=4: datetime.utcnow())

    def no_http(req, timeout=None):
        raise AssertionError("HTTP must not be used while NTP answers")

    monkeypatch.setattr(main.urllib.request, "urlopen", no_http)
    with TestClient(main.app) as client:
        admin = login_headers(client)
        r = client.post("/api/time", json={"action": "sync"}, headers=admin)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["source"] == "ntp.time.ir"
        assert body["last_error"] == ""


def test_sync_falls_back_to_http_when_ntp_blocked(monkeypatch):
    def ntp_down(host, timeout=4):
        raise OSError("UDP blocked (simulated)")

    monkeypatch.setattr(main, "fetch_ntp_utc", ntp_down)
    seen = []

    def fake_open(req, timeout=None):
        seen.append((req.full_url, timeout))
        tehran = (datetime.utcnow() + main.TEHRAN_OFFSET).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-1]
        return FakeResp({"dateTime": tehran})

    monkeypatch.setattr(main.urllib.request, "urlopen", fake_open)
    with TestClient(main.app) as client:
        admin = login_headers(client)
        with main.SessionLocal() as db:
            main._save_time_state(db, 0.0, "system")
            db.query(main.ServerTime).filter_by(id=1).update({"last_error": "old failure"})
            db.commit()
        r = client.post("/api/time", json={"action": "sync"}, headers=admin)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["source"] == "timeapi.io"
        assert body["last_error"] == ""
        # First HTTP source answers, with the 5s budget.
        assert [u for u, _ in seen] == [main.TIME_HTTP_SOURCES[0]]
        assert seen[0][1] == main.TIME_FETCH_TIMEOUT


def test_sync_with_chosen_provider_saves_preference(monkeypatch):
    def ntp_down(host, timeout=4):
        raise OSError("UDP blocked (simulated)")

    def fake_open(req, timeout=None):
        tehran = (datetime.utcnow() + main.TEHRAN_OFFSET).strftime("%Y-%m-%dT%H:%M:%S")
        return FakeResp({"dateTime": tehran})

    monkeypatch.setattr(main, "fetch_ntp_utc", ntp_down)
    monkeypatch.setattr(main.urllib.request, "urlopen", fake_open)
    with TestClient(main.app) as client:
        admin = login_headers(client)
        r = client.post("/api/time", json={"action": "sync", "provider": "timeapi.io"}, headers=admin)
        assert r.status_code == 200, r.text
        assert r.json()["source"] == "timeapi.io"
        with main.SessionLocal() as db:
            assert db.query(main.ServerTime).filter_by(id=1).first().provider == "timeapi.io"
            assert main._get_saved_provider(db) == "timeapi.io"
        # The choice is offered back to the settings tab for preselection.
        assert client.get("/api/time", headers=admin).json()["provider"] == "timeapi.io"


def test_sync_rejects_unknown_provider():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        assert client.post("/api/time", json={"action": "sync", "provider": "nope"},
                           headers=admin).status_code == 400


def test_startup_path_uses_saved_provider(monkeypatch):
    # What lifespan does at boot: sync with the stored preference first.
    def ntp_down(host, timeout=4):
        raise OSError("UDP blocked (simulated)")

    def fake_open(req, timeout=None):
        tehran = (datetime.utcnow() + main.TEHRAN_OFFSET).strftime("%Y-%m-%dT%H:%M:%S")
        return FakeResp({"dateTime": tehran})

    monkeypatch.setattr(main, "fetch_ntp_utc", ntp_down)
    monkeypatch.setattr(main.urllib.request, "urlopen", fake_open)
    with main.SessionLocal() as db:
        main._save_provider(db, "timeapi.io")
        ok, _msg = main.sync_time_from_internet(db, prefer=main._get_saved_provider(db))
        assert ok is True
        assert db.query(main.ServerTime).filter_by(id=1).first().source == "timeapi.io"


def test_fetch_tries_preferred_provider_first(monkeypatch):
    calls = []

    def ntp_ok(host, timeout=4):
        calls.append(("ntp", host))
        return datetime(2026, 10, 15, 17, 4, 32)

    def http_must_not_run(url, timeout=5):
        raise AssertionError("HTTP must not be used while preferred NTP answers")

    monkeypatch.setattr(main, "fetch_ntp_utc", ntp_ok)
    monkeypatch.setattr(main, "fetch_http_utc", http_must_not_run)
    got, provider = main.fetch_internet_utc(prefer="ntp.time.ir")
    assert (got, provider) == (datetime(2026, 10, 15, 17, 4, 32), "ntp.time.ir")
    assert calls == [("ntp", "ntp.time.ir")]


def test_provider_column_migrated():
    import sqlite3
    db = sqlite3.connect(main.DB_PATH)
    try:
        cols = {row[1] for row in db.execute("PRAGMA table_info(server_time)")}
    finally:
        db.close()
    assert "provider" in cols


def test_sync_failure_keeps_old_offset_and_reports(monkeypatch):
    def ntp_down(host, timeout=4):
        raise OSError("UDP blocked (simulated)")

    def http_down(req, timeout=None):
        raise urllib.error.URLError("offline-simulated")

    monkeypatch.setattr(main, "fetch_ntp_utc", ntp_down)
    monkeypatch.setattr(main.urllib.request, "urlopen", http_down)
    with TestClient(main.app) as client:
        admin = login_headers(client)
        with main.SessionLocal() as db:
            main._save_time_state(db, 123.0, "manual")
        r = client.post("/api/time", json={"action": "sync"}, headers=admin)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is False
        # The helper itself must produce exactly this sentence.
        assert main._friendly_time_error(RuntimeError("boom")) == FRIENDLY_TIME_ERROR
        assert body["message"] == FRIENDLY_TIME_ERROR
        # The previous offset stays in effect; the reason is stored for display.
        assert body["offset_seconds"] == 123.0
        assert body["last_error"] == FRIENDLY_TIME_ERROR
        with main.SessionLocal() as db:
            row = db.query(main.ServerTime).filter_by(id=1).first()
            assert row.offset_seconds == 123.0
            assert row.last_error == FRIENDLY_TIME_ERROR


def test_fetch_internet_tries_ntp_then_http(monkeypatch):
    calls = []

    def ntp_down(host, timeout=4):
        calls.append(("ntp", host))
        raise OSError("udp down")

    def http_ok(url, timeout=5):
        calls.append(("http", url))
        return datetime(2026, 10, 15, 17, 4, 32)

    def http_down(url, timeout=5):
        raise urllib.error.URLError("all sources down")

    monkeypatch.setattr(main, "fetch_ntp_utc", ntp_down)
    monkeypatch.setattr(main, "fetch_http_utc", http_ok)
    got, provider = main.fetch_internet_utc()
    assert got == datetime(2026, 10, 15, 17, 4, 32) and provider == "timeapi.io"
    assert calls == [("ntp", "ntp.time.ir"), ("http", main.TIME_HTTP_SOURCES[0])]

    monkeypatch.setattr(main, "fetch_http_utc", http_down)
    with pytest.raises(RuntimeError):
        main.fetch_internet_utc()


def test_http_fetch_parses_fractions(monkeypatch):
    def fake_open(req, timeout=None):
        return FakeResp({"dateTime": "2026-10-15T20:34:32.9310492"})

    monkeypatch.setattr(main.urllib.request, "urlopen", fake_open)
    # Tehran wall clock minus 3:30, 7-digit fractions tolerated.
    assert main.fetch_http_utc(main.TIME_HTTP_SOURCES[0]) == datetime(2026, 10, 15, 17, 4, 32)


def _close_gate():
    with main.SessionLocal() as db:
        row = db.query(main.ServerTime).filter_by(id=1).first()
        assert row is not None
        row.clock_ok = False
        db.commit()
        assert main._is_clock_ok(db) is False


def test_clock_gate_blocks_writes_until_admin_sets_time():
    with TestClient(main.app) as client:
        admin = login_headers(client)
        assert client.get("/api/time", headers=admin).json()["clock_ok"] is True
        _close_gate()  # what a failed startup sync does (offline machine)

        # Reads, login and the clock endpoints themselves keep working.
        assert client.get("/api/time", headers=admin).json()["clock_ok"] is False
        assert client.get("/api/state", headers=admin).status_code == 200

        # Every data-changing route is rejected with 423 + Persian guidance.
        assert client.post("/api/lock/edit", headers=admin).status_code == 423
        assert client.put("/api/state", json={}, headers=admin).status_code == 423
        assert client.post("/api/users", json={"username": "g1", "password": "x1y2z3a4"},
                           headers=admin).status_code == 423
        assert client.put("/api/password",
                          json={"old_password": "admin123", "new_password": "admin123"},
                          headers=admin).status_code == 423
        assert "ساعت" in client.post("/api/lock/edit", headers=admin).json()["detail"]

        # Nothing was written through the gate: no lock row leaked.
        with main.SessionLocal() as db:
            assert db.query(main.Lock).filter_by(resource="edit").first() is None

        # The remedy: the admin sets a Shamsi-correct clock manually.
        r = client.post("/api/time", json={"action": "manual", "tehran": "2026-10-15T20:35"},
                        headers=admin)
        assert r.status_code == 200, r.text
        assert r.json()["clock_ok"] is True

        # Gate open again: lock + users work.
        assert client.post("/api/lock/edit", headers=admin).status_code == 200
        try:
            assert client.post("/api/users", json={"username": "g1", "password": "x1y2z3a4"},
                               headers=admin).status_code == 200
        finally:
            with main.SessionLocal() as db:
                db.query(main.User).filter_by(username="g1").delete()
                db.query(main.Lock).filter_by(resource="edit").delete()
                db.commit()


def test_failed_sync_closes_gate_only_at_startup(monkeypatch):
    def ntp_down(host, timeout=4):
        raise OSError("UDP blocked (simulated)")

    def http_down(req, timeout=None):
        raise urllib.error.URLError("offline-simulated")

    monkeypatch.setattr(main, "fetch_ntp_utc", ntp_down)
    monkeypatch.setattr(main.urllib.request, "urlopen", http_down)
    with main.SessionLocal() as db:
        # A failed manual re-sync must not lock out a confirmed system.
        ok, _msg = main.sync_time_from_internet(db)
        assert ok is False
        assert main._is_clock_ok(db) is True
        # ...but the same failure at startup (server.bat, offline) closes it.
        ok, _msg = main.sync_time_from_internet(db, mark_unconfirmed=True)
        assert ok is False
        assert main._is_clock_ok(db) is False
        assert db.query(main.ServerTime).filter_by(id=1).first().last_error != ""


def test_admin_pc_clock_mode(client=None):
    from fastapi.testclient import TestClient
    import main as m
    with TestClient(main.app) as c:
        admin = login_headers(c)
        assert m.AUTO_SYNC_INTERVAL == 3 * 3600
        before = c.get("/api/time", headers=admin).json()
        assert before.get("clock_source") == "internet"
        # Enable admin-PC clock with a timestamp 30 seconds in the future
        from datetime import datetime, timedelta, timezone
        future = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
        r = c.post("/api/time", json={"action": "admin-pc", "utc": future}, headers=admin)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["clock_source"] == "admin-pc"
        assert body["source"] == "admin-pc"
        assert 25 <= body["offset_seconds"] <= 40, body["offset_seconds"]
        assert body["clock_ok"] is True
        # Bad payload rejected
        r2 = c.post("/api/time", json={"action": "admin-pc", "utc": "not-a-date"}, headers=admin)
        assert r2.status_code == 400
        # Back to internet mode (no network in test env -> ok False but source resets)
        r3 = c.post("/api/time", json={"action": "internet"}, headers=admin)
        assert r3.status_code == 200, r3.text
        assert r3.json()["clock_source"] == "internet"
    # reset to a clean confirmed state for other tests
    with main.SessionLocal() as db:
        main._save_clock_source(db, "internet")

def test_admin_pc_forbidden_for_viewer():
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        admin = login_headers(c)
        with main.SessionLocal() as db:
            db.query(main.User).filter_by(username="tmpviewer").delete()
            db.commit()
        assert c.post("/api/users", json={"username": "tmpviewer", "password": "x1y2z3a4"}, headers=admin).status_code == 200
        viewer = login_headers(c, "tmpviewer", "x1y2z3a4")
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        assert c.post("/api/time", json={"action": "admin-pc", "utc": now}, headers=viewer).status_code == 403
        assert c.post("/api/time", json={"action": "internet"}, headers=viewer).status_code == 403
        with main.SessionLocal() as db:
            db.query(main.User).filter_by(username="tmpviewer").delete()
            db.commit()
