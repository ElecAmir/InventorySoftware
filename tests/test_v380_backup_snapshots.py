# -*- coding: utf-8 -*-
"""v3.8.0 -- streaming incremental backup snapshots.

Dated snapshot folders (data/backup.json streamed + manifest.json +
README.txt) with a shared incremental media pool; manual download is
the same documented structure as one zip, streamed via temp file.
"""
import io
import json
import os
import zipfile

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6360000000020001e221bc330000000049454e44ae426082")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _login(client):
    r = client.post("/api/login", auth=ADMIN, headers={"X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {"X-Session-Id": r.json()["session_id"]}


def test_snapshot_structure_and_incremental_media(client, tmp_path,
                                                  monkeypatch):
    monkeypatch.setattr(main, "MEDIA_DIR", str(tmp_path / "media" / "parts"))
    headers = _login(client)
    state = client.get("/api/state", auth=ADMIN, headers=headers)
    lock = client.post("/api/lock/edit", auth=ADMIN, headers=headers)
    edit = {**headers, "X-State-Version": state.headers["X-State-Version"],
            "X-Edit-Token": lock.json()["token"]}
    body = state.json()
    body["parts"] = [{"id": "bk1", "name": "قطعه", "stockCode": "BK1",
                      "qty": 1, "unit": "عدد", "attrs": {}}]
    r = client.put("/api/state", auth=ADMIN, headers=edit, json=body)
    assert r.status_code == 200, r.text
    r = client.post("/api/part-image/bk1", auth=ADMIN, headers=edit,
                    files={"file": ("x.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 200, r.text

    dest = str(tmp_path / "backups")
    with main.SessionLocal() as db:
        name1 = main._write_backup_snapshot(dest, main.AUTO_BACKUP_PREFIX, db)
        name2 = main._write_backup_snapshot(dest, main.AUTO_BACKUP_PREFIX, db)
    assert name1 != name2  # dated, unique
    assert os.path.isfile(os.path.join(dest, "README.txt"))
    pool = os.listdir(os.path.join(dest, "media", "parts"))
    assert len(pool) == 1
    snap = os.path.join(dest, "snapshots", name2)
    manifest = json.load(open(os.path.join(snap, "manifest.json"),
                              encoding="utf-8"))
    assert manifest["mediaCopiedThisRun"] == 0  # incremental: nothing copied
    assert manifest["mediaFiles"] == pool
    assert manifest["counts"]["parts"] == 1
    payload = json.load(open(os.path.join(snap, "data", "backup.json"),
                             encoding="utf-8"))
    assert payload["_meta"]["backupVersion"] == 4
    assert "purchase_orders" in payload["serverTables"]
    readme = open(os.path.join(snap, "README.txt"), encoding="utf-8").read()
    assert "data/backup.json" in readme and "media/parts" in readme

    # List + download snapshot as portable zip + restore it.
    with main.SessionLocal() as db:
        cfg = main._get_backup_config(db)
        cfg.dest_dir = dest
        db.commit()
    r = client.get("/api/backup/files", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    kinds = {f["name"]: f["kind"] for f in r.json()["files"]}
    assert kinds[name2] == "snapshot"
    r = client.get("/api/backup/files/" + name2, auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "README.txt" in names and "manifest.json" in names
    assert "data/backup.json" in names
    assert any(n.startswith("media/parts/") for n in names)
    r = client.post("/api/backup/restore-full", auth=ADMIN, headers=edit,
                    files={"file": ("b.zip", io.BytesIO(r.content),
                                    "application/zip")})
    assert r.status_code == 200, r.text
    assert r.json()["mediaFiles"] == 1


def test_manual_download_structure(client):
    headers = _login(client)
    r = client.get("/api/backup/download", auth=ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "README.txt" in names and "manifest.json" in names
    assert "data/backup.json" in names
    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert manifest["format"] == "snapshot-1"
    payload = json.loads(zf.read("data/backup.json").decode("utf-8"))
    assert payload["_meta"]["backupVersion"] == 4
