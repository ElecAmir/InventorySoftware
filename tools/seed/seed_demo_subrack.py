#!/usr/bin/env python3
"""Seed the «سابرک» (Subrack) demo project tree (PBS, v63).

Creates a top-level project «سابرک» with structural sub-projects
(«الکترونیک» / «مکانیک» and their children) and one stocked assembly
(«برد راه‌انداز LCD», stock code LCD-DRV-01). Board BOMs are filled with
deterministic random picks from stock (random.Random(63)), so a fresh DB
gets exactly the same demo every time.

Idempotent: if a project named «سابرک» already exists the script prints a
message, changes nothing and exits 0.

Usage (run from the project root):
    venv\\Scripts\\python.exe tools\\seed\\seed_demo_subrack.py --seed
    venv\\Scripts\\python.exe tools\\seed\\seed_demo_subrack.py --seed --db <path/to/inventory.db>
"""
import argparse
import json
import os
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import main  # noqa: E402
from seed_demo_electronics import (  # noqa: E402
    BACKUP_DIR, assert_frozen, load_state, new_id, read_state, snap,
)

RNG_SEED = 63
rng = random.Random(RNG_SEED)

SUBRACK_NAME = "سابرک"
NEW_CATEGORY_NAME = "بردهای مونتاژ شده"
OLED_CODE = "OLED096"
LCD_CODE = "LCD-DRV-01"
MAX_BOARD_LINES = 20

# name -> (parent project name or None, description)
PROJECTS = [
    (SUBRACK_NAME, None, "پروژهٔ نمایشی سابرک — ساختار شکست محصول (PBS)"),
    ("الکترونیک", SUBRACK_NAME, ""),
    ("مکانیک", SUBRACK_NAME, ""),
    ("برد Main", "الکترونیک", ""),
    ("برد IO", "الکترونیک", ""),
    ("برد Power", "الکترونیک", ""),
    ("نمایشگر", "الکترونیک", ""),
    ("Cabling", "الکترونیک", ""),
    ("باکس", "مکانیک", ""),
    ("قطعات مکانیکال", "مکانیک", ""),
    ("برد راه‌انداز LCD", "نمایشگر", ""),
]

# Board BOMs filled with random stock parts (qty 1-5 each).
RANDOM_BOARDS = ["برد Main", "برد IO", "برد Power", "برد راه‌انداز LCD"]


def _find(tree, name):
    for node in tree:
        if node.get("name") == name:
            return node
    return None


