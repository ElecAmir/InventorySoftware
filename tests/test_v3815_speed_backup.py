# -*- coding: utf-8 -*-
"""v3.8.15 -- reliable backup/restore at any size + speed at volume.

Restore: the 64 MB request cap no longer rejects a full-backup zip,
backup.json is stream-parsed into a staging file, and a corrupt /
truncated / foreign file is rejected in Persian with the live data
untouched. Snapshot restore happens server-side, in place.
Speed: vendors aggregate in SQL (equivalence-checked against the old
in-Python algorithm), the purchase list sorts through an expression
index with keyset pagination, and log counts are cached.
"""
import io
import json
import os
import zipfile
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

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
    return state, {**headers,
                   "X-State-Version": state.headers["X-State-Version"],
                   "X-Edit-Token": lock.json()["token"]}


def _counts():
    with main.SessionLocal() as db:
        return {
            "logs": db.query(main.WarehouseLog).count(),
            "pos": db.query(main.PurchaseOrder).count(),
            "users": db.query(main.User).count(),
            "history": db.query(main.Log).count(),
        }


def _parts(client, headers):
    r = client.get("/api/state", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    return r.json().get("parts") or []


def _download_backup(client, headers):
    r = client.get("/api/backup/download", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    return r.content


def test_restore_full_exempt_from_body_cap(client):
    headers = _login(client)
    _state, edit = _edit_headers(client, headers)
    # 65 MB of garbage: over the old cap, but restore-full must reach
    # the handler and reject it as an invalid zip (400), not 413.
    big = b"\x00" * (65 * 1024 * 1024)
    r = client.post("/api/backup/restore-full", auth=ADMIN, headers=edit,
                    files={"file": ("big.zip", io.BytesIO(big),
                                    "application/zip")})
    assert r.status_code == 400, r.text[:200]
    assert "پشتیبان" in r.json()["detail"]
    # Every other endpoint keeps the cap.
    r = client.post("/api/logs/import", auth=ADMIN, headers=edit,
                    content=big,
                    )
    assert r.status_code == 413, r.text[:200]


def test_corrupt_truncated_foreign_restore_leaves_data_intact(client):
    headers = _login(client)
    _state, edit = _edit_headers(client, headers)
    good = _download_backup(client, headers)
    before_counts = _counts()
    before_parts = _parts(client, headers)

    cases = []
    cases.append(good[:len(good) // 2])  # truncated zip
    buf = io.BytesIO()  # foreign backup
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("data/backup.json", json.dumps(
            {"_meta": {"app": "something-else", "backupVersion": 4},
             "parts": []}))
    cases.append(buf.getvalue())
    buf = io.BytesIO()  # tampered data vs manifest hash
    with zipfile.ZipFile(io.BytesIO(good)) as zin, \
            zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name == "data/backup.json":
                data = data.replace(b'"parts"', b'"parts" ', 1)
            zout.writestr(name, data)
    cases.append(buf.getvalue())
    buf = io.BytesIO()  # corrupt media (hash != file name)
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("data/backup.json", json.dumps(
            {"_meta": {"app": "inventory", "backupVersion": 4},
             "parts": [], "projects": [], "pallets": [], "tree": [],
             "palGroups": [], "prjItems": [], "reservations": [],
             "batches": [], "prjGroups": [], "aggOrders": [],
             "logs": []}))
        zf.writestr("media/parts/" + "0" * 64 + ".png", b"not a png")
    cases.append(buf.getvalue())

    for blob in cases:
        r = client.post("/api/backup/restore-full", auth=ADMIN,
                        headers=edit,
                        files={"file": ("b.zip", io.BytesIO(blob),
                                        "application/zip")})
        assert r.status_code == 400, r.text[:300]
        assert r.json()["detail"]  # clear Persian error
        assert _counts() == before_counts
        assert _parts(client, headers) == before_parts


def test_backup_roundtrip_and_manifest_hash(client):
    headers = _login(client)
    state, edit = _edit_headers(client, headers)
    body = state.json()
    marker = {"id": "v3815-marker", "name": "نشانگر", "stockCode": "M3815",
              "qty": 3, "unit": "عدد", "attrs": {}}
    body["parts"] = [p for p in body.get("parts") or []
                     if p.get("id") != "v3815-marker"] + [marker]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=body)
    assert r.status_code == 200, r.text
    blob = _download_backup(client, headers)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert manifest["dataSha256"]
    assert manifest["dataBytes"] > 0
    # Mutate, then restore: the marker must come back exactly.
    state, edit = _edit_headers(client, headers)
    body = state.json()
    body["parts"] = [p for p in body["parts"]
                     if p.get("id") != "v3815-marker"]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=body)
    assert r.status_code == 200, r.text
    assert not any(p.get("id") == "v3815-marker"
                   for p in _parts(client, headers))
    _state, edit = _edit_headers(client, headers)
    r = client.post("/api/backup/restore-full", auth=ADMIN, headers=edit,
                    files={"file": ("b.zip", io.BytesIO(blob),
                                    "application/zip")})
    assert r.status_code == 200, r.text
    assert r.json()["mediaMissing"] == 0
    assert any(p.get("id") == "v3815-marker"
               for p in _parts(client, headers))


def test_snapshot_restore_server_side(client, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "MEDIA_DIR", str(tmp_path / "media" / "parts"))
    headers = _login(client)
    dest = str(tmp_path / "backups")
    with main.SessionLocal() as db:
        name = main._write_backup_snapshot(dest, main.AUTO_BACKUP_PREFIX, db)
        cfg = main._get_backup_config(db)
        old_dest = cfg.dest_dir
        cfg.dest_dir = dest
        db.commit()
    before = _parts(client, headers)
    try:
        state, edit = _edit_headers(client, headers)
        body = state.json()
        body["parts"] = (body.get("parts") or []) + [
            {"id": "v3815-snap", "name": "موقت", "stockCode": "S3815",
             "qty": 1, "unit": "عدد", "attrs": {}}]
        r = client.put("/api/state", auth=ADMIN, headers=edit, json=body)
        assert r.status_code == 200, r.text
        _state, edit = _edit_headers(client, headers)
        r = client.post("/api/backup/files/%s/restore" % name,
                        auth=ADMIN, headers=edit)
        assert r.status_code == 200, r.text
        assert _parts(client, headers) == before
        # Traversal / unknown names are refused.
        r = client.post("/api/backup/files/..%2Fevil/restore",
                        auth=ADMIN, headers=edit)
        assert r.status_code in (400, 404, 405), r.text
    finally:
        with main.SessionLocal() as db:
            cfg = main._get_backup_config(db)
            cfg.dest_dir = old_dest
            db.commit()


def _old_vendor_map(db, data):
    """The pre-3.8.15 in-Python aggregation, as the equivalence oracle."""
    vendors = db.query(main.Vendor).order_by(main.Vendor.name.asc()).all()
    parts = [p for p in data.get("parts", []) if isinstance(p, dict)]
    parts_map = {str(p.get("id")): p for p in parts if p.get("id")}
    by_id = {v.id: v for v in vendors}
    by_nk = {v.norm_key: v for v in vendors}
    agg = {v.id: {"parts": [], "pos": [], "durations": [],
                  "totalOrders": 0, "completedOrders": 0,
                  "pendingOrders": 0, "canceledOrders": 0,
                  "totalSpend": 0.0, "dates": []} for v in vendors}
    for p in parts:
        nk = main._norm_vendor_key(p.get("source") or "")
        v = by_nk.get(nk) if nk else None
        if v:
            agg[v.id]["parts"].append(p)
    pos = (db.query(main.PurchaseOrder)
           .order_by(main.PurchaseOrder.order_date.asc(),
                     main.PurchaseOrder.id.asc()).all())
    for po in pos:
        v = by_id.get(po.vendor_id) if po.vendor_id else None
        if v is None:
            sup = po.supplier or (parts_map.get(str(po.part_id), {})
                                  .get("source") if po.part_id else "") or ""
            nk = main._norm_vendor_key(sup)
            v = by_nk.get(nk) if nk else None
        if v is None:
            continue
        bucket = agg[v.id]
        bucket["totalOrders"] += 1
        if po.status == "completed":
            bucket["completedOrders"] += 1
            qty_ordered = float(po.qty_ordered or 0)
            qty_received = float(po.qty_received or 0)
            if 0 < qty_received < qty_ordered:
                bucket["totalSpend"] += (float(po.price or 0)
                                         * qty_received / qty_ordered)
            else:
                bucket["totalSpend"] += float(po.price or 0)
            wd = main._po_working_days(po)
            if wd is not None:
                bucket["durations"].append(wd)
        elif po.status == "ordered":
            bucket["pendingOrders"] += 1
            bucket["totalSpend"] += float(po.price or 0)
        elif po.status == "canceled":
            bucket["canceledOrders"] += 1
        d_str = (po.order_date or "")[:10] or (
            po.created_at.strftime("%Y-%m-%d") if po.created_at else "")
        if d_str:
            bucket["dates"].append(d_str)
    for bucket in agg.values():
        if len(bucket["durations"]) > 200:
            bucket["durations"] = bucket["durations"][-200:]
    return vendors, agg


def test_vendors_sql_aggregation_equivalence(client):
    headers = _login(client)
    base = datetime(2025, 1, 1)
    created_vendors, created_pos = [], []
    with main.SessionLocal() as db:
        va = main.Vendor(name="فروشنده الف 3815",
                         norm_key=main._norm_vendor_key("فروشنده الف 3815"))
        vb = main.Vendor(name="فروشنده ب 3815",
                         norm_key=main._norm_vendor_key("فروشنده ب 3815"))
        db.add_all([va, vb])
        db.flush()
        created_vendors = [va.id, vb.id]

        def po(**kw):
            row = main.PurchaseOrder(
                part_id=kw.pop("part_id", "px"), part_name="قطعه",
                qty_ordered=kw.pop("qty_ordered", 10),
                qty_received=kw.pop("qty_received", 0),
                price=kw.pop("price", 100.0),
                status=kw.pop("status", "completed"),
                supplier=kw.pop("supplier", ""),
                vendor_id=kw.pop("vendor_id", None),
                order_date=kw.pop("order_date", "2025-01-05"),
                created_at=kw.pop("created_at", base),
                completed_at=kw.pop("completed_at", base + timedelta(days=7)),
                ordered_at=kw.pop("ordered_at", base),
                search_text="")
            db.add(row)
            db.flush()
            created_pos.append(row.id)
            return row

        # 210 completed for va: durations must trim to the newest 200.
        for i in range(210):
            d = base + timedelta(days=i)
            po(vendor_id=va.id, order_date=d.strftime("%Y-%m-%d"),
               ordered_at=d, created_at=d,
               completed_at=d + timedelta(days=3 + (i % 5)))
        po(vendor_id=va.id, status="ordered", price=50)
        po(vendor_id=va.id, status="canceled", price=999)
        po(vendor_id=va.id, qty_ordered=10, qty_received=4, price=100)
        po(vendor_id=va.id, qty_ordered=10, qty_received=0, price=80)
        po(vendor_id=999999, supplier="فروشنده ب 3815", price=70)
        po(supplier="", part_id="v3815-part", price=60)
        po(supplier="ناشناس 3815", price=12345)  # no vendor: ignored
        po(vendor_id=vb.id, order_date="", created_at=base,
           ordered_at=base, completed_at=base + timedelta(days=2))
        db.commit()
    data = {"parts": [{"id": "v3815-part", "source": "فروشنده ب 3815"}]}
    try:
        with main.SessionLocal() as db:
            vendors_new, agg_new = main._build_vendor_summary_map(db, data)
            vendors_old, agg_old = _old_vendor_map(db, data)
            for v in vendors_new:
                if v.id not in created_vendors:
                    continue
                new_row = main._vendor_row(v, agg_new[v.id])
                old_row = main._vendor_row(v, agg_old[v.id])
                assert new_row == old_row, (v.name, new_row, old_row)
    finally:
        with main.SessionLocal() as db:
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.id.in_(created_pos)).delete(
                synchronize_session=False)
            db.query(main.Vendor).filter(
                main.Vendor.id.in_(created_vendors)).delete(
                synchronize_session=False)
            db.commit()


def test_po_expression_index_and_cursor_pagination(client):
    headers = _login(client)
    with main.SessionLocal() as db:
        main.migrate_database()
        plan = db.execute(text(
            "EXPLAIN QUERY PLAN SELECT * FROM purchase_orders "
            "ORDER BY coalesce(nullif(order_date, ''), "
            "strftime('%Y-%m-%dT%H:%M', created_at)) DESC, id DESC "
            "LIMIT 50")).fetchall()
        assert any("ix_po_date_expr" in str(row) for row in plan), plan
    created = []
    with main.SessionLocal() as db:
        for i, d in enumerate(["2025-03-01", "2025-03-01", "2025-02-01",
                               "", "2025-04-01"]):
            row = main.PurchaseOrder(
                part_id="px", part_name="قطعه", qty_ordered=1,
                price=10 + i, status="ordered",
                supplier="تامین‌کننده نشانگر 3815", order_date=d,
                created_at=datetime(2025, 1, 15, 10, i), search_text="")
            db.add(row)
            db.flush()
            created.append(row.id)
        db.commit()
    try:
        q = ("/api/purchase-orders?supplier="
             + "%D8%AA%D8%A7%D9%85%DB%8C%D9%86%E2%80%8C%DA%A9%D9%86%D9%86%D8%AF%D9%87%20%D9%86%D8%B4%D8%A7%D9%86%DA%AF%D8%B1%203815")
        r = client.get(q + "&limit=100", auth=ADMIN, headers=headers)
        assert r.status_code == 200, r.text
        full = [row["id"] for row in r.json()["rows"]]
        assert len(full) == 5
        walked, cursor = [], ""
        for _ in range(10):
            url = q + "&limit=2" + (("&cursor=" + cursor) if cursor else "")
            r = client.get(url, auth=ADMIN, headers=headers)
            assert r.status_code == 200, r.text
            walked += [row["id"] for row in r.json()["rows"]]
            cursor = r.json()["nextCursor"] or ""
            if not r.json()["hasMore"]:
                break
        assert walked == full
        r = client.get(q + "&cursor=not-a-cursor", auth=ADMIN,
                       headers=headers)
        assert r.status_code == 400
    finally:
        with main.SessionLocal() as db:
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.id.in_(created)).delete(
                synchronize_session=False)
            db.commit()


def test_log_counts_cache_invalidation(client):
    _login(client)
    with main.SessionLocal() as db:
        counts1, kinds1, _pk, _ts = main._log_counts(db)
        counts2, _k, _pk2, _ts2 = main._log_counts(db)
        assert counts1 is counts2  # served from cache
        main._insert_warehouse_logs(db, [{
            "id": "v3815-cache-probe", "ts": "2026-01-01T00:00:00Z",
            "user": "admin", "action": "in", "actionType": "stock_in",
            "partId": "px", "partName": "قطعه", "qty": 1}])
        db.commit()
        counts3, _k3, _pk3, _ts3 = main._log_counts(db)
        assert counts3["all"] == counts1["all"] + 1
        db.query(main.WarehouseLog).filter_by(
            log_key="v3815-cache-probe").delete(synchronize_session=False)
        db.info["warehouse_logs_dirty"] = True
        db.commit()
        counts4, _k4, _pk4, _ts4 = main._log_counts(db)
        assert counts4["all"] == counts1["all"]
