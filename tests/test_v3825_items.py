"""3.8.25 seven-item fix list.

1. pur-sup-main-table background is --panel end to end.
2. Admin float close button: white disc at the top-right corner.
3. User-management popup opens at the top (autofocus preventScroll).
4. Insufficient-stock detail says «موجودی = N», never available=N.
5. Tracking column is «وضعیت فعلی»; steps float on pill hover,
   upcoming stages greyed.
6. Sidebar projects tree collapsed by default with expand arrows.
7. Float hover changes no layout property and cannot spring the
   glass panel open (page shake).
"""
import json
import os

import pytest
from fastapi.testclient import TestClient

import main

ADMIN = ("admin", "admin123")
INDEX = os.path.join(os.path.dirname(__file__), "..",
                     "app", "frontend", "index.html")


@pytest.fixture(scope="module")
def html():
    with open(INDEX, encoding="utf-8", newline="") as f:
        return f.read().replace("\r", "")


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def _basic(creds):
    import base64
    return {"Authorization": "Basic " + base64.b64encode(
        ("%s:%s" % creds).encode()).decode()}


def _session(c, creds):
    with main.SessionLocal() as db:
        db.query(main.UserSession).filter(
            main.UserSession.username == creds[0]).delete(
            synchronize_session=False)
        db.commit()
    r = c.post("/api/login", auth=creds, headers={"X-Takeover": "true"})
    assert r.status_code == 200, r.text
    return {**_basic(creds), "X-Session-Id": r.json()["session_id"]}


def test_item1_pur_sup_table_background(html):
    assert ".pur-sup-main-table{flex:1 1 auto;min-height:0;overflow:auto;" \
           "padding:10px;border-radius:0 0 12px 12px;background:var(--panel);}" in html
    assert ".pur-sup-main-table .rpt-table{background:transparent;}" in html
    assert ".ghf-pur-sup .ghf-apron{background:var(--panel);}" in html
    assert "var(--panel2) 10px" not in html.split(".ghf-pur-sup")[1][:400]


def test_item2_float_close_button_top_right(html):
    assert ".req-float .rf-x{position:absolute;top:-11px;right:-11px;" in html  # v3.8.28 hover-only
    assert "width:27px;height:27px" in html
    assert "background:#1e293b;color:#fff" in html
    # dismiss stays in-memory only (reappears on reload/new tab/relogin)
    assert "REQ._floatDismissed=true" in html
    assert "localStorage" not in html.split("function reqDismissFloat")[1][:300]


def test_item3_user_popup_opens_at_top(html):
    assert "f.focus({preventScroll:true})" in html
    assert "root.querySelectorAll('.overlay,.user-modal,.users-list')" in html
    # no modal-open autofocus may scroll the popup down any more
    for frag in ("first.focus()", "okBtn.focus()",
                 "getElementById('nu-name').focus()"):
        assert frag not in html


def test_item4_insufficient_stock_message(client):
    with main.SessionLocal() as db:
        row = db.query(main.AppState).filter(main.AppState.id == 1).first()
        data = json.loads(row.data)
        data["parts"] = [{"id": "part-3825", "name": "قطعه تست",
                          "stockCode": "R-3825", "qty": 0, "unit": "عدد",
                          "attrs": {}}]
        data["projects"] = [{"id": "prj-3825", "name": "پروژه تست",
                             "description": "", "groupId": None,
                             "createdAt": "2026-01-01T00:00:00.000Z"}]
        data.setdefault("reservations", [])
        data.setdefault("logs", [])
        row.data = json.dumps(data)
        row.version = (row.version or 0) + 1
        db.commit()
    admin_h = _session(client, ADMIN)
    user = ("v3825_viewer", "viewer123")
    r = client.post("/api/users", auth=ADMIN, headers=admin_h,
                    json={"username": user[0], "password": user[1],
                          "can_edit": False})
    assert r.status_code in (200, 409), r.text
    h = _session(client, user)
    req = client.post("/api/stock-requests", auth=user, headers=h,
                      json={"partId": "part-3825", "qty": 1,
                            "projectId": "prj-3825"})
    assert req.status_code == 200, req.text
    lock = client.post("/api/lock/edit", headers=admin_h)
    assert lock.status_code == 200, lock.text
    admin_lock = {**admin_h, "X-Edit-Token": lock.json()["token"]}
    too_many = client.post(
        "/api/stock-requests/%s/fulfill" % req.json()["row"]["id"],
        auth=ADMIN, headers=admin_lock)
    assert too_many.status_code == 409, too_many.text
    detail = too_many.json()["detail"]
    assert detail == "موجودی قابل دسترس کافی نیست (موجودی = 0)"
    assert "available" not in detail


def test_item5_tracking_current_status_hover_steps(html):
    assert "{key:'pipeline',label:'وضعیت فعلی'}" in html
    assert "مراحل و وضعیت فعلی" not in html
    assert "pipeline:trackStageCellHTML(r)" in html
    assert "trackStagePillHTML(r)+trackStepsHTML(r)" not in html
    assert "function trStepsPopShow(wrap)" in html
    assert "#trStepsPop .tr-step:not(.done):not(.cur):not(.rej)" in html
    assert "filter:grayscale(1)" in html


def test_item6_sidebar_project_tree_collapsed(html):
    assert "function prjSideToggle(pid,ev)" in html
    assert "prefs.prjSideExpanded" in html
    assert "data-prj-side-arrow" in html
    # roots only by default; children render only when expanded
    assert "if(kids.length&&open){" in html
    # row click still navigates; arrow click does not
    assert "prjSideToggle(\\''+pr.id+'\\',event)" in html
    assert "ev.stopPropagation()" in html.split("function prjSideToggle")[1][:200]


def test_item7_float_hover_no_shake(html):
    # hover changes no layout property and does not animate filter
    assert "transition:filter" not in html.split(".req-float{")[1][:600]
    assert "contain:layout;" in html  # v3.8.26: paint containment clipped the close disc
    # reaching for the float cannot spring the glass panel open
    assert "e.target.closest('.req-float')" in html
