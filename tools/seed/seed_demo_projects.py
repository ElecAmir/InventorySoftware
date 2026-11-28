#!/usr/bin/env python3
"""Seed 5 demo electronics projects with BOMs (up to 150 lines each).

Each BOM = a hand-picked core of sensible parts + random fill from every
warehouse category. Linked items reference real partIds from stock.
Manifest allows clean removal with --clear-projects.

Usage (run from inventory_backend/):
    venv\\Scripts\\python.exe tools\\seed\\seed_demo_projects.py --seed
    venv\\Scripts\\python.exe tools\\seed\\seed_demo_projects.py --clear-projects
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
    BACKUP_DIR, MANIFEST as PARTS_MANIFEST, assert_frozen, load_state, new_id,
    read_state, snap,
)

MANIFEST = BACKUP_DIR.parent / "demo_projects_manifest.json"
rng = random.Random(20261017)

TOTAL_LINES = 150  # max BOM lines per project (user cap)

PROJECTS = [
    {"name": "منبع تغذیه سوئیچینگ 12V/5A", "code": "PSU-12V5A",
     "description": "برد تغذیه سوئیچینگ کاهنده با خروجی 12 ولت 5 آمپر و رگولاتور خطی 5 ولت",
     "core": ["LM2596S", "7805", "XL6009", "HER208", "SS34", "1N5819",
              "خازن الکترولیت 1000µF", "خازن الکترولیت 470µF", "خازن MLCC 100nF",
              "سلف SMD 100µH", "LED-5MM-G", "KF301-2P", "Fuse-5x20", "HDR-1x4-S",
              "مقاومت 10kΩ 0805", "مقاومت 4.7kΩ 0805", "خازن MLCC 10µF", "SS14"]},
    {"name": "برد کنترل دما با ESP32", "code": "ESP32-TEMP",
     "description": "کنترلر دما با ESP32، نمایشگر OLED و ساعت دقیق DS3231",
     "core": ["ESP32-WROOM-32E", "OLED096", "AMS1117-3.3", "DS3231SN",
              "خازن MLCC 100nF", "خازن MLCC 10µF", "مقاومت 4.7kΩ 0603", "مقاومت 10kΩ 0603",
              "LED-RGB-5MM", "JSTXH-4P", "USB-C", "HDR-1x8-S", "HDR-1x6-S",
              "خازن MLCC 1µF", "SS14", "PC817C"]},
    {"name": "درایور موتور DC با L298N", "code": "L298N-DRV",
     "description": "برد درایور دو کاناله موتور DC تا 2 آمپر با دیود هرزگرد و نشانگر LED",
     "core": ["L298N", "ULN2003APG", "1N4007", "TIP120", "TIP125",
              "خازن الکترولیت 2200µF", "خازن الکترولیت 470µF", "خازن MLCC 100nF",
              "LED-5MM-R", "LED-5MM-G", "KF301-2P", "KF301-3P",
              "HDR-1x6-S", "مقاومت 2.2kΩ 0805", "مقاومت 1kΩ 0805", "مقاومت 10kΩ", "SS34"]},
    {"name": "ساعت دیجیتال با سون‌سگمنت", "code": "CLOCK-7SEG",
     "description": "ساعت دیجیتال 4 رقمی با ATmega328P و شیفت رجیستر 74HC595",
     "core": ["ATmega328P-PU", "DS3231SN", "5641BS", "74HC595", "BC547B",
              "مقاومت 220Ω", "مقاومت 10kΩ", "خازن MLCC 100nF", "خازن MLCC 10µF",
              "AMS1117-5.0", "DC-021", "HDR-1x6-S", "LED-5MM-R",
              "خازن MLCC 1nF", "1N4148"]},
    {"name": "شارژر باتری لیتیومی TP4056", "code": "TP4056-CHG",
     "description": "ماژول شارژ باتری تک‌سل لیتیومی با محافظ DW01A و خروجی USB",
     "core": ["TP4056", "DW01A", "8205A", "LED-0603-R", "LED-0805-G",
              "مقاومت 1kΩ 0603", "مقاومت 1.2kΩ 0603", "خازن MLCC 1µF", "خازن MLCC 10µF",
              "JSTPH-2P", "Micro-USB", "SS14", "1N5819", "HDR-1x2-S"]},
]

# per-leaf-category fill quotas (leaf name -> lines); every leaf appears.
FILL = [("مقاومت‌ها", 26, "R"), ("خازن‌ها", 26, "C"), ("سلف‌ها", 10, "L"),
        ("کانکتورها", 16, "J"), ("ترانزیستورها", 12, "Q"), ("دیودها", 12, "D"),
        ("آی‌سی‌ها", 12, "U"), ("LED و اپتوالکترونیک", 10, "LED")]


def do_seed(db_path):
    session = load_state(db_path)
    row, d = read_state(session)
    before = snap(d)
    if len(d.get("parts", [])) < 800:
        print("WARNING: demo parts not found — run seed_demo_electronics.py --seed first")
    if MANIFEST.exists():
        print("projects already seeded — use --clear-projects first")
        return
    for k in ("projects", "prjItems"):
        d.setdefault(k, [])
    taken = set()
    for arr in ("tree", "parts", "pallets", "palGroups", "projects", "prjItems",
                "reservations", "batches", "logs"):
        for x in d.get(arr, []):
            if isinstance(x, dict) and x.get("id") is not None:
                taken.add(x["id"])
    by_code = {}
    for p in d["parts"]:
        by_code.setdefault(p.get("stockCode"), p)

    def find_core(matcher):
        if matcher in by_code:
            return by_code[matcher]
        # progressively loosen: "مقاومت 10kΩ 0805" -> "مقاومت 10kΩ" -> "مقاومت"
        toks = matcher.split()
        for n in range(len(toks), 0, -1):
            sub = " ".join(toks[:n])
            for p in d["parts"]:
                if sub in (p.get("stockCode") or "") or sub in (p.get("name") or ""):
                    return p
        return None
    by_cat = {}
    for p in d["parts"]:
        by_cat.setdefault(p.get("locationId"), []).append(p)
    cat_by_name = {}
    def find_cat(tree, name):
        for c in tree:
            if c.get("name") == name:
                return c["id"]
        return None
    for leaf, _, _ in FILL:
        cid = find_cat(d["tree"], leaf)
        if cid is None:
            print(f"WARNING: category missing: {leaf}")
        cat_by_name[leaf] = cid

    backup = BACKUP_DIR / f"inventory-proj-{main.server_now().strftime('%Y%m%d-%H%M%S')}.db"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(db_path, backup)
    print("backup:", backup)

    proj_ids, item_ids = [], []
    for spec in PROJECTS:
        pr = {"id": new_id(taken), "name": spec["name"],
              "description": spec["description"],
              "createdAt": main.server_now().isoformat()}
        d["projects"].append(pr)
        proj_ids.append(pr["id"])
        used, n = set(), [0]

        def add(part, qty, note=""):
            if part is None or part["id"] in used or n[0] >= TOTAL_LINES:
                return
            used.add(part["id"])
            it = {"id": new_id(taken), "prjId": pr["id"],
                  "partId": part["id"], "qty": qty, "note": note}
            d["prjItems"].append(it)
            item_ids.append(it["id"])
            n[0] += 1

        for matcher in spec["core"]:
            p = find_core(matcher)
            if p is None:
                print(f"  core missing in stock: {matcher}")
                continue
            add(p, rng.randint(2, 20))
        for leaf, quota, des in FILL:
            cid = cat_by_name.get(leaf)
            pool = [p for p in by_cat.get(cid, []) if p["id"] not in used] if cid else []
            rng.shuffle(pool)
            for i, p in enumerate(pool[:quota]):
                add(p, rng.randint(1, 50), note=f"{des}{101 + i}")
        print(f"  {spec['name']}: {n[0]} lines")

    row.data = json.dumps(d, ensure_ascii=False)
    row.version = (row.version or 0) + 1
    row.updated_at = main.server_now()
    session.add(main.Log(user="seed", action_type="seed_projects",
                         details=f"Seeded {len(proj_ids)} demo projects"))
    assert_frozen(before, snap(d),
                  ("tree", "parts", "pallets", "palGroups", "logs",
                   "reservations", "batches"), "seed-projects")
    session.commit()
    MANIFEST.write_text(json.dumps(
        {"projectIds": proj_ids, "itemIds": item_ids}, indent=1), encoding="utf-8")
    print(f"seeded {len(proj_ids)} projects, {len(item_ids)} BOM lines; version now {row.version}")


def do_clear(db_path):
    if not MANIFEST.exists():
        print("nothing to clear")
        return
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    session = load_state(db_path)
    row, d = read_state(session)
    before = snap(d)
    items = set(m["itemIds"])
    before_count = len(d["prjItems"])
    d["prjItems"] = [i for i in d["prjItems"] if i.get("id") not in items]
    d["projects"] = [p for p in d["projects"] if p.get("id") not in set(m["projectIds"])]
    assert_frozen(before, snap(d),
                  ("tree", "parts", "pallets", "palGroups", "logs",
                   "reservations", "batches"), "clear-projects")
    row.data = json.dumps(d, ensure_ascii=False)
    row.version = (row.version or 0) + 1
    row.updated_at = main.server_now()
    session.add(main.Log(user="seed", action_type="seed_projects_clear",
                         details=f"Cleared {before_count - len(d['prjItems'])} BOM lines"))
    session.commit()
    MANIFEST.unlink()
    print(f"cleared {before_count - len(d['prjItems'])} BOM lines; version now {row.version}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", action="store_true")
    ap.add_argument("--clear-projects", action="store_true")
    ap.add_argument("--db", default=str(ROOT / "app" / "inventory.db"))
    a = ap.parse_args()
    if a.clear_projects:
        do_clear(a.db)
    else:
        do_seed(a.db)
