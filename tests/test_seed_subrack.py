"""Seed script for the «سابرک» demo project tree (v63): idempotency +
structure checks.

The script is exercised as a subprocess against a *copy* of the working
database, so these tests never touch the real inventory.db.
"""
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "seed" / "seed_demo_subrack.py"
SOURCE_DB = ROOT / "app" / "inventory.db"

BOARD_NAMES = ["برد Main", "برد IO", "برد Power", "برد راه‌انداز LCD"]
SUB_NAMES = ["الکترونیک", "مکانیک", "برد Main", "برد IO", "برد Power",
             "نمایشگر", "Cabling", "باکس", "قطعات مکانیکال", "برد راه‌انداز LCD"]


def _load(db_path):
    con = sqlite3.connect(str(db_path))
    try:
        return json.loads(
            con.execute("SELECT data FROM app_state WHERE id=1").fetchone()[0])
    finally:
        con.close()


def _raw(db_path):
    con = sqlite3.connect(str(db_path))
    try:
        return con.execute("SELECT data FROM app_state WHERE id=1").fetchone()[0]
    finally:
        con.close()


def _run(db_path):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--seed", "--db", str(db_path)],
        capture_output=True, text=True, cwd=str(ROOT), timeout=120)


@pytest.fixture()
def db_copy(tmp_path):
    if not SOURCE_DB.exists():
        pytest.skip("developer snapshot DB missing (app/inventory.db)")
    target = tmp_path / "inventory.db"
    shutil.copy2(SOURCE_DB, target)
    return target


def test_seed_subrack_structure(db_copy):
    before = _load(db_copy)
    oled_before = next((p for p in before["parts"]
                        if p.get("stockCode") == "OLED096"), None)
    lcd_before = next((p for p in before["parts"]
                       if p.get("stockCode") == "LCD-DRV-01"), None)
    cat_before = next((c for c in before["tree"]
                       if c.get("name") == "بردهای مونتاژ شده"), None)
    had_subrack = any(p.get("name") == "سابرک" for p in before["projects"])

    res = _run(db_copy)
    assert res.returncode == 0, res.stdout + res.stderr
    d = _load(db_copy)

    if not had_subrack:
        assert len(d["projects"]) == len(before["projects"]) + 11
        expect_parts = len(before["parts"]) + (0 if oled_before else 1) \
            + (0 if lcd_before else 1)
        assert len(d["parts"]) == expect_parts
        assert len(d["tree"]) == len(before["tree"]) + (0 if cat_before else 1)
        assert len(d["prjItems"]) > len(before["prjItems"])
    else:
        assert len(d["projects"]) == len(before["projects"])
        assert len(d["parts"]) == len(before["parts"])

    # --- new category + parts ---
    cat = next(c for c in d["tree"] if c.get("name") == "بردهای مونتاژ شده")
    assert cat.get("parentId") is None
    oled = next(p for p in d["parts"] if p.get("stockCode") == "OLED096")
    if oled_before is not None:
        # Pre-existing stock is never modified by the seed.
        assert oled["qty"] == oled_before["qty"]
        assert oled["id"] == oled_before["id"]
    else:
        assert oled["qty"] == 10
    lcd = next(p for p in d["parts"] if p.get("stockCode") == "LCD-DRV-01")
    assert lcd["qty"] == 5
    assert lcd["locationId"] == cat["id"]
    assert lcd["name"] == "برد راه‌انداز LCD"

    # --- projects + wiring ---
    projs = {p["name"]: p for p in d["projects"]}
    assert "سابرک" in projs
    assert projs["سابرک"].get("pbsParent") is None
    for name in SUB_NAMES:
        assert name in projs, name
        assert projs[name].get("pbsParent", {}).get("type") == "node"
    rows_by_prj = {}
    for it in d["prjItems"]:
        rows_by_prj.setdefault(it["prjId"], []).append(it)

    def row_for(prj_name, branch_name):
        return next(i for i in rows_by_prj[projs[prj_name]["id"]]
                    if i.get("name") == branch_name)

    elec_row = row_for("سابرک", "الکترونیک")
    mech_row = row_for("سابرک", "مکانیک")
    assert elec_row.get("parentId") is None and elec_row.get("kind") == "assembly"
    assert "partId" not in elec_row
    assert mech_row.get("parentId") is None and mech_row.get("kind") == "assembly"
    assert projs["الکترونیک"]["pbsParent"]["id"] == elec_row["id"]
    assert projs["مکانیک"]["pbsParent"]["id"] == mech_row["id"]
    for child in ["برد Main", "برد IO", "برد Power", "نمایشگر", "Cabling"]:
        r = row_for("الکترونیک", child)
        assert r.get("parentId") == elec_row["id"], child
        assert projs[child]["pbsParent"]["id"] == r["id"], child
    for child in ["باکس", "قطعات مکانیکال"]:
        r = row_for("مکانیک", child)
        assert r.get("parentId") == mech_row["id"], child
        assert projs[child]["pbsParent"]["id"] == r["id"], child
    assert len(rows_by_prj[projs["سابرک"]["id"]]) == 2
    assert len(rows_by_prj[projs["الکترونیک"]["id"]]) == 5
    assert len(rows_by_prj[projs["مکانیک"]["id"]]) == 2
    for empty in ["Cabling", "باکس", "قطعات مکانیکال"]:
        assert rows_by_prj.get(projs[empty]["id"], []) == [], empty

    # --- «نمایشگر»: exactly 2 rows (OLED leaf + stocked driver assembly) ---
    disp_rows = rows_by_prj[projs["نمایشگر"]["id"]]
    assert len(disp_rows) == 2
    leaf = next(i for i in disp_rows if i.get("partId") == oled["id"])
    assert leaf.get("parentId") is None and leaf.get("kind") is None
    assert leaf["qty"] == 1
    drv_row = next(i for i in disp_rows if i.get("partId") == lcd["id"])
    assert drv_row.get("kind") == "assembly" and drv_row.get("parentId") is None
    assert drv_row["qty"] == 1 and drv_row.get("name") == "برد راه‌انداز LCD"
    assert lcd["projectRef"] == "prj:" + projs["برد راه‌انداز LCD"]["id"]
    assert projs["برد راه‌انداز LCD"]["pbsParent"]["id"] == drv_row["id"]

    # --- random board BOMs: ≤20 distinct rows, qty 1-5 ---
    for board in BOARD_NAMES:
        rows = rows_by_prj[projs[board]["id"]]
        assert 0 < len(rows) <= 20, board
        part_ids = [i["partId"] for i in rows]
        assert len(set(part_ids)) == len(part_ids), board
        assert all(1 <= i["qty"] <= 5 for i in rows), board
        assert all(i.get("parentId") is None for i in rows), board

    # --- nothing else changed ---
    assert len(d["pallets"]) == len(before["pallets"])
    assert len(d["logs"]) == len(before["logs"])
    assert len(d["reservations"]) == len(before["reservations"])
    assert len(d["batches"]) == len(before["batches"])


def test_seed_subrack_idempotent(db_copy):
    first = _run(db_copy)
    assert first.returncode == 0, first.stdout + first.stderr
    state_after_first = _raw(db_copy)
    second = _run(db_copy)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "already exists" in second.stdout
    assert _raw(db_copy) == state_after_first
    assert json.loads(_raw(db_copy)) == json.loads(state_after_first)
