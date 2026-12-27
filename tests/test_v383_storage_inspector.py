# -*- coding: utf-8 -*-
"""v3.8.3 -- admin-only storage/cache inspector in Settings."""
import os

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def test_storage_stats_admin(client):
    r = client.post("/api/login", auth=ADMIN, headers={"X-Takeover": "true"})
    headers = {"X-Session-Id": r.json()["session_id"]}
    r = client.get("/api/admin/storage-stats", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["database"]["bytes"] > 0
    assert "warehouse" in d["logs"] and "history" in d["logs"]
    assert d["tables"] and all("rows" in t for t in d["tables"])
    assert "media" in d and "backup" in d and "disk" in d
    r = client.post("/api/admin/storage-check", auth=ADMIN,
                    headers=headers, json={})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


def test_storage_stats_requires_admin(client):
    r = client.get("/api/admin/storage-stats")
    assert r.status_code in (401, 403)


def test_storage_ui_admin_only():
    html = open(os.path.join(ROOT, "app/frontend/index.html"),
                encoding="utf-8").read()
    assert "if(isAdmin)h+=storageCard();" in html
    assert "openStorageInspector" in html
    assert "navigator.storage.estimate" in html
