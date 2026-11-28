"""The clock-settings modal: three modes, one checkbox-style choice.

The modal is assembled as one long HTML string, so a missing piece (the shared
radio name, the dim class, the save reading the checked value) would only show
up as a broken admin screen. These assertions pin the parts that carry the
behavior and the typography the owner asked for: identical title size,
identical description size, justified text.
"""

import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / "app" / "frontend" / "index.html"


def source():
    return PAGE.read_text(encoding="utf-8")


def function(name):
    match = re.search(r"function " + name + r"\([^)]*\)\{.*?\n\}", source(), re.S)
    assert match, name
    return match.group(0)


def test_three_modes_share_one_radio_group_and_differ_only_by_state():
    fn = function("openClockSettingsModal")
    assert 'name="clockMode"' in fn
    for key in ("'pc'", "'net'", "'manual'"):
        assert "card(" + key in fn, key
    # the visual is a checkbox; the semantics are a single choice
    assert 'type="radio"' in fn and 'class="cm-box"' in fn
    assert "' is-on'" in fn and "' is-off'" in fn


def test_selecting_one_card_dims_the_other_two():
    fn = function("syncClockModeUI")
    assert "classList.toggle('is-on',on)" in fn
    assert "classList.toggle('is-off',!on)" in fn
    # a dimmed card keeps its control visible but disabled (the provider
    # select lives in the tpick widget, disabled through tpickSetDisabled)
    assert "tpickSetDisabled('timeProvider',mode!=='net')" in fn
    assert "inp.disabled=mode!=='manual'" in fn


def test_clicking_the_card_body_selects_it_but_its_own_controls_do_not():
    fn = function("pickClockMode")
    assert "closest('.cm-sub')" in fn
    assert "r.checked=true" in fn
    assert "syncClockModeUI()" in fn


def test_save_sends_the_mode_that_is_checked():
    fn = function("saveClockSettingsModal")
    assert "clockModeValue()" in fn
    assert "kind=mode==='pc'?'admin-pc'" in fn
    assert "action:'admin-pc'" in fn
    assert "action:'manual'" in fn
    assert "action:'sync'" in fn
    # manual mode must not fall through to an internet sync on an empty field
    assert "mode==='manual'&&!manualV" in fn


def test_one_title_size_one_description_size_justified():
    html = source()
    assert ".modal-body .cm-opt .cm-head{" in html
    assert re.search(r"\.cm-head\{[^}]*font-size:13\.5px", html)
    assert re.search(r"\.cm-desc\{[^}]*font-size:12px", html)
    assert "text-align:justify;text-align-last:right;" in html
    # a selected card is readable at a glance; the others recede
    assert ".cm-opt.is-on{" in html and ".cm-opt.is-off{opacity:" in html


def test_the_old_single_checkbox_modal_is_gone():
    html = source()
    assert "useAdminPcClock" not in html
    assert "syncClockModalSections" not in html
    assert "clock-mode-switch" not in html
