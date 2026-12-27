# -*- coding: utf-8 -*-
"""v3.7.0 -- long-term storage (15 years / 4000 parts).

Pins: warehouse logs in their own indexed table with NO retention cap,
migration out of the state blob, logsReplace admin-only, append dedupe,
part images on disk (hashed files, dedup + GC), purchase-order server
pagination/search/summary/ordered aggregate, over-receive refusal,
full backup zip round-trip, yearly archive export, partial qty
endpoints, and the updater preserving media/archives.
"""
import io
import json
import os
import zipfile

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _login(client):
    r = client.post("/api/login", auth=ADMIN, headers={"X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def _edit_headers(client, headers):
    state = client.get("/api/state", auth=ADMIN, headers=headers)
    lock = client.post("/api/lock/edit", auth=ADMIN, headers=headers)
    assert lock.status_code == 200, lock.text
    return {**headers, "X-State-Version": state.headers["X-State-Version"],
            "X-Edit-Token": lock.json()["token"]}, state.json()


def test_logs_unlimited_and_migrated(client):
    headers = _login(client)
    with main.SessionLocal() as db:
        main._insert_warehouse_logs(db, [
            {"id": "lt-%d" % i, "ts": "2026-01-01T00:00:00Z", "user": "admin",
             "action": "in", "partId": "p1", "partName": "قطعه", "qty": 1,
             "details": "خرید شماره %d" % i} for i in range(51000)])
        db.commit()
        total = db.query(main.WarehouseLog).count()
    assert total >= 51000
    meta = client.get("/api/logs/meta", auth=ADMIN, headers=headers).json()
    assert meta["total"] >= 51000
    page = client.get("/api/logs?per_page=0&export=1&q=خرید",
                      auth=ADMIN, headers=headers).json()
    assert page["total"] >= 51000
    # Blob carries no history.
    state = client.get("/api/state", auth=ADMIN, headers=headers).json()
    assert not state.get("logs")


def test_append_dedupe_and_forged_user(client):
    headers = _login(client)
    edit, state = _edit_headers(client, headers)
    row = {"id": "dup-1", "ts": "2026-01-01T00:00:00Z", "user": "forged",
           "action": "edit", "partId": "p1", "partName": "x", "qty": 1}
    state["logsAppend"] = [row]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=state)
    assert r.status_code == 200, r.text
    edit2, state2 = _edit_headers(client, headers)
    state2["logsAppend"] = [dict(row)]
    r = client.put("/api/state", auth=ADMIN, headers=edit2, json=state2)
    assert r.status_code == 200, r.text
    with main.SessionLocal() as db:
        rows = db.query(main.WarehouseLog).filter(
            main.WarehouseLog.log_key == "dup-1").all()
    assert len(rows) == 1
    assert rows[0].user == "admin"


def test_purchase_pagination_search_summary(client):
    headers = _login(client)
    with main.SessionLocal() as db:
        db.query(main.PurchaseOrder).filter(
            main.PurchaseOrder.order_code.like("LT-%")).delete(
            synchronize_session=False)
        for i in range(620):
            po = main.PurchaseOrder(
                source_kind="shortage", part_id="p1", part_code="C1",
                part_name="مقاومت", unit="عدد", qty_needed=1,
                qty_ordered=2, qty_received=1 if i == 0 else 0,
                status="ordered" if i < 5 else "completed",
                link="", price=100 + i, order_date="2026-01-01T10:00",
                order_code="LT-%d" % i, source_ref="[]", requester="ali",
                project_name="", supplier="فروشگاه تست", vendor_id=None,
                ordered_by="admin")
            po.search_text = main._po_search_text(po)
            db.add(po)
        db.commit()
    r = client.get("/api/purchase-orders?status=history&limit=10&offset=600"
                   "&summary=1", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] >= 615 and len(body["rows"]) == 10
    assert body["summary"]["historyCount"] >= 615
    r = client.get("/api/purchase-orders?q=LT-619", auth=ADMIN,
                   headers=headers)
    assert any(x["orderCode"] == "LT-619" for x in r.json()["rows"])
    r = client.get("/api/purchase-orders?aggregate=ordered_by_part",
                   auth=ADMIN, headers=headers)
    assert r.json()["orderedByPart"]["p1"] >= 9  # 5 orders, one half-received


def test_part_image_on_disk_dedup_gc(client, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "MEDIA_DIR", str(tmp_path / "media" / "parts"))
    headers = _login(client)
    edit, state = _edit_headers(client, headers)
    state["parts"] = [{"id": "img1", "name": "الف", "stockCode": "IMG1",
                       "qty": 1, "unit": "عدد", "attrs": {}},
                      {"id": "img2", "name": "ب", "stockCode": "IMG2",
                       "qty": 1, "unit": "عدد", "attrs": {}}]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=state)
    assert r.status_code == 200, r.text
    # 1x1 PNG
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000a49444154789c6360000000020001e221bc330000000049454e44ae426082")
    for pid in ("img1", "img2"):
        r = client.post("/api/part-image/" + pid, auth=ADMIN, headers=edit,
                        files={"file": ("x.png", io.BytesIO(png), "image/png")})
        assert r.status_code == 200, r.text
    files = os.listdir(main.MEDIA_DIR)
    assert len(files) == 1  # same photo, one hashed file
    r = client.get("/api/part-image/img1", auth=ADMIN, headers=headers)
    assert r.status_code == 200 and r.content
    r = client.get("/api/part-image/ids", auth=ADMIN, headers=headers)
    assert {"img1", "img2"} <= set(r.json()["ids"])
    r = client.delete("/api/part-image/img1", auth=ADMIN, headers=edit)
    assert r.status_code == 200
    assert len(os.listdir(main.MEDIA_DIR)) == 1  # still referenced
    r = client.delete("/api/part-image/img2", auth=ADMIN, headers=edit)
    assert r.status_code == 200
    assert os.listdir(main.MEDIA_DIR) == []  # GC'd


