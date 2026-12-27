# v3.5.1 Fix 1 — regression tests for the order-requirements sort arrow.
#
# Bug: in the «قطعات مورد نیاز سفارش» list modal, clicking a sort column
# header neither moved the arrow nor reordered the rows.
#   (1) needSetSort() only called renderView(), which rebuilds the main page
#       behind the modal — the frozen modal HTML was never repainted.
#   (2) orderLMNeedsTable() never applied RPT.nsort at all.
#
# These tests exercise the REAL functions extracted from
# app/frontend/index.html inside node, with the browser-only collaborators
# stubbed (RPT/LISTMODAL/orderData/needVis/needTh/needCell/subsSplit/...).
# The extraction is brace-aware (strings/comments skipped) so it follows the
# shipped code exactly; if either function is renamed the tests fail loudly
# instead of silently passing on a stale copy.
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX_HTML = os.path.join(ROOT, "app", "frontend", "index.html")


def _extract_fn(src, signature):
    """Return the full `function ...{...}` block starting at `signature`."""
    i = src.index(signature)
    j = src.index("{", i)
    depth = 0
    k = j
    # scanner states: None | "'" | '"' | '`' | '//' | '/*'
    state = None
    while k < len(src):
        ch = src[k]
        nxt = src[k + 1] if k + 1 < len(src) else ""
        if state is None:
            if ch == "'" or ch == '"' or ch == "`":
                state = ch
            elif ch == "/" and nxt == "/":
                state = "//"
            elif ch == "/" and nxt == "*":
                state = "/*"
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return src[i:k + 1]
        elif state in ("'", '"', "`"):
            if ch == "\\":
                k += 1  # skip escaped char
            elif ch == state:
                state = None
        elif state == "//":
            if ch == "\n":
                state = None
        elif state == "/*":
            if ch == "*" and nxt == "/":
                state = None
                k += 1
        k += 1
    raise AssertionError("unbalanced braces in %s" % signature)


# Three rows with distinct values on every sort key. Input order is
# deliberately [A, B, C] so that most sorted orders differ from it.
ROWS = [
    {"code": "C-002", "partId": "p1", "name": "آلفا", "value": "10k",
     "need": 5, "stock": 3, "ok": False, "short": 2, "attrs": {"پایه": "B"}},
    {"code": "C-001", "partId": "p2", "name": "بتا", "value": "1k",
     "need": 2, "stock": 10, "ok": True, "short": 0, "attrs": {"پایه": "A"}},
    {"code": "C-003", "partId": "p3", "name": "گاما", "value": "100n",
     "need": 8, "stock": 0, "ok": False, "short": 8, "attrs": {"پایه": "C"}},
]
# subsSplit stub: p1 -> 1 stocked substitute, p2 -> 0, p3 -> 2.
NAMES = ["آلفا", "بتا", "گاما"]

# (case name, sort key, dir, expected name order)
CASES = [
    ("need-asc", "need", 1, ["بتا", "آلفا", "گاما"]),
    ("need-desc", "need", -1, ["گاما", "آلفا", "بتا"]),
    ("stock-asc", "stock", 1, ["گاما", "آلفا", "بتا"]),
    ("stock-desc", "stock", -1, ["بتا", "آلفا", "گاما"]),
    ("short-asc", "short", 1, ["بتا", "آلفا", "گاما"]),
    ("short-desc", "short", -1, ["گاما", "آلفا", "بتا"]),
    ("name-asc", "name", 1, ["آلفا", "بتا", "گاما"]),
    ("name-desc", "name", -1, ["گاما", "بتا", "آلفا"]),
    ("code-asc", "code", 1, ["بتا", "آلفا", "گاما"]),
    ("value-asc", "value", 1, ["بتا", "آلفا", "گاما"]),
    ("status-desc", "status", -1, ["بتا", "آلفا", "گاما"]),
    ("status-asc", "status", 1, ["آلفا", "گاما", "بتا"]),
    ("subs-asc", "subs", 1, ["بتا", "آلفا", "گاما"]),
    ("subs-desc", "subs", -1, ["گاما", "آلفا", "بتا"]),
    ("attr-asc", "attr:پایه", 1, ["بتا", "آلفا", "گاما"]),
]

