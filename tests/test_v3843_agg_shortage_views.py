# -*- coding: utf-8 -*-
"""v3.8.43 — aggregate shortage views, column menus, project tree.

His report: aggregate project display should match the other sections
(collapsed tree, arrows); shortage needs four switchable exportable
views (overall / by project / by last supplier / by warehouse
category) whose totals reconcile; the column menu in some aggregate
lists showed only «ستونی برای نمایش وجود ندارد»; and the Projects tab
was centre-aligned with unclear hierarchy — connector lines, folder
and arrow icons aligned vertically, right-aligned RTL.
"""
import base64
import json
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
ADMIN = ("admin", "admin123")
PART = {"id": "part-v3843-x", "name": "قطعه تست 3843", "stockCode": "T-43",
        "qty": 1, "unit": "عدد", "value": "", "attrs": {},
        "palletId": "pal-v3843", "locationId": None, "source": "SourceSup43"}
PALLET = {"id": "pal-v3843", "name": "پالت تست 3843"}


def _basic(creds):
    return {"Authorization": "Basic " + base64.b64encode(
        ("%s:%s" % creds).encode()).decode()}


def _login(c, creds):
    device = "dev-" + uuid.uuid4().hex[:8]
    tab = "tab-" + uuid.uuid4().hex[:8]
    r = c.post("/api/login", headers={**_basic(creds),
                                      "X-Device-Id": device,
                                      "X-Tab-Id": tab, "X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"],
            "X-Device-Id": device, "X-Tab-Id": tab}


@pytest.fixture()
def env():
    with TestClient(main.app) as c:
        admin_h = _login(c, ADMIN)
        with main.SessionLocal() as db:
            db.query(main.PurchaseOrder).filter(
                main.PurchaseOrder.part_id == PART["id"]).delete(
                    synchronize_session=False)
            db.query(main.WarehouseLog).filter(
                main.WarehouseLog.part_id == PART["id"]).delete(
                    synchronize_session=False)
            row = db.query(main.AppState).filter(
                main.AppState.id == 1).first()
            data = json.loads(row.data)
            data["parts"] = [p for p in data.get("parts", [])
                             if p.get("id") != PART["id"]]
            data["parts"].append(dict(PART))
            data["pallets"] = [p for p in data.get("pallets", [])
                               if p.get("id") != PALLET["id"]]
            data["pallets"].append(dict(PALLET))
            row.data = json.dumps(data)
            row.version = (row.version or 0) + 1
            db.commit()
        yield c, admin_h


def test_last_suppliers_part_source_fallback(env):
    c, h = env
    r = c.get("/api/parts/last-suppliers?ids=" + PART["id"] + ",nope-43",
              headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["suppliers"][PART["id"]] == "SourceSup43"
    assert r.json()["suppliers"]["nope-43"] == ""


def test_last_suppliers_newest_po_wins(env):
    c, h = env
    with main.SessionLocal() as db:
        for code, sup, date in (("PO43-1", "OldSup43", "2026-01-01"),
                                ("PO43-2", "NewSup43", "2026-06-01")):
            db.add(main.PurchaseOrder(
                part_id=PART["id"], part_name=PART["name"],
                supplier=sup, status="completed", qty_ordered=5,
                qty_received=5, order_code=code, order_date=date,
                price=100))
        db.commit()
    r = c.get("/api/parts/last-suppliers?ids=" + PART["id"], headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["suppliers"][PART["id"]] == "NewSup43"
    # price/link never leak through this endpoint
    assert "price" not in r.text and "link" not in r.text


def test_frontend_invariants():
    # four shortage views + switcher + export of current view
    for label in ("کسری کلی", "بر اساس پروژه", "بر اساس آخرین تامین‌کننده",
                  "بر اساس دسته‌بندی انبار"):
        assert label in INDEX
    assert "aggShortSetView" in INDEX and "aggShortExport" in INDEX
    # column menu derives from stored definitions, not only live DOM
    assert "LISTMODAL.columns" in INDEX
    assert "inlineColsButton('aggord'" in INDEX
    assert "inlineColsButton('aggord-prj'" in INDEX
    assert "inlineColsButton('agg-manual-inline'" in INDEX
    # aggregate picker is the shared collapsed tree
    assert "aggTreeListHTML('wiz')" in INDEX
    assert "aggTreeListHTML('edit')" in INDEX
    assert "projectPickItems('id')" in INDEX
    # projects tab: guides, fixed arrow/folder slots, right aligned
    assert "treeGuidesHTML(row.guides" in INDEX
    assert "prj-arrow-slot" in INDEX and "prj-folder-ico" in INDEX
    assert ".project-grid .project-name{max-width:420px" in INDEX
    assert "text-align:center;}\n.project-grid .project-description" not in INDEX


@pytest.mark.skipif(not shutil.which("node"), reason="node unavailable")
def test_shortage_grouping_reconciles(tmp_path):
    """Run the real grouping code in node with stubbed data sources:
    overall == by-project == by-supplier == by-category totals."""
    start = INDEX.index("function aggRowSupplier")
    end = INDEX.index("function aggShortCols")
    block = INDEX[start:end]
    js = """
var AGG_LAST_SUP={p1:'SupA',p2:'SupB'};
function aggLastSuppliers(){return AGG_LAST_SUP;}
function prjPart(id){return {p1:{source:'',locationId:'c1'},p2:{source:'',locationId:'c2'}}[id]||null;}
function pathOf(id){return {c1:'گروه یک',c2:'گروه دو'}[id]||id;}
function prjById(id){return {A:{name:'پروژه الف'},B:{name:'پروژه ب'}}[id]||null;}
function aggData(a){return {rows:[
 {partId:'p1',code:'C1',name:'قطعه یک',value:'',unit:'عدد',need:30,stock:10,short:20,ok:false,projects:[{prjId:'A',name:'پروژه الف',qty:1,need:18},{prjId:'B',name:'پروژه ب',qty:1,need:12}],attrs:{},note:''},
 {partId:'p2',code:'C2',name:'قطعه دو',value:'',unit:'عدد',need:5,stock:0,short:5,ok:false,projects:[{prjId:'B',name:'پروژه ب',qty:1,need:5}],attrs:{},note:''},
 {partId:'p3',code:'C3',name:'موجود',value:'',unit:'عدد',need:2,stock:9,short:0,ok:true,projects:[{prjId:'A',name:'پروژه الف',qty:1,need:2}],attrs:{},note:''}],
 manual:[{name:'دستی',value:'',unit:'عدد',need:4,projects:[{prjId:'A',name:'پروژه الف',qty:1,need:4}]}]};}
""" + block + """
var agg={items:[{prjId:'A',qty:1},{prjId:'B',qty:1}]};
var out={};
['overall','project','supplier','category'].forEach(function(m){
  var g=aggShortGrouped(agg,m);
  out[m]={total:g.totalShort,groups:g.groups.map(function(x){return [x.label,x.totalShort,x.rows.length];})};
});
console.log(JSON.stringify(out));
"""
    f = tmp_path / "agg43.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run(["node", str(f)], capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip())
    # overall short: 20 + 5 + 4 manual = 29 in every view
    for mode in ("overall", "project", "supplier", "category"):
        assert out[mode]["total"] == 29, (mode, out)
    # by project: stock 10 allocated to A first -> A: 8+4=12, B: 12+5=17
    assert dict((g[0], g[1]) for g in out["project"]["groups"]) == {
        "پروژه الف": 12, "پروژه ب": 17}
    assert dict((g[0], g[1]) for g in out["supplier"]["groups"]) == {
        "SupA": 20, "SupB": 5, "بدون تامین‌کننده": 4}
