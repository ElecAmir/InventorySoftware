# -*- coding: utf-8 -*-
"""v3.8.2 -- partial async save backend, atomic restore, image LRU,
watchdog removed at the owner's request."""
import hashlib
import io
import json
import os
import zipfile

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _edit_headers(client):
    r = client.post("/api/login", auth=ADMIN, headers={"X-Takeover": "true"})
    headers = {"X-Session-Id": r.json()["session_id"]}
    state = client.get("/api/state", auth=ADMIN, headers=headers)
    lock = client.post("/api/lock/edit", auth=ADMIN, headers=headers)
    edit = {**headers, "X-State-Version": state.headers["X-State-Version"],
            "X-Edit-Token": lock.json()["token"]}
    return headers, edit, state.json()


def test_partial_patch_upsert_delete_order_values(client):
    headers, edit, body = _edit_headers(client)
    body["parts"] = [
        {"id": "p1", "name": "یک", "stockCode": "P1", "qty": 1, "attrs": {}},
        {"id": "p2", "name": "دو", "stockCode": "P2", "qty": 2, "attrs": {}},
    ]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=body)
    assert r.status_code == 200, r.text
    edit["X-State-Version"] = r.headers["X-State-Version"]
    patch = {"collections": {"parts": {
        "upsert": [{"id": "p1", "name": "یک", "stockCode": "P1",
                    "qty": 9, "attrs": {}},
                   {"id": "p3", "name": "سه", "stockCode": "P3",
                    "qty": 3, "attrs": {}}],
        "delete": ["p2"], "order": ["p3", "p1"]}},
        "values": {"note382": "x"},
        "logsAppend": [{"id": "lg1", "ts": "2026-12-18T00:00:00Z",
                        "action": "test", "details": "جزئی"}]}
    r = client.patch("/api/state", auth=ADMIN, headers=edit, json=patch)
    assert r.status_code == 200, r.text
    data = client.get("/api/state", auth=ADMIN, headers=headers).json()
    assert [p["id"] for p in data["parts"]] == ["p3", "p1"]
    assert data["parts"][1]["qty"] == 9
    assert data["note382"] == "x"
    logs = client.get("/api/logs?per_page=10", auth=ADMIN, headers=headers)
    assert any(row.get("id") == "lg1" for row in logs.json()["rows"])


def test_partial_patch_guards(client):
    headers, edit, body = _edit_headers(client)
    bad = dict(edit)
    bad["X-State-Version"] = "999999"
    r = client.patch("/api/state", auth=ADMIN, headers=bad,
                     json={"collections": {}})
    assert r.status_code == 409
    r = client.patch("/api/state", auth=ADMIN, headers=edit,
                     json={"collections": {"nope": {"upsert": []}}})
    assert r.status_code == 400
    r = client.patch("/api/state", auth=ADMIN, headers=edit,
                     json={"collections": {"parts": {
                         "upsert": [{"name": "بدون شناسه"}]}}})
    assert r.status_code == 400


def test_atomic_restore_failure_leaves_data(client):
    headers, edit, body = _edit_headers(client)
    body["parts"] = [{"id": "keep", "name": "ماندگار", "stockCode": "K1",
                      "qty": 5, "attrs": {}}]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=body)
    assert r.status_code == 200, r.text
    edit["X-State-Version"] = r.headers["X-State-Version"]
    payload = dict(body)
    payload["parts"] = [{"id": "new", "name": "جدید", "stockCode": "N1",
                         "qty": 1, "attrs": {}}]
    payload["_meta"] = {"app": "inventory", "backupVersion": 4}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("data/backup.json", json.dumps(payload))
        # Corrupt media: name hash does not match content.
        zf.writestr("media/parts/" + "0" * 64 + ".png", b"not a png")
    r = client.post("/api/backup/restore-full", auth=ADMIN, headers=edit,
                    files={"file": ("b.zip", io.BytesIO(buf.getvalue()),
                                    "application/zip")})
    assert r.status_code == 400, r.text
    data = client.get("/api/state", auth=ADMIN, headers=headers).json()
    assert [p["id"] for p in data["parts"]] == ["keep"]


def test_watchdog_removed_and_image_lru_present():
    assert not os.path.exists(os.path.join(ROOT, "tools/server/watchdog.py"))
    html = open(os.path.join(ROOT, "app/frontend/index.html"),
                encoding="utf-8").read()
    assert "PART_IMG_CACHE_MAX=300" in html
    assert "_partImgEvict" in html
    assert "flushSaveQueueSync" in html
    assert "'PATCH'" in html