_HARNESS = r"""
var RPT={nsort:{key:null,dir:1},prjId:'c351-prj'};
var LISTMODAL={type:'ord-need',title:'',sub:'',table:'',exportFn:'',arg:'c351-batch',colsOpen:false};
var __calls={lmRender:0,renderView:0};
function lmRender(){__calls.lmRender++;}
function renderView(){__calls.renderView++;}
function orderLMBatch(id){return {id:'c351-batch',code:'C351-ORD1',qty:3};}
var ROWS=[];
function orderData(prjId,code,qty){return {rows:ROWS,manual:[]};}
function needVis(rows){return [
 {key:'code',label:'کد انبار'},
 {key:'name',label:'نام قطعه',fixed:true},
 {key:'value',label:'مقدار'},
 {key:'need',label:'تعداد مورد نیاز',num:true},
 {key:'stock',label:'موجودی قابل دسترس',num:true},
 {key:'short',label:'کسری',num:true},
 {key:'subs',label:'جایگزین'},
 {key:'status',label:'وضعیت'},
 {key:'attr:پایه',label:'پایه',attr:true}
];}
function needTh(label,key){
  if(!RPT.nsort)RPT.nsort={key:null,dir:1};
  var act=RPT.nsort.key===key;
  var arrow=act?(RPT.nsort.dir>0?'▲':'▼'):'⇅';
  return '<th class="sortable '+(act?'on':'')+'" data-col-key="'+key+'">'+label+'<span class="arrow">'+arrow+'</span></th>';
}
function needCell(r,key){
  switch(key){
    case 'name':return r.name;
    case 'value':return r.value||'—';
    case 'code':return r.code;
    case 'need':return String(r.need);
    case 'stock':return String(r.stock);
    case 'short':return r.ok?'—':String(r.short);
    case 'subs':return (r._subs||'—');
    case 'status':return r.ok?'موجود':'کسری';
    default:if(key.indexOf('attr:')===0){var k=key.slice(5);return (r.attrs&&r.attrs[k])||'—';}return '—';
  }
}
function subsSplit(partId){
  var m={p1:{stocked:[{name:'s1'}],out:[]},p2:{stocked:[],out:[{name:'s2'}]},p3:{stocked:[{name:'a'},{name:'b'}],out:[]}};
  return m[partId]||{stocked:[],out:[]};
}
function esc(s){return String(s==null?'':s);}
function faNum(n){return String(n);}
// ---- real code extracted from index.html ----
__NEEDSETSORT__
__ORDERLMNEEDSTABLE__
// ---- driver ----
function rowNames(html){
  var names=[];var re=/<tr>([\s\S]*?)<\/tr>/g;var m;
  while((m=re.exec(html))){
    var cells=[];var cre=/<td[^>]*>([\s\S]*?)<\/td>/g;var c;
    while((c=cre.exec(m[1]))){cells.push(c[1]);}
    if(cells.length)names.push(cells[1]);
  }
  return names;
}
var fs=require('fs');
var CASES=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
var out={cases:{},inputUnchanged:true};
CASES.forEach(function(cs){
  ROWS=JSON.parse(JSON.stringify(cs.rows));
  RPT.nsort={key:cs.key,dir:cs.dir};
  var html=orderLMNeedsTable({id:'c351-batch',code:'C351-ORD1',qty:3});
  var after=ROWS.map(function(r){return r.name;});
  if(JSON.stringify(after)!==JSON.stringify(cs.rows.map(function(r){return r.name;})))out.inputUnchanged=false;
  out.cases[cs.name]={names:rowNames(html)};
});
// needSetSort with the modal open must rebuild the modal, not the page.
LISTMODAL.type='ord-need';LISTMODAL.arg='c351-batch';
RPT.nsort={key:null,dir:1};
__calls={lmRender:0,renderView:0};
needSetSort('need');
out.setSortModal={nsort:RPT.nsort,table:LISTMODAL.table,calls:__calls};
// ... and with no modal it must still fall back to renderView().
LISTMODAL.type='';
__calls={lmRender:0,renderView:0};
RPT.nsort={key:'need',dir:1};
needSetSort('need');
out.setSortNonModal={nsort:RPT.nsort,calls:__calls};
fs.writeFileSync(process.argv[3],JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def node_out(tmp_path_factory):
    node = shutil.which("node")
    assert node, "node is required for these JS-level regression tests"
    with open(INDEX_HTML, "r", encoding="utf-8") as f:
        src = f.read()
    need_set_sort = _extract_fn(src, "function needSetSort(k){")
    table_fn = _extract_fn(src, "function orderLMNeedsTable(b){")
    harness = _HARNESS.replace("__NEEDSETSORT__", need_set_sort).replace(
        "__ORDERLMNEEDSTABLE__", table_fn)
    tmp = tmp_path_factory.mktemp("v351-needs-sort")
    js_path = os.path.join(str(tmp), "harness.js")
    cases_path = os.path.join(str(tmp), "cases.json")
    out_path = os.path.join(str(tmp), "out.json")
    with open(js_path, "w", encoding="utf-8") as f:
        f.write(harness)
    cases = [{"name": n, "key": k, "dir": d, "rows": ROWS}
             for (n, k, d, _e) in CASES]
    with open(cases_path, "w", encoding="utf-8") as f:
        json.dump(cases, f, ensure_ascii=False)
    r = subprocess.run([node, js_path, cases_path, out_path],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, "node harness failed: %s %s" % (r.stdout, r.stderr)
    with open(out_path, "r", encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.parametrize("name,key,dir_,expected", CASES,
                         ids=[c[0] for c in CASES])
def test_needs_table_sorts_by_key(node_out, name, key, dir_, expected):
    got = node_out["cases"][name]["names"]
    assert got == expected, (
        "orderLMNeedsTable with nsort={%s,%s} gave %s, want %s"
        % (key, dir_, got, expected))


def test_needs_table_does_not_mutate_rows(node_out):
    assert node_out["inputUnchanged"], (
        "orderLMNeedsTable sorted data.rows in place; it must sort a copy")


def test_need_set_sort_rebuilds_open_modal(node_out):
    m = node_out["setSortModal"]
    assert m["nsort"] == {"key": "need", "dir": 1}
    assert m["calls"] == {"lmRender": 1, "renderView": 0}, (
        "needSetSort with LISTMODAL.type='ord-need' must call lmRender() "
        "instead of renderView(): %s" % (m["calls"],))
    # The rebuilt modal table must show the active arrow on the need header.
    th = re.search(
        r'<th[^>]*data-col-key="need"[^>]*>(.*?)</th>', m["table"])
    assert th, "rebuilt modal table has no need header"
    assert "▲" in th.group(1) and "on" in th.group(0), (
        "need header in rebuilt modal lacks the active ▲ arrow: %s"
        % th.group(0))


def test_need_set_sort_falls_back_to_render_view(node_out):
    m = node_out["setSortNonModal"]
    assert m["nsort"] == {"key": "need", "dir": -1}, (
        "re-clicking the same key must toggle the direction")
    assert m["calls"] == {"lmRender": 0, "renderView": 1}, (
        "needSetSort with no modal open must still call renderView(): %s"
        % (m["calls"],))


def test_need_set_sort_has_modal_branch_in_source():
    with open(INDEX_HTML, "r", encoding="utf-8") as f:
        src = f.read()
    fn = _extract_fn(src, "function needSetSort(k){")
    assert "LISTMODAL.type==='ord-need'" in fn.replace(" ", "").replace(
        '"', "'"), "needSetSort has no ord-need modal branch"
    assert "lmRender()" in fn


def test_version_bumped_to_351():
    # The badge tracks the CURRENT version label -- update with each bump.
    # (Fix 1 itself did not bump the version; the release worker did.)
    with open(INDEX_HTML, "r", encoding="utf-8") as f:
        src = f.read()
    assert "3.8.22" in src
    assert "3.5.9" not in src