def do_seed(db_path):
    session = load_state(db_path)
    row, d = read_state(session)
    before = snap(d)
    for k in ("tree", "parts", "pallets", "palGroups", "projects",
              "prjItems", "reservations", "batches", "logs"):
        d.setdefault(k, [])
    if any(p.get("name") == SUBRACK_NAME for p in d["projects"]):
        print(f"«{SUBRACK_NAME}» already exists — nothing to do")
        return
    taken = set()
    for arr in ("tree", "parts", "pallets", "palGroups", "projects", "prjItems",
                "reservations", "batches", "logs"):
        for x in d.get(arr, []):
            if isinstance(x, dict) and x.get("id") is not None:
                taken.add(x["id"])
    by_code = {}
    for p in d["parts"]:
        if p.get("stockCode"):
            by_code.setdefault(p["stockCode"], p)
    # Random board BOMs sample from the stock as it was before this seed
    # (excludes the parts created below).
    pool = list(d["parts"])

    backup = BACKUP_DIR / f"inventory-subrack-{main.server_now().strftime('%Y%m%d-%H%M%S')}.db"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(db_path, backup)
    print("backup:", backup)

    # --- new parts category (top level) ---
    cat = _find(d["tree"], NEW_CATEGORY_NAME)
    if cat is None:
        cat = {"id": new_id(taken), "name": NEW_CATEGORY_NAME, "parentId": None}
        d["tree"].append(cat)
        print(f"  category added: {NEW_CATEGORY_NAME} ({cat['id']})")
    else:
        print(f"  category already exists: {NEW_CATEGORY_NAME} ({cat['id']})")

    # Pallet for any part created here (first pallet, deterministic).
    pallet_id = d["pallets"][0]["id"] if d["pallets"] else None

    # --- OLED display part: reuse if present, else create (qty 10) ---
    oled = by_code.get(OLED_CODE)
    if oled is None:
        oled_cat = (_find(d["tree"], "LED و اپتوالکترونیک")
                    or next((c for c in d["tree"] if "نمایشگر" in (c.get("name") or "")),
                            d["tree"][0] if d["tree"] else None))
        oled = {"id": new_id(taken), "stockCode": OLED_CODE,
                "name": "نمایشگر OLED", "value": OLED_CODE,
                "locationId": oled_cat["id"] if oled_cat else None,
                "palletId": pallet_id, "qty": 10, "unit": "عدد",
                "buyDate": "", "source": "", "price": None, "note": "",
                "attrs": {}, "lowMin": None}
        d["parts"].append(oled)
        by_code[OLED_CODE] = oled
        print(f"  part created: {OLED_CODE} (qty 10)")
    else:
        print(f"  part reused: {OLED_CODE} ({oled['id']}, qty {oled['qty']})")

    # --- LCD driver board part: always new (stock code LCD-DRV-01, qty 5) ---
    lcd_part = by_code.get(LCD_CODE)
    if lcd_part is None:
        lcd_part = {"id": new_id(taken), "stockCode": LCD_CODE,
                    "name": "برد راه‌انداز LCD", "value": LCD_CODE,
                    "locationId": cat["id"], "palletId": pallet_id,
                    "qty": 5, "unit": "عدد", "buyDate": "", "source": "",
                    "price": None, "note": "", "attrs": {}, "lowMin": None}
        d["parts"].append(lcd_part)
        by_code[LCD_CODE] = lcd_part
        print(f"  part created: {LCD_CODE} (qty 5, category {NEW_CATEGORY_NAME})")
    else:
        print(f"  part reused: {LCD_CODE} ({lcd_part['id']}, qty {lcd_part['qty']})")

    # --- projects ---
    projects = {}
    for name, _parent, desc in PROJECTS:
        pr = {"id": new_id(taken), "name": name, "description": desc,
              "createdAt": main.server_now().isoformat()}
        d["projects"].append(pr)
        projects[name] = pr

    def add_row(prj_name, *, name=None, part_id=None, qty=1, parent_id=None,
                kind=None):
        it = {"id": new_id(taken), "prjId": projects[prj_name]["id"],
              "parentId": parent_id, "qty": qty, "note": ""}
        if kind is not None:
            it["kind"] = kind
        if name is not None:
            it["name"] = name
        if part_id is not None:
            it["partId"] = part_id
        d["prjItems"].append(it)
        return it

    def add_assembly_row(prj_name, branch_name, parent_id=None, part_id=None):
        return add_row(prj_name, name=branch_name, part_id=part_id, qty=1,
                       parent_id=parent_id, kind="assembly")

    # --- PBS wiring: one assembly row per sub-project in its parent's BOM ---
    # «سابرک» rows (top level, parentId null)
    row_elec = add_assembly_row(SUBRACK_NAME, "الکترونیک")
    row_mech = add_assembly_row(SUBRACK_NAME, "مکانیک")
    # «الکترونیک» rows (nested under the «الکترونیک» row)
    row_main = add_assembly_row("الکترونیک", "برد Main", parent_id=row_elec["id"])
    row_io = add_assembly_row("الکترونیک", "برد IO", parent_id=row_elec["id"])
    row_power = add_assembly_row("الکترونیک", "برد Power", parent_id=row_elec["id"])
    row_disp = add_assembly_row("الکترونیک", "نمایشگر", parent_id=row_elec["id"])
    row_cab = add_assembly_row("الکترونیک", "Cabling", parent_id=row_elec["id"])
    # «مکانیک» rows (nested under the «مکانیک» row)
    row_box = add_assembly_row("مکانیک", "باکس", parent_id=row_mech["id"])
    row_mparts = add_assembly_row("مکانیک", "قطعات مکانیکال",
                                  parent_id=row_mech["id"])
    # «نمایشگر» rows (top level of its own BOM; cross-project link is
    # pbsParent + projectRef, NOT parentId)
    add_row("نمایشگر", part_id=oled["id"], qty=1)
    row_lcd = add_assembly_row("نمایشگر", "برد راه‌انداز LCD",
                               part_id=lcd_part["id"])

    # pbsParent: every sub-project points at its row in the parent's BOM.
    # Shape is {type:'node', id:<row id>} (see app/frontend/index.html v60).
    projects["الکترونیک"]["pbsParent"] = {"type": "node", "id": row_elec["id"]}
    projects["مکانیک"]["pbsParent"] = {"type": "node", "id": row_mech["id"]}
    projects["برد Main"]["pbsParent"] = {"type": "node", "id": row_main["id"]}
    projects["برد IO"]["pbsParent"] = {"type": "node", "id": row_io["id"]}
    projects["برد Power"]["pbsParent"] = {"type": "node", "id": row_power["id"]}
    projects["نمایشگر"]["pbsParent"] = {"type": "node", "id": row_disp["id"]}
    projects["Cabling"]["pbsParent"] = {"type": "node", "id": row_cab["id"]}
    projects["باکس"]["pbsParent"] = {"type": "node", "id": row_box["id"]}
    projects["قطعات مکانیکال"]["pbsParent"] = {"type": "node",
                                               "id": row_mparts["id"]}
    projects["برد راه‌انداز LCD"]["pbsParent"] = {"type": "node",
                                                  "id": row_lcd["id"]}
    # The stocked driver board links back to its sub-project.
    lcd_part["projectRef"] = "prj:" + projects["برد راه‌انداز LCD"]["id"]

    # --- random board BOMs (deterministic RNG stream, continuing) ---
    board_counts = {}
    for board in RANDOM_BOARDS:
        n = min(MAX_BOARD_LINES, len(pool))
        chosen = rng.sample(pool, n)
        for part in chosen:
            add_row(board, part_id=part["id"], qty=rng.randint(1, 5))
        board_counts[board] = n
        print(f"  {board}: {n} BOM lines")

    raw = json.dumps(d, ensure_ascii=False).encode("utf-8")
    assert len(raw) <= main.MAX_STATE_BYTES, "state too large"
    assert_frozen(before, snap(d),
                  ("pallets", "palGroups", "logs", "reservations", "batches"),
                  "seed-subrack")

    row.data = raw.decode("utf-8")
    row.version = (row.version or 0) + 1
    row.updated_at = main.server_now()
    session.commit()
    print(f"seeded «{SUBRACK_NAME}»: {len(projects)} projects, "
          f"{sum(board_counts.values())} random BOM lines; "
          f"version now {row.version}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", action="store_true")
    ap.add_argument("--db", default=str(ROOT / "app" / "inventory.db"))
    a = ap.parse_args()
    do_seed(a.db)