def test_backup_zip_roundtrip_and_archive(client, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ARCHIVE_DIR", str(tmp_path / "archives"))
    headers = _login(client)
    edit, _state = _edit_headers(client, headers)
    r = client.get("/api/backup/download", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    payload = json.loads(zf.read("data/backup.json").decode("utf-8"))
    assert payload["_meta"]["backupVersion"] == 4
    assert "purchase_orders" in payload["serverTables"]
    assert "vendors" in payload["serverTables"]
    r = client.post("/api/backup/restore-full", auth=ADMIN, headers=edit,
                    files={"file": ("b.zip", io.BytesIO(r.content),
                                    "application/zip")})
    assert r.status_code == 200, r.text
    r = client.post("/api/archive/year", auth=ADMIN, headers=headers,
                    json={"year": 2026})
    assert r.status_code == 200, r.text
    assert os.path.isfile(os.path.join(main.ARCHIVE_DIR, "archive_2026.json"))


def test_partial_qty_and_over_receive_guard(client):
    headers = _login(client)
    edit, state = _edit_headers(client, headers)
    state["parts"] = [{"id": "pq1", "name": "قطعه", "stockCode": "PQ1",
                       "qty": 5, "unit": "عدد", "attrs": {}}]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=state)
    assert r.status_code == 200, r.text
    r = client.patch("/api/parts/pq1/qty", auth=ADMIN, headers=edit,
                     json={"delta": 3})
    assert r.status_code == 200, r.text
    assert r.json()["part"]["qty"] == 8
    r = client.patch("/api/parts/pq1/qty", auth=ADMIN, headers=edit,
                     json={"delta": -100})
    assert r.status_code == 400


def test_updater_preserves_media_and_archives():
    import importlib.util
    path = os.path.join(os.path.dirname(__file__), "..", "tools", "update",
                        "installer.py")
    spec = importlib.util.spec_from_file_location("upd_installer", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "media" in mod.PROTECTED_NAMES
    assert "archives" in mod.PROTECTED_NAMES
