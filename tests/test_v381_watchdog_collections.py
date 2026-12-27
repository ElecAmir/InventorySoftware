# -*- coding: utf-8 -*-
"""v3.8.1 -- capped rotating log, port from config,
batches/reservations/aggOrders out of the state JSON blob."""
import importlib.util
import json
import os

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def test_health_endpoint_open_and_cheap(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_run_server_port_and_log_cap(tmp_path):
    run_server = _load("run_server", "tools/server/run_server.py")
    assert run_server.LOG_MAX_BYTES == 10 * 1024 * 1024
    assert run_server.LOG_BACKUP_COUNT == 5
    cfg = run_server.log_config()
    handler = cfg["handlers"]["file"]
    assert handler["class"].endswith("RotatingFileHandler")
    assert handler["maxBytes"] == run_server.LOG_MAX_BYTES
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "port.txt").write_text("8123\n", encoding="utf-8")
    assert run_server.configured_port(str(tmp_path)) == 8123
    (tmp_path / "app" / "port.txt").write_text("junk", encoding="utf-8")
    assert run_server.configured_port(str(tmp_path)) == 8000


def test_collections_move_out_of_blob(client):
    r = client.post("/api/login", auth=ADMIN, headers={"X-Takeover": "true"})
    headers = {"X-Session-Id": r.json()["session_id"]}
    state = client.get("/api/state", auth=ADMIN, headers=headers)
    lock = client.post("/api/lock/edit", auth=ADMIN, headers=headers)
    edit = {**headers, "X-State-Version": state.headers["X-State-Version"],
            "X-Edit-Token": lock.json()["token"]}
    body = state.json()
    body["projects"] = list(body.get("projects") or []) + [
        {"id": "prj1", "name": "پروژه تست"}]
    body["parts"] = list(body.get("parts") or []) + [
        {"id": "x", "name": "قطعه تست", "stockCode": "X-1", "qty": 10}]
    body["batches"] = [{"id": "b1", "code": "B1", "status": "wait",
                        "prjId": "prj1", "qty": 1,
                        "items": [], "logs": []}]
    body["reservations"] = [{"id": "r1", "partId": "x", "qty": 2,
                             "prjId": "prj1", "prodCode": "B1",
                             "status": "active"}]
    body["aggOrders"] = [{"id": "a1", "code": "AGG-1", "items": [],
                          "status": "wait", "logs": []}]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=body)
    assert r.status_code == 200, r.text
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        blob = json.loads(row.data)
        assert blob["batches"] == [] and blob["reservations"] == []
        assert blob["aggOrders"] == []
        counts = {name: db.query(main.StateCollectionItem)
                  .filter(main.StateCollectionItem.collection == name)
                  .count() for name in main._STATE_COLLECTIONS}
        assert counts == {"batches": 1, "reservations": 1, "aggOrders": 1}
        payload = main._build_backup_payload(db)
        assert payload["batches"][0]["id"] == "b1"
        assert payload["reservations"][0]["id"] == "r1"
        assert payload["aggOrders"][0]["id"] == "a1"
    again = client.get("/api/state", auth=ADMIN, headers=headers)
    data = again.json()
    assert data["batches"][0]["id"] == "b1"
    assert data["reservations"][0]["id"] == "r1"
    assert data["aggOrders"][0]["id"] == "a1"
