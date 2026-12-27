"""Updater UI: status wording, admin gating and non-blocking reads.

The backend is covered by test_github_update.py; this file pins the client
side, which otherwise has no test at all: what the admin is told, who is
allowed to ask, and that rendering never waits for the network.
"""
import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / "app" / "frontend" / "index.html"
STATES = ("not_configured", "no_releases", "rate_limited", "offline")


def html():
    return PAGE.read_text(encoding="utf-8")


def function(name):
    match = re.search(r"function " + name + r"\([^)]*\)\{.*?\n\}", html(), re.S)
    assert match, name
    return match.group(0)


def test_every_status_has_its_own_message_and_badge():
    text = function("updStatusText")
    badge = function("updBadgeHtml")
    for state in STATES:
        assert "lastStatus==='%s'" % state in text, state
        assert "lastStatus==='%s'" % state in badge, state
    assert "ریلیزی در این مخزن منتشر نشده است" in text
    assert "ریلیز ندارد" in badge
    assert "محدود کرده" in text
    assert "محدودیت گیتهاب" in badge
    assert "تنظیم نشده" in badge
    # a failed check is described before the possibly stale "update available"
    assert text.index("lastStatus==='offline'") < text.index("st.available")


def test_check_result_never_reports_success_for_a_failed_check():
    src = function("updCheck")
    for state in STATES:
        assert "lastStatus==='%s'" % state in src, state
    # errors come first, so a toast can never claim "up to date" after them
    assert src.index("lastStatus==='offline'") < src.index("r.body.available")
    assert "هم‌اکنون به‌روز است" in src


def test_card_and_timer_never_wait_for_the_server():
    # the settings card is rebuilt on every render and the tick runs every
    # 60s: both must read the cache and refresh behind the scenes
    assert "apiJSON(" not in function("updateCard")
    assert "apiJSON(" not in function("updNotify")
    assert "apiJSON(" not in function("updFetchStatus")
    assert "updRefreshStatus" in function("updNotify")
    assert "updPatchCard" in function("updFetchStatus")
    # only a deliberate window open may block on the answer
    assert "apiJSON('GET','/api/update/status')" in function("updFetchStatusNow")
    assert "updFetchStatusNow()" in function("updOpen")


def test_updater_is_admin_only():
    for name in ("updOpen", "updCheck", "updPrepare", "updSave",
                 "updFetchStatus", "updFetchStatusNow", "updBackgroundCheck"):
        assert "updAdmin()" in function(name), name
    assert "if(!isAdmin)return '';" in function("updateCard")


def test_toast_cannot_repeat_when_storage_is_unavailable():
    src = function("updMaybeToast")
    assert "UPD.toastedTag" in src
    assert "localStorage.setItem" in src
    # the in-memory guard is checked before the message goes out
    assert src.index("UPD.toastedTag===st.latestTag") < src.index("toast(")


def test_background_check_after_save_yields_to_a_manual_one():
    assert "updBackgroundCheck()" in function("updSave")
    bg = function("updBackgroundCheck")
    assert "op!==UPD.op" in bg          # a manual check owns the window
    assert "force=0" in bg              # and the server-side cache is kept


def test_window_status_rows_are_patched_without_touching_the_inputs():
    patch = function("updPatchModalStatus")
    window = function("updOpen")
    for row in ("updStCurrent", "updStLatest", "updStStatus", "updStChecked"):
        assert "set('%s'" % row in patch, row
        assert 'id="%s"' % row in window, row
    assert "updUrl" not in patch and "updMins" not in patch
