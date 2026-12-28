"""v3.8.33: one collapsed PBS project-tree picker in every project
dropdown, the stock-out hint phrase gone, and the GitHub update
check/download using the clock-save small explanatory pop-up
(save-load veil) so identical capabilities look alike."""
import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / "app" / "frontend" / "index.html"


def html():
    return PAGE.read_text(encoding="utf-8")


def function(name):
    match = re.search(r"function " + name + r"\([^)]*\)\{.*?\n\}", html(), re.S)
    assert match, name
    return match.group(0)


def test_hint_phrase_removed_everywhere():
    assert "با زدن این فیلد" not in html()
    assert "فهرست پروژه‌ها باز می‌شود" not in html()


def test_one_shared_collapsed_project_tree_picker():
    items = function("projectPickItems")
    # PBS tree, glass-panel style: roots + sub-branch children
    assert "pbsTreeChildren" in items
    assert "pbsDiagramParentId" in items
    field = function("projectPickField")
    assert "collapsed:true" in field
    assert "bluePath:true" in field
    assert "بدون پروژه‌ی هدف" in field


def test_every_project_dropdown_uses_the_shared_picker():
    text = html()
    # stock-out (name value), deduct, supply, request edit, new order
    assert text.count("projectPickField('project'") == 5
    assert "valueMode:'name'" in function("openStockOut")
    assert "projectPickField" in function("openDeductRequest")
    assert "projectPickField" in function("openSupplyRequest")
    assert "projectPickField" in function("myReqEdit")
    assert "projectPickField" in function("newOrderModal")
    # no flat slash-path project <option> lists remain
    assert "orderProjectOptions" not in text
    assert "esc(prjGroupPath(pr.groupId)" not in text  # no slash-path options
    # part linked-project picker: PBS tree, collapsed
    assert "projectPickItems('ref')" in function("projectRefPickItems")
    assert text.count("collapsed:true,bluePath:true,searchPh:'جستجوی پروژه یا گروه…'") == 2


def test_three_state_placeholder_label():
    # '__none__' (not chosen yet) shows the placeholder, '' is the
    # explicit «بدون پروژه‌ی هدف» row, a value shows the project name
    assert "placeholderLabel" in function("tpickUpdateButton")
    assert "'__none__'" in function("openStockOut")


def test_update_check_and_download_use_clock_popup():
    check = function("updCheck")
    prep = function("updPrepare")
    for src in (check, prep):
        assert "setUpdSaveLoading('show'" in src
        assert "setUpdSaveLoading('result'" in src
        assert "setUpdSaveLoading('hide')" in src  # error path clears it
        assert "updFlowHtml('busy'" not in src     # old inline bar gone
    # the veil is the clock-save component (same card/ring/messages)
    veil = function("setUpdSaveLoading")
    assert "save-load-card" in veil and "save-load-ring" in veil
    clock = function("setClockSaveLoading")
    assert "save-load-card" in clock and "save-load-ring" in clock
