#!/usr/bin/env python3
"""Seed realistic demo electronics data into inventory.db (or remove it).

Creates a standard category tree, ~750 parts with correct packages/specs,
and pallets. Part numbers follow manufacturer catalog series
(Yageo RC, Samsung CL, Bourns SRR, JST-XH, ...); prices/stock are
plausible demo values, NOT live seller data.

Usage (run from inventory_backend/):
    venv\\Scripts\\python.exe tools\\seed\\seed_demo_electronics.py --seed
    venv\\Scripts\\python.exe tools\\seed\\seed_demo_electronics.py --clear-demo
"""
import argparse
import json
import os
import random
import shutil
import sys
import uuid
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
os.chdir(ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import main  # noqa: E402  (reuses SessionLocal/AppState/Log/server_now)
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

SEED_DIR = Path(__file__).resolve().parent
MANIFEST = SEED_DIR / "demo_manifest.json"
BACKUP_DIR = SEED_DIR / "backups"
RUN_TAG = "ELEC1"

random.seed(20261016)

SELLERS = ["Digikey", "Mouser", "LCSC", "Farnell", "TME"]


def new_id(taken):
    while True:
        i = "d" + uuid.uuid4().hex[:10]
        if i not in taken:
            taken.add(i)
            return i


def buy_date():
    y = random.choice([2024, 2024, 2025, 2025, 2025, 2026])
    m = random.randint(1, 12 if y < 2026 else 10)
    d = random.randint(1, 28)
    return f"{y:04d}-{m:02d}-{d:02d}"


def qty():
    r = random.random()
    if r < 0.08:
        return 0
    if r < 0.6:
        return random.randint(5, 120)
    return random.randint(120, 500)


def make_part(taken, codes, *, stock, name, value, cat, pallet, attrs,
              unit="عدد", price=None, source=None):
    code = stock
    n = 2
    while code in codes:
        code = f"{stock}-{n}"
        n += 1
    codes.add(code)
    return {
        "id": new_id(taken), "stockCode": code, "name": name, "value": value,
        "locationId": cat, "palletId": pallet if random.random() > 0.1 else None,
        "qty": qty(), "unit": unit, "buyDate": buy_date(),
        "source": source or random.choice(SELLERS),
        "price": price if price is not None else random.randint(5, 90) * 100,
        "note": "", "attrs": attrs,
    }


# ---------- value helpers ----------
def fmt_ohm(v):
    if v >= 1e6:
        return f"{v / 1e6:g}MΩ"
    if v >= 1e3:
        return f"{v / 1e3:g}kΩ"
    return f"{v:g}Ω"


E24 = [1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6,
       3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1]


def r_code(base, dec):
    if dec == 0:
        return str(base).replace(".", "R")
    return f"{int(round(base * 10))}{dec - 1}"


def fmt_cap(pf):
    if pf >= 1e6:
        return f"{pf / 1e6:g}µF"
    if pf >= 1e3:
        return f"{pf / 1e3:g}nF"
    return f"{pf:g}pF"


def fmt_ind(uh):
    if uh >= 1000:
        return f"{uh / 1000:g}mH"
    return f"{uh:g}µH"


# ---------- builders (each ~100-200 parts) ----------
def build_resistors(taken, codes, cat, pallet):
    out = []
    pkgs = [("0402", "1/16W", "0.031W"), ("0603", "1/10W", "0.1W"),
            ("0805", "1/8W", "0.125W"), ("1206", "1/4W", "0.25W")]
    i = 0
    while len(out) < 128:
        base = random.choice(E24)
        dec = random.randint(0, 5)
        ohms = round(base * (10 ** dec), 3)
        pkg, pwr, watts = random.choice(pkgs)
        tol = random.choice(["±1%", "±1%", "±5%"])
        typ = "Thin Film" if tol == "±1%" else "Thick Film"
        code = r_code(base, dec)
        tc = "F" if tol == "±1%" else "J"
        mpn = f"RC{pkg}{tc}-{code}L"
        out.append(make_part(
            taken, codes, stock=f"R-{pkg}-{code}", name=f"مقاومت {fmt_ohm(ohms)} {pkg} — {mpn}",
            value=fmt_ohm(ohms), cat=cat, pallet=pallet,
            attrs={"مقاومت": fmt_ohm(ohms), "تلرانس": tol, "توان": watts,
                   "پکیج": pkg, "نوع": typ, "سری": "E24"},
            price=random.randint(5, 30) * 100))
        i += 1
    for _ in range(14):  # through-hole metal film
        base = random.choice(E24)
        dec = random.randint(1, 4)
        ohms = round(base * (10 ** dec), 3)
        mpn = f"MF1/4W-{r_code(base, dec)}F"
        out.append(make_part(
            taken, codes, stock=f"R-AX-{r_code(base, dec)}", name=f"مقاومت {fmt_ohm(ohms)} 1/4W — {mpn}",
            value=fmt_ohm(ohms), cat=cat, pallet=pallet,
            attrs={"مقاومت": fmt_ohm(ohms), "تلرانس": "±1%", "توان": "0.25W",
                   "پکیج": "Axial", "نوع": "Metal Film", "سری": "E24"},
            price=random.randint(8, 25) * 100))
    for w, pr in [(5, 18000), (5, 22000), (10, 35000), (3, 12000),
                  (5, 15000), (10, 42000), (5, 20000), (2, 9000)]:
        ohms = random.choice([10, 22, 47, 100, 220, 470, 1000, 2200, 4700])
        out.append(make_part(
            taken, codes, stock=f"R-WW-{ohms}-{w}W", name=f"مقاومت وایروند {fmt_ohm(ohms)} {w}W",
            value=fmt_ohm(ohms), cat=cat, pallet=pallet,
            attrs={"مقاومت": fmt_ohm(ohms), "تلرانس": "±5%", "توان": f"{w}W",
                   "پکیج": "Axial", "نوع": "Wirewound", "سری": "—"}, price=pr))
    return out


def build_capacitors(taken, codes, cat, pallet):
    out = []
    sizes = [("0402", "CL05"), ("0603", "CL10"), ("0805", "CL21"), ("1206", "CL31")]
    diel = [("C0G", "±5%"), ("X7R", "±10%"), ("X5R", "±10%"), ("X7R", "±10%")]
    pf_vals = [10, 22, 47, 100, 220, 470, 1000, 2200, 4700, 10000, 22000, 47000,
               100000, 220000, 470000, 1000000, 2200000, 4700000, 10000000,
               22000000, 47000000, 100000000]
    volts = ["6.3V", "10V", "16V", "25V", "50V", "100V"]
    while len(out) < 80:
        pf = random.choice(pf_vals)
        pkg, pre = random.choice(sizes)
        dl, tol = random.choice(diel)
        v = random.choice(volts[1:] if pf >= 1000000 else volts)
        cap3 = f"{int(pf):03d}"[-3:] if pf < 100000000 else "107"
        mpn = f"{pre}{dl[0]}{cap3}K{v.replace('V', '')}8NNNC"
        out.append(make_part(
            taken, codes, stock=f"C-{pkg}-{cap3}-{v}", name=f"خازن MLCC {fmt_cap(pf)} {v} {pkg} — {mpn}",
            value=fmt_cap(pf), cat=cat, pallet=pallet,
            attrs={"ظرفیت": fmt_cap(pf), "ولتاژ": v, "نوع": "MLCC",
                   "دی‌الکتریک": dl, "تلرانس": tol, "پکیج": pkg},
            price=random.randint(8, 50) * 100))
    el_vals = [(1, "4x7"), (2.2, "4x7"), (4.7, "5x11"), (10, "5x11"), (22, "5x11"),
               (33, "6.3x11"), (47, "6.3x11"), (100, "8x12"), (220, "8x12"),
               (330, "10x12.5"), (470, "10x16"), (1000, "10x20"), (2200, "12.5x20"),
               (4700, "16x25")]
    for _ in range(40):
        uf, dim = random.choice(el_vals)
        v = random.choice(["10V", "16V", "25V", "35V", "50V", "63V", "100V"])
        brand = random.choice(["Rubycon YXF", "Nichicon UES", "Panasonic FC"])
        out.append(make_part(
            taken, codes, stock=f"CE-{int(uf * 10)}-{v}", name=f"خازن الکترولیت {uf:g}µF {v} — {brand}",
            value=f"{uf:g}µF", cat=cat, pallet=pallet,
            attrs={"ظرفیت": f"{uf:g}µF", "ولتاژ": v, "نوع": "Electrolytic",
                   "دما": "105°C", "ابعاد": f"{dim}mm"},
            price=random.randint(30, 250) * 100))
    for _ in range(15):
        nf = random.choice([10, 22, 47, 100, 220, 470])
        v = random.choice(["63V", "100V", "275VAC", "400V"])
        out.append(make_part(
            taken, codes, stock=f"CF-{nf}n-{v}", name=f"خازن فیلم {nf}nF {v} — WIMA MKS",
            value=f"{nf}nF", cat=cat, pallet=pallet,
            attrs={"ظرفیت": f"{nf}nF", "ولتاژ": v, "نوع": "Film",
                   "تلرانس": "±5%", "پکیج": "Radial"},
            price=random.randint(20, 80) * 100))
    for _ in range(15):
        uf = random.choice([1, 2.2, 4.7, 10, 22, 47, 100])
        v = random.choice(["6.3V", "10V", "16V", "25V"])
        case = random.choice(["CASE-A", "CASE-B", "CASE-C"])
        out.append(make_part(
            taken, codes, stock=f"CT-{uf}-{v}", name=f"خازن تانتال {uf:g}µF {v} {case}",
            value=f"{uf:g}µF", cat=cat, pallet=pallet,
            attrs={"ظرفیت": f"{uf:g}µF", "ولتاژ": v, "نوع": "Tantalum",
                   "پکیج": case}, price=random.randint(40, 150) * 100))
    return out


def build_inductors(taken, codes, cat, pallet):
    out = []
    fam = [("SRR1208", "12x12mm"), ("SRR1260", "12x12mm"), ("SDR1806", "18x18mm"),
           ("SRN6045", "6x6mm"), ("LQH3NP", "3x3mm")]
    vals = [1, 1.5, 2.2, 3.3, 4.7, 6.8, 10, 15, 22, 33, 47, 68, 100, 150,
            220, 330, 470, 680, 1000]
    while len(out) < 60:
        uh = random.choice(vals)
        pre, dim = random.choice(fam)
        code3 = f"{int(uh):03d}"[-3:] if uh < 1000 else "102"
        amps = round(random.choice([0.3, 0.5, 0.8, 1.2, 1.8, 2.5, 3.5, 5.0]), 1)
        dcr = round(random.uniform(0.01, 1.5), 3)
        mpn = f"{pre}-{code3}M"
        out.append(make_part(
            taken, codes, stock=f"L-{pre}-{code3}", name=f"سلف SMD {fmt_ind(uh)} {amps}A — Bourns {mpn}",
            value=fmt_ind(uh), cat=cat, pallet=pallet,
            attrs={"اندوکتانس": fmt_ind(uh), "جریان نامی": f"{amps}A",
                   "DCR": f"{dcr}Ω", "نوع": "SMD Power", "پکیج": dim},
            price=random.randint(50, 600) * 100))
    for _ in range(20):
        uh = random.choice([10, 22, 47, 100, 220, 470, 1000])
        out.append(make_part(
            taken, codes, stock=f"LA-{uh}", name=f"سلف سیم‌پیچ {fmt_ind(uh)} محوری",
            value=fmt_ind(uh), cat=cat, pallet=pallet,
            attrs={"اندوکتانس": fmt_ind(uh), "جریان نامی": "0.5A",
                   "DCR": "0.8Ω", "نوع": "Wirewound", "پکیج": "Axial"},
            price=random.randint(30, 120) * 100))
    for _ in range(20):
        z = random.choice([60, 120, 600, 1000, 2200])
        pkg = random.choice(["0402", "0603", "0805", "1206"])
        out.append(make_part(
            taken, codes, stock=f"FB-{pkg}-{z}", name=f"فریت بید {z}Ω@100MHz {pkg} — Murata BLM",
            value=f"{z}Ω", cat=cat, pallet=pallet,
            attrs={"امپدانس": f"{z}Ω@100MHz", "جریان نامی": "0.5A",
                   "DCR": "0.1Ω", "نوع": "Ferrite Bead", "پکیج": pkg},
            price=random.randint(10, 40) * 100))
    return out


def build_connectors(taken, codes, cat, pallet):
    out = []
    for pins in [2, 3, 4, 5, 6, 8, 10, 12, 16, 20, 24, 30, 36, 40]:
        for ang, suffix in [("صاف", "S"), ("زاویه‌دار", "A")]:
            if len(out) >= 30:
                break
            out.append(make_part(
                taken, codes, stock=f"HDR-1x{pins}-{suffix}",
                name=f"پین هدر 2.54mm 1x{pins} {ang}", value=f"1x{pins}",
                cat=cat, pallet=pallet,
                attrs={"نوع": "Pin Header", "گام": "2.54mm",
                       "تعداد پین": str(pins), "جهت": ang},
                price=random.randint(10, 60) * 100))
    for pins in [4, 6, 8, 10, 12, 16, 20, 24, 30, 40]:
        out.append(make_part(
            taken, codes, stock=f"HDR-2x{pins}",
            name=f"پین هدر 2.54mm 2x{pins} صاف", value=f"2x{pins}",
            cat=cat, pallet=pallet,
            attrs={"نوع": "Pin Header", "گام": "2.54mm",
                   "تعداد پین": str(pins * 2), "جهت": "صاف"},
            price=random.randint(20, 120) * 100))
    for pins in [2, 3, 4, 5, 6, 7, 8]:
        out.append(make_part(
            taken, codes, stock=f"JSTXH-{pins}P",
            name=f"کانکتور JST-XH 2.5mm {pins}P", value=f"{pins}P",
            cat=cat, pallet=pallet,
            attrs={"نوع": "JST-XH", "گام": "2.5mm",
                   "تعداد پین": str(pins)}, price=random.randint(15, 45) * 100))
    for pins in [2, 3, 4, 5, 6]:
        out.append(make_part(
            taken, codes, stock=f"JSTPH-{pins}P",
            name=f"کانکتور JST-PH 2.0mm {pins}P", value=f"{pins}P",
            cat=cat, pallet=pallet,
            attrs={"نوع": "JST-PH", "گام": "2.0mm",
                   "تعداد پین": str(pins)}, price=random.randint(12, 35) * 100))
    usb = [("USB-A ماده", "USB-A Female", 9000), ("USB-B ماده", "USB-B Female", 11000),
           ("Micro-USB ماده", "Micro-USB Female", 8000), ("USB-C 16P ماده", "USB-C 16P Female", 25000),
           ("Mini-USB ماده", "Mini-USB Female", 10000), ("USB-A نر کابلی", "USB-A Male", 6000)]
    for fa, en, pr in usb:
        out.append(make_part(
            taken, codes, stock="USB-" + en.split()[0],
            name=f"کانکتور {fa} — {en}", value=en, cat=cat, pallet=pallet,
            attrs={"نوع": "USB", "تعداد پین": "4" if "USB-C" not in en else "16"},
            price=pr))
    for fa, en, pr in [("جک DC 5.5x2.1", "DC-021", 12000), ("جک DC 5.5x2.5", "DC-025", 12000),
                       ("ترمینال KF301 2P", "KF301-2P", 9000), ("ترمینال KF301 3P", "KF301-3P", 13000),
                       ("ترمینال KF128 2P", "KF128-2P", 15000), ("SMA ماده", "SMA-F", 35000),
                       ("SMA نر", "SMA-M", 30000), ("BNC ماده", "BNC-F", 45000),
                       ("RJ45 8P8C", "RJ45", 18000), ("سوکت DIP-8", "DIP-8", 4000),
                       ("سوکت DIP-14", "DIP-14", 5000), ("سوکت DIP-16", "DIP-16", 5500),
                       ("سوکت DIP-20", "DIP-20", 7000), ("سوکت DIP-28", "DIP-28", 9000),
                       ("سوکت DIP-40", "DIP-40", 12000), ("فیش موزی 4mm قرمز", "Banana-R", 8000),
                       ("فیش موزی 4mm مشکی", "Banana-B", 8000)]:
        out.append(make_part(
            taken, codes, stock=en, name=f"{fa} — {en}", value=en,
            cat=cat, pallet=pallet, attrs={"نوع": fa.split()[0]}, price=pr))
    for pins in [10, 16, 20, 24, 30, 40]:
        out.append(make_part(
            taken, codes, stock=f"FFC05-{pins}P",
            name=f"کانکتور FFC 0.5mm {pins}P", value=f"{pins}P",
            cat=cat, pallet=pallet,
            attrs={"نوع": "FFC/FPC", "گام": "0.5mm", "تعداد پین": str(pins)},
            price=random.randint(15, 40) * 100))
    for fa, en, pr in [("XT60 نر", "XT60-M", 25000), ("XT60 ماده", "XT60-F", 25000),
                       ("XT30 نر", "XT30-M", 18000), ("DIN کانکتور دین", "DS1033", 12000),
                       ("هوزینگ دوبونت 1x2", "Dupont-1x2", 3000), ("هوزینگ دوبونت 1x3", "Dupont-1x3", 3500),
                       ("هوزینگ دوبونت 1x4", "Dupont-1x4", 4000), ("هوزینگ دوبونت 1x6", "Dupont-1x6", 5000),
                       ("هوزینگ دوبونت 1x8", "Dupont-1x8", 6000),
                       ("باکس هدر IDC 2x5", "IDC-2x5", 15000), ("باکس هدر IDC 2x8", "IDC-2x8", 18000),
                       ("سوکت microSD", "microSD-holder", 22000), ("سوکت SD", "SD-holder", 28000),
                       ("جاباتری CR2032", "CR2032-holder", 12000),
                       ("جافیوز 5x20", "Fuse-5x20", 9000),
                       ("DB9 نر", "DB9-M", 15000), ("DB9 ماده", "DB9-F", 15000),
                       ("کاور DB9", "DB9-hood", 8000),
                       ("ترمینال پیچی قرمز", "Binding-R", 10000), ("ترمینال پیچی مشکی", "Binding-B", 10000),
                       ("گیره سوسماری قرمز", "Alligator-R", 6000), ("گیره سوسماری مشکی", "Alligator-B", 6000)]:
        out.append(make_part(
            taken, codes, stock=en, name=f"{fa} — {en}", value=en,
            cat=cat, pallet=pallet, attrs={"نوع": fa.split()[0]}, price=pr))
    return out


def build_transistors(taken, codes, cat, pallet):
    specs = [
        ("BC547B", "NPN", "45V", "100mA", "TO-92", 2500), ("BC557B", "PNP", "45V", "100mA", "TO-92", 2500),
        ("2N3904", "NPN", "40V", "200mA", "TO-92", 3000), ("2N3906", "PNP", "40V", "200mA", "TO-92", 3000),
        ("2N2222A", "NPN", "40V", "800mA", "TO-18", 6000), ("P2N2222A", "NPN", "40V", "600mA", "TO-92", 4500),
        ("S8050", "NPN", "25V", "500mA", "SOT-23", 1500), ("S8550", "PNP", "25V", "500mA", "SOT-23", 1500),
        ("MMBT3904", "NPN", "40V", "200mA", "SOT-23", 1200), ("MMBT3906", "PNP", "40V", "200mA", "SOT-23", 1200),
        ("BC817-40", "NPN", "45V", "500mA", "SOT-23", 1800), ("BC807-40", "PNP", "45V", "500mA", "SOT-23", 1800),
        ("MPSA42", "NPN", "300V", "500mA", "TO-92", 5000), ("MPSA92", "PNP", "300V", "500mA", "TO-92", 5000),
        ("TIP31C", "NPN", "100V", "3A", "TO-220", 18000), ("TIP32C", "PNP", "100V", "3A", "TO-220", 18000),
        ("TIP41C", "NPN", "100V", "6A", "TO-220", 22000), ("TIP42C", "PNP", "100V", "6A", "TO-220", 22000),
        ("TIP120", "NPN Darlington", "60V", "5A", "TO-220", 25000),
        ("TIP125", "PNP Darlington", "60V", "5A", "TO-220", 25000),
        ("BD139", "NPN", "80V", "1.5A", "TO-126", 12000), ("BD140", "PNP", "80V", "1.5A", "TO-126", 12000),
        ("2SC5200", "NPN", "230V", "15A", "TO-3P", 65000), ("2SA1943", "PNP", "230V", "15A", "TO-3P", 65000),
        ("MJE13003", "NPN", "400V", "1.5A", "TO-220", 15000),
        ("IRFZ44N", "N-Channel MOSFET", "55V", "49A", "TO-220", 35000),
        ("IRF540N", "N-Channel MOSFET", "100V", "33A", "TO-220", 38000),
        ("IRLZ44N", "N-Channel MOSFET", "55V", "47A", "TO-220", 40000),
        ("IRFP460", "N-Channel MOSFET", "500V", "20A", "TO-247", 85000),
        ("2N7000", "N-Channel MOSFET", "60V", "200mA", "TO-92", 6000),
        ("2N7002", "N-Channel MOSFET", "60V", "300mA", "SOT-23", 3500),
        ("AO3400", "N-Channel MOSFET", "30V", "5.8A", "SOT-23", 5000),
        ("AO3401", "P-Channel MOSFET", "30V", "4A", "SOT-23", 5500),
        ("SI2302", "N-Channel MOSFET", "20V", "2.8A", "SOT-23", 4000),
        ("BC847B", "NPN", "45V", "100mA", "SOT-23", 1200),
        ("BC847C", "NPN", "45V", "100mA", "SOT-23", 1200),
        ("BC857B", "PNP", "45V", "100mA", "SOT-23", 1200),
        ("MMBT2222A", "NPN", "40V", "600mA", "SOT-23", 2000),
        ("BSS138", "N-Channel MOSFET", "50V", "200mA", "SOT-23", 3500),
        ("BSS84", "P-Channel MOSFET", "50V", "130mA", "SOT-23", 3500),
        ("IRLML2502", "N-Channel MOSFET", "20V", "4.2A", "SOT-23", 6000),
        ("IRLML6402", "P-Channel MOSFET", "20V", "3.7A", "SOT-23", 6500),
        ("DMP1045U", "P-Channel MOSFET", "20V", "4.2A", "SOT-23", 6000),
    ]
    out = []
    for mpn, typ, vv, cc, pkg, pr in specs:
        for _ in range(random.choice([1, 2, 2, 3])):
            out.append(make_part(
                taken, codes, stock=mpn, name=f"ترانزیستور {mpn} ({typ})", value=mpn,
                cat=cat, pallet=pallet,
                attrs={"نوع": typ, "ولتاژ": vv, "جریان": cc,
                       "پکیج": pkg}, price=pr + random.randint(-500, 500)))
    return out


def build_diodes(taken, codes, cat, pallet):
    specs = [
        ("1N4001", "Rectifier", "50V", "1A", "DO-41", 1200), ("1N4002", "Rectifier", "100V", "1A", "DO-41", 1200),
        ("1N4003", "Rectifier", "200V", "1A", "DO-41", 1300), ("1N4004", "Rectifier", "400V", "1A", "DO-41", 1300),
        ("1N4005", "Rectifier", "600V", "1A", "DO-41", 1400), ("1N4006", "Rectifier", "800V", "1A", "DO-41", 1500),
        ("1N4007", "Rectifier", "1000V", "1A", "DO-41", 1500), ("1N5408", "Rectifier", "1000V", "3A", "DO-201", 3500),
        ("6A10", "Rectifier", "1000V", "6A", "R-6", 8000),
        ("1N4148", "Switching", "100V", "200mA", "DO-35", 800),
        ("1N5817", "Schottky", "20V", "1A", "DO-41", 2500), ("1N5818", "Schottky", "30V", "1A", "DO-41", 2500),
        ("1N5819", "Schottky", "40V", "1A", "DO-41", 2500),
        ("SS14", "Schottky", "40V", "1A", "SMA", 2000), ("SS24", "Schottky", "40V", "2A", "SMA", 2800),
        ("SS34", "Schottky", "40V", "3A", "SMC", 3500), ("SS54", "Schottky", "40V", "5A", "SMC", 4500),
        ("FR107", "Fast Recovery", "1000V", "1A", "DO-41", 2000),
        ("FR207", "Fast Recovery", "1000V", "2A", "DO-15", 3000),
        ("HER108", "Fast Recovery", "1000V", "1A", "DO-41", 2200),
        ("HER208", "Fast Recovery", "1000V", "2A", "DO-15", 3200),
        ("UF4007", "Ultrafast", "1000V", "1A", "DO-41", 2500),
        ("SMBJ5.0A", "TVS", "5V", "600W", "SMB", 6000), ("SMBJ12A", "TVS", "12V", "600W", "SMB", 6000),
        ("SMBJ24A", "TVS", "24V", "600W", "SMB", 6500),
        ("P6KE6.8A", "TVS", "6.8V", "600W", "DO-15", 5000), ("P6KE15A", "TVS", "15V", "600W", "DO-15", 5000),
        ("LL4148", "Switching", "100V", "200mA", "MiniMELF", 1500),
        ("1N4148W", "Switching", "100V", "150mA", "SOD-123", 1000),
        ("MMBD4148", "Switching", "100V", "200mA", "SOT-23", 1800),
        ("M1", "Rectifier", "1000V", "1A", "SMA", 2200), ("S1M", "Rectifier", "1000V", "1A", "SMA", 2200),
        ("ES1J", "Ultrafast", "600V", "1A", "SMA", 2800),
        ("SK34", "Schottky", "40V", "3A", "SMC", 3800),
        ("BAT54", "Schottky", "30V", "200mA", "SOT-23", 2000),
        ("BAT54A", "Schottky Dual", "30V", "200mA", "SOT-23", 2200),
        ("BAT54C", "Schottky Dual", "30V", "200mA", "SOT-23", 2200),
        ("BAT54S", "Schottky Dual", "30V", "200mA", "SOT-23", 2200),
        ("MMSZ3V3T1G", "Zener", "3.3V", "500mW", "SOD-123", 1500),
        ("MMSZ5V1T1G", "Zener", "5.1V", "500mW", "SOD-123", 1500),
        ("MMSZ12T1G", "Zener", "12V", "500mW", "SOD-123", 1500),
        ("MMSZ24T1G", "Zener", "24V", "500mW", "SOD-123", 1500),
        ("BZT52C3V3", "Zener", "3.3V", "500mW", "SOD-123", 1500),
        ("BZT52C5V1", "Zener", "5.1V", "500mW", "SOD-123", 1500),
        ("DB107S", "Bridge", "1000V", "1A", "DB-S", 8000),
        ("KBP210", "Bridge", "1000V", "2A", "KBP", 12000),
        ("KBP310", "Bridge", "1000V", "3A", "KBP", 15000),
        ("GBU406", "Bridge", "600V", "4A", "GBU", 25000),
        ("MB6S", "Bridge", "600V", "0.5A", "SOP-4", 6000),
    ]
    jellybean = {"1N4007", "1N4148", "1N5819", "SS14", "SS34", "FR107"}
    out = []
    for mpn, typ, vv, cc, pkg, pr in specs:
        rep = 3 if mpn in jellybean else random.choice([1, 2, 2])
        for _ in range(rep):
            out.append(make_part(
                taken, codes, stock=mpn, name=f"دیود {mpn} ({typ})", value=mpn,
                cat=cat, pallet=pallet,
                attrs={"نوع": typ, "ولتاژ": vv, "جریان": cc, "پکیج": pkg},
                price=pr + random.randint(-200, 200)))
    zeners = [("3.3V", "1N4728A"), ("3.6V", "1N4729A"), ("3.9V", "1N4730A"),
              ("4.3V", "1N4731A"), ("4.7V", "1N4732A"), ("5.1V", "1N4733A"),
              ("5.6V", "1N4734A"), ("6.2V", "1N4735A"), ("9.1V", "1N4739A"),
              ("12V", "1N4742A"), ("15V", "1N4744A"), ("24V", "1N4749A")]
    for zv, mpn in zeners:
        out.append(make_part(
            taken, codes, stock=mpn, name=f"دیود زنر {zv} — {mpn}", value=zv,
            cat=cat, pallet=pallet,
            attrs={"نوع": "Zener", "ولتاژ زنر": zv, "توان": "1W",
                   "پکیج": "DO-41"}, price=random.randint(12, 25) * 100))
    return out


def build_ics(taken, codes, cat, pallet):
    specs = [
        ("NE555P", "Timer", "DIP-8", "4.5-16V", 28000), ("TLC555CP", "Timer", "DIP-8", "2-15V", 35000),
        ("LM358N", "Op-Amp", "DIP-8", "3-32V", 12000), ("LM358D", "Op-Amp", "SOP-8", "3-32V", 9000),
        ("LM324N", "Op-Amp", "DIP-14", "3-32V", 18000), ("LM741CN", "Op-Amp", "DIP-8", "±22V", 15000),
        ("TL071CP", "Op-Amp", "DIP-8", "±18V", 18000), ("TL072CP", "Op-Amp", "DIP-8", "±18V", 20000),
        ("TL074CN", "Op-Amp", "DIP-14", "±18V", 25000), ("TL081CP", "Op-Amp", "DIP-8", "±18V", 18000),
        ("TL082CP", "Op-Amp", "DIP-8", "±18V", 20000), ("LM339N", "Comparator", "DIP-14", "2-36V", 16000),
        ("LM393P", "Comparator", "DIP-8", "2-36V", 12000),
        ("ULN2003APG", "Darlington Array", "DIP-16", "50V", 22000),
        ("ULN2803APG", "Darlington Array", "DIP-18", "50V", 26000),
        ("L293D", "Motor Driver", "DIP-16", "4.5-36V", 55000), ("L298N", "Motor Driver", "Multiwatt-15", "46V", 95000),
        ("7805", "Voltage Regulator", "TO-220", "5V/1A", 15000), ("7809", "Voltage Regulator", "TO-220", "9V/1A", 15000),
        ("7812", "Voltage Regulator", "TO-220", "12V/1A", 15000),
        ("7905", "Voltage Regulator", "TO-220", "-5V/1A", 18000), ("7912", "Voltage Regulator", "TO-220", "-12V/1A", 18000),
        ("LM317T", "Voltage Regulator", "TO-220", "1.2-37V", 20000),
        ("AMS1117-3.3", "Voltage Regulator", "SOT-223", "3.3V/1A", 8000),
        ("AMS1117-5.0", "Voltage Regulator", "SOT-223", "5V/1A", 8000),
        ("74HC00", "Logic", "DIP-14", "2-6V", 9000), ("74HC04", "Logic", "DIP-14", "2-6V", 9000),
        ("74HC08", "Logic", "DIP-14", "2-6V", 9000), ("74HC32", "Logic", "DIP-14", "2-6V", 9000),
        ("74HC74", "Logic", "DIP-14", "2-6V", 10000), ("74HC86", "Logic", "DIP-14", "2-6V", 10000),
        ("74HC138", "Logic", "DIP-16", "2-6V", 12000), ("74HC164", "Logic", "DIP-14", "2-6V", 12000),
        ("74HC165", "Logic", "DIP-16", "2-6V", 14000), ("74HC595", "Logic", "DIP-16", "2-6V", 14000),
        ("74HC573", "Logic", "DIP-20", "2-6V", 15000), ("74HC244", "Logic", "DIP-20", "2-6V", 15000),
        ("CD4017BE", "Logic", "DIP-16", "3-18V", 16000), ("CD4026BE", "Logic", "DIP-16", "3-18V", 18000),
        ("CD4060BE", "Logic", "DIP-16", "3-18V", 18000),
        ("ATmega328P-PU", "MCU", "DIP-28", "1.8-5.5V", 280000),
        ("ATtiny85-20PU", "MCU", "DIP-8", "2.7-5.5V", 150000),
        ("ESP32-WROOM-32E", "WiFi/BT Module", "Module", "3.3V", 380000),
        ("ESP-12F", "WiFi Module", "Module", "3.3V", 180000),
        ("STM32F103C8T6", "MCU", "LQFP-48", "2-3.6V", 220000),
        ("CH340G", "USB-UART", "SOP-16", "3.3/5V", 45000), ("FT232RL", "USB-UART", "SSOP-28", "3.3/5V", 180000),
        ("DS1307+", "RTC", "DIP-8", "5V", 55000), ("DS3231SN", "RTC", "SOP-16", "3.3V", 120000),
        ("24C02", "EEPROM", "DIP-8", "5V", 15000), ("24C256", "EEPROM", "DIP-8", "5V", 25000),
        ("W25Q32", "Flash", "SOP-8", "3.3V", 30000),
        ("PCF8574", "I/O Expander", "DIP-16", "5V", 45000),
        ("ADS1115", "ADC", "MSOP-10", "3.3V", 150000), ("INA219", "Sensor", "SOT-23-8", "3.3V", 130000),
        ("MAX232CPE", "RS232", "DIP-16", "5V", 35000), ("ICL7660CPA", "Charge Pump", "DIP-8", "10V", 40000),
        ("LM2596S", "Buck Regulator", "TO-263", "40V", 55000), ("XL6009", "Boost Regulator", "TO-263", "60V", 60000),
        ("TP4056", "Charger", "SOP-8", "5V", 25000), ("DW01A", "Protection", "SOT23-6", "4.2V", 8000),
        ("8205A", "MOSFET Dual", "SOT23-6", "20V", 10000),
    ]
    out = []
    for mpn, fam, pkg, sup, pr in specs:
        for _ in range(random.choice([1, 2, 2])):
            out.append(make_part(
                taken, codes, stock=mpn, name=f"آی‌سی {mpn} ({fam})", value=mpn,
                cat=cat, pallet=pallet,
                attrs={"خانواده": fam, "پکیج": pkg, "ولتاژ تغذیه": sup},
                price=pr + random.randint(-2000, 2000)))
    return out


def build_leds(taken, codes, cat, pallet):
    specs = [
        ("LED-5MM-R", "LED 5mm قرمز", "Red", "5mm", "2Vf", 1500),
        ("LED-5MM-G", "LED 5mm سبز", "Green", "5mm", "2.2Vf", 1500),
        ("LED-5MM-Y", "LED 5mm زرد", "Yellow", "5mm", "2Vf", 1500),
        ("LED-5MM-B", "LED 5mm آبی", "Blue", "5mm", "3.2Vf", 2500),
        ("LED-5MM-W", "LED 5mm سفید", "White", "5mm", "3.2Vf", 2500),
        ("LED-3MM-R", "LED 3mm قرمز", "Red", "3mm", "2Vf", 1200),
        ("LED-3MM-G", "LED 3mm سبز", "Green", "3mm", "2.2Vf", 1200),
        ("LED-0805-R", "LED 0805 قرمز", "Red", "0805", "2Vf", 800),
        ("LED-0805-G", "LED 0805 سبز", "Green", "0805", "2.2Vf", 800),
        ("LED-0805-B", "LED 0805 آبی", "Blue", "0805", "3.2Vf", 1200),
        ("LED-0603-R", "LED 0603 قرمز", "Red", "0603", "2Vf", 700),
        ("LED-0603-W", "LED 0603 سفید", "White", "0603", "3Vf", 1000),
        ("LED-RGB-5MM", "LED RGB 5mm", "RGB", "5mm", "2-3.2Vf", 4000),
        ("TSAL6200", "LED مادون قرمز 5mm", "IR", "5mm", "1.35Vf", 5000),
        ("5161AS", "سون سگمنت آند مشترک", "Red", "0.56in", "2Vf", 25000),
        ("5161BS", "سون سگمنت کاتد مشترک", "Red", "0.56in", "2Vf", 25000),
        ("PC817C", "اپتوکوپلر PC817", "—", "DIP-4", "CTR 50-600%", 8000),
        ("PC817-SMD", "اپتوکوپلر PC817 SMD", "—", "SOP-4", "CTR 50-600%", 7000),
        ("6N137", "اپتوکوپلر پرسرعت 6N137", "—", "DIP-8", "10Mbit/s", 25000),
        ("LED-10MM-R", "LED 10mm قرمز", "Red", "10mm", "2Vf", 2500),
        ("LED-10MM-G", "LED 10mm سبز", "Green", "10mm", "2.2Vf", 2500),
        ("LED-1206-R", "LED 1206 قرمز", "Red", "1206", "2Vf", 900),
        ("LED-1206-G", "LED 1206 سبز", "Green", "1206", "2.2Vf", 900),
        ("LED-1206-B", "LED 1206 آبی", "Blue", "1206", "3.2Vf", 1300),
        ("LED-1206-Y", "LED 1206 زرد", "Yellow", "1206", "2Vf", 900),
        ("LED-UV-5MM", "LED فرابنفش 5mm", "UV", "5mm", "3.4Vf", 6000),
        ("LED-RGB-SLOW", "LED RGB چشمک‌زن 5mm", "RGB", "5mm", "3.2Vf", 5000),
        ("3361AS", "سون سگمنت 0.36in آند مشترک", "Red", "0.36in", "2Vf", 22000),
        ("3361BS", "سون سگمنت 0.36in کاتد مشترک", "Red", "0.36in", "2Vf", 22000),
        ("5641AS", "سون سگمنت 4رقمی آند مشترک", "Red", "0.56in", "2Vf", 55000),
        ("5641BS", "سون سگمنت 4رقمی کاتد مشترک", "Red", "0.56in", "2Vf", 55000),
        ("BAR10-R", "LED خطی 10تایی قرمز", "Red", "10-seg", "2Vf", 18000),
        ("BAR10-G", "LED خطی 10تایی سبز", "Green", "10-seg", "2.2Vf", 18000),
        ("1088AS", "دات‌ماتریکس 8x8", "Red", "8x8", "2Vf", 45000),
        ("WS2812B", "LED آدرس‌پذیر WS2812B", "RGB", "5050", "5V", 9000),
        ("WS2812B-STRIP", "نوار LED WS2812B متری 30LED", "RGB", "Strip", "5V", 280000),
        ("OLED096", "نمایشگر OLED 0.96in SSD1306", "White/Blue", "Module", "3.3V", 320000),
        ("TLP521-1", "اپتوکوپلر TLP521", "—", "DIP-4", "CTR 50-600%", 9000),
        ("TLP521-4", "اپتوکوپلر چهارتایی TLP521", "—", "DIP-16", "CTR 50-600%", 28000),
        ("MOC3021", "اپتوترایاک MOC3021", "—", "DIP-6", "400V", 18000),
        ("MOC3041", "اپتوترایاک MOC3041", "—", "DIP-6", "400V", 20000),
        ("4N25", "اپتوکوپلر 4N25", "—", "DIP-6", "CTR 20%", 12000),
        ("4N35", "اپتوکوپلر 4N35", "—", "DIP-6", "CTR 100%", 12000),
        ("H11AA1", "اپتوکوپلر H11AA1", "—", "DIP-6", "AC input", 15000),
        ("TSOP4838", "گیرنده مادون قرمز 38kHz", "IR", "DIP-3", "38kHz", 12000),
        ("VS1838B", "گیرنده مادون قرمز VS1838B", "IR", "DIP-3", "38kHz", 10000),
        ("PT333-3C", "فتوترانزیستور 5mm", "IR", "5mm", "940nm", 5000),
        ("GL5516", "فتوسل LDR", "—", "5mm", "5-10kΩ", 4000),
        ("GL5528", "فتوسل LDR", "—", "5mm", "10-20kΩ", 4000),
        ("TLP281-1", "اپتوکوپلر TLP281", "—", "DIP-4", "CTR 50-600%", 9000),
        ("LTV-817S", "اپتوکوپلر SMD LTV-817", "—", "SOP-4", "CTR 50-600%", 7000),
        ("MOC3023", "اپتوترایاک MOC3023", "—", "DIP-6", "400V", 18000),
        ("MOC3083", "اپتوترایاک MOC3083", "—", "DIP-6", "800V", 22000),
        ("6N136", "اپتوکوپلر پرسرعت 6N136", "—", "DIP-8", "1Mbit/s", 20000),
        ("H11L1", "اپتوکوپلر خروجی لاجیک H11L1", "—", "DIP-6", "1MHz", 18000),
        ("LED-8MM-R", "LED 8mm قرمز", "Red", "8mm", "2Vf", 2000),
        ("LED-8MM-G", "LED 8mm سبز", "Green", "8mm", "2.2Vf", 2000),
        ("LED-FLASH-R", "LED چشمک‌زن 5mm قرمز", "Red", "5mm", "3.5Vf", 4000),
        ("2381AS", "سون سگمنت 0.28in آند مشترک", "Red", "0.28in", "2Vf", 18000),
        ("2381BS", "سون سگمنت 0.28in کاتد مشترک", "Red", "0.28in", "2Vf", 18000),
    ]
    out = []
    for mpn, fa, color, pkg, vf, pr in specs:
        for _ in range(random.choice([1, 2, 2])):
            typ = "Optocoupler" if "اپتوکوپلر" in fa else ("7-Segment" if "سگمنت" in fa else "LED")
            out.append(make_part(
                taken, codes, stock=mpn, name=f"{fa} — {mpn}", value=mpn,
                cat=cat, pallet=pallet,
                attrs={"نوع": typ, "رنگ": color, "پکیج": pkg, "ولتاژ": vf},
                price=pr))
    return out


# ---------- main ----------
CATEGORIES = [
    ("قطعات الکترونیک", None),
    ("نیمه‌هادی‌ها", "قطعات الکترونیک"),
    ("ترانزیستورها", "نیمه‌هادی‌ها"),
    ("دیودها", "نیمه‌هادی‌ها"),
    ("آی‌سی‌ها", "نیمه‌هادی‌ها"),
    ("LED و اپتوالکترونیک", "نیمه‌هادی‌ها"),
    ("مقاومت‌ها", "قطعات الکترونیک"),
    ("خازن‌ها", "قطعات الکترونیک"),
    ("سلف‌ها", "قطعات الکترونیک"),
    ("کانکتورها", "قطعات الکترونیک"),
]

PALLETS = ["A-01", "A-02", "A-03", "A-04", "A-05", "A-06"]


def snap(d):
    return {k: len(d.get(k, [])) for k in ("tree", "parts", "pallets", "palGroups", "logs",
                                           "projects", "prjItems", "reservations", "batches")}


def assert_frozen(before, after, keys, what):
    for k in keys:
        if before[k] != after[k]:
            raise SystemExit(
                f"REFUSING {what}: '{k}' changed under us "
                f"({before[k]} -> {after[k]}). Someone/something else wrote to the DB — "
                f"reload and retry, do NOT force it.")
def load_state(db_path):
    if str(db_path) == str(ROOT / "app" / "inventory.db"):
        return main.SessionLocal()
    eng = create_engine(f"sqlite:///{db_path}",
                        connect_args={"check_same_thread": False})
    return sessionmaker(bind=eng)()


def read_state(session):
    row = session.query(main.AppState).filter(main.AppState.id == 1).first()
    if not row:
        raise SystemExit("app_state missing — is this an inventory db?")
    return row, json.loads(row.data)


def do_seed(db_path):
    session = load_state(db_path)
    row, d = read_state(session)
    before = snap(d)
    for k in ("tree", "parts", "pallets", "palGroups", "logs", "projects",
              "prjItems", "reservations", "batches"):
        d.setdefault(k, [])
    taken, codes = set(), set()
    for arr in ("tree", "parts", "pallets", "palGroups", "projects", "prjItems",
                "reservations", "batches", "logs"):
        for x in d.get(arr, []):
            if isinstance(x, dict):
                if x.get("id") is not None:
                    taken.add(x["id"])
    for p in d["parts"]:
        if p.get("stockCode"):
            codes.add(p["stockCode"])
    # refuse double-seed
    if MANIFEST.exists():
        print("demo already seeded (demo_manifest.json exists) — use --clear-demo first")
        return
    backup = BACKUP_DIR / f"inventory-{main.server_now().strftime('%Y%m%d-%H%M%S')}.db"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(db_path, backup)
    print("backup:", backup)

    cat_id, pal_id = {}, {}
    for name, parent in CATEGORIES:
        node = {"id": new_id(taken), "name": name,
                "parentId": cat_id.get(parent)}
        d["tree"].append(node)
        cat_id[name] = node["id"]
    grp = {"id": new_id(taken), "name": "الکترونیک", "parentId": None}
    d["palGroups"].append(grp)
    for p in PALLETS:
        pal = {"id": new_id(taken), "name": p, "groupId": grp["id"], "note": ""}
        d["pallets"].append(pal)
        pal_id[p] = pal["id"]

    parts = []
    parts += build_resistors(taken, codes, cat_id["مقاومت‌ها"], pal_id["A-01"])
    parts += build_capacitors(taken, codes, cat_id["خازن‌ها"], pal_id["A-02"])
    parts += build_inductors(taken, codes, cat_id["سلف‌ها"], pal_id["A-03"])
    parts += build_connectors(taken, codes, cat_id["کانکتورها"], pal_id["A-04"])
    parts += build_transistors(taken, codes, cat_id["ترانزیستورها"], pal_id["A-05"])
    parts += build_diodes(taken, codes, cat_id["دیودها"], pal_id["A-05"])
    parts += build_ics(taken, codes, cat_id["آی‌سی‌ها"], pal_id["A-06"])
    parts += build_leds(taken, codes, cat_id["LED و اپتوالکترونیک"], pal_id["A-06"])
    d["parts"].extend(parts)
    d["logs"].append({"id": new_id(taken), "ts": main.server_now().isoformat(),
                      "action": "add", "partId": None,
                      "partName": f"Seed نمایشی ({len(parts)} قطعه الکترونیک)",
                      "note": "seed_demo_electronics"})
    if len(d["logs"]) > 1000:
        d["logs"] = d["logs"][-1000:]

    raw = json.dumps(d, ensure_ascii=False).encode("utf-8")
    assert len(raw) <= main.MAX_STATE_BYTES, "state too large"
    codes_list = [p["stockCode"] for p in parts]
    assert len(set(codes_list)) == len(codes_list), "dup stockCode in seed"
    assert all(all(ord(ch) < 128 for ch in c) for c in codes_list), "stockCode must be ASCII"
    for arr in ("tree", "parts", "pallets", "palGroups", "logs", "projects",
                "prjItems", "reservations", "batches"):
        assert isinstance(d[arr], list) and all(
            isinstance(x, dict) for x in d[arr]), f"bad {arr}"
    assert_frozen(before, snap(d),
                  ("projects", "prjItems", "reservations", "batches"), "seed")

    row.data = raw.decode("utf-8")
    row.version = (row.version or 0) + 1
    row.updated_at = main.server_now()
    session.add(main.Log(user="seed", action_type="seed_demo",
                         details=f"Seeded {len(parts)} demo electronics parts"))
    session.commit()

    MANIFEST.write_text(json.dumps({
        "run": RUN_TAG, "backup": str(backup),
        "catIds": list(cat_id.values()), "palletIds": list(pal_id.values()),
        "groupIds": [grp["id"]], "stockCodes": codes_list,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"seeded {len(parts)} parts in {len(cat_id)} categories, "
          f"{len(pal_id)} pallets; version now {row.version}")
    by_cat = {}
    for p in parts:
        by_cat[p["locationId"]] = by_cat.get(p["locationId"], 0) + 1
    inv = {v: k for k, v in cat_id.items()}
    for cid, n in sorted(by_cat.items(), key=lambda x: -x[1]):
        print(f"  {inv.get(cid)}: {n}")


def do_clear(db_path):
    if not MANIFEST.exists():
        print("no demo_manifest.json — nothing to clear")
        return
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    session = load_state(db_path)
    row, d = read_state(session)
    before = snap(d)
    demo_codes = set(m["stockCodes"])
    before_count = len(d["parts"])
    d["parts"] = [p for p in d["parts"] if p.get("stockCode") not in demo_codes]
    removed = before_count - len(d["parts"])
    # drop demo categories only if no remaining part references them
    used_cats = {p.get("locationId") for p in d["parts"]}
    d["tree"] = [c for c in d["tree"]
                 if not (c.get("id") in set(m["catIds"]) and c.get("id") not in used_cats)]
    # drop demo pallets (unlink first, defensively) and group
    for p in d["parts"]:
        if p.get("palletId") in set(m["palletIds"]):
            p["palletId"] = None
    d["pallets"] = [p for p in d["pallets"] if p.get("id") not in set(m["palletIds"])]
    used_groups = {p.get("groupId") for p in d["pallets"]}
    d["palGroups"] = [g for g in d["palGroups"]
                      if not (g.get("id") in set(m["groupIds"]) and g.get("id") not in used_groups)]
    assert_frozen(before, snap(d),
                  ("projects", "prjItems", "reservations", "batches"), "clear-demo")
    row.data = json.dumps(d, ensure_ascii=False)
    row.version = (row.version or 0) + 1
    row.updated_at = main.server_now()
    session.add(main.Log(user="seed", action_type="seed_clear",
                         details=f"Cleared {removed} demo parts"))
    session.commit()
    MANIFEST.unlink()
    print(f"cleared {removed} demo parts; version now {row.version}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", action="store_true")
    ap.add_argument("--clear-demo", action="store_true")
    ap.add_argument("--db", default=str(ROOT / "app" / "inventory.db"))
    a = ap.parse_args()
    if a.clear_demo:
        do_clear(a.db)
    else:
        do_seed(a.db)
