"""Licence details pop-up redesign (v86): button parity + sectioned pop-up.

v86 restyles the Settings licence card button and the details pop-up
(licShowDetails / licDetailsBodyHtml) without touching behaviour: all
functional ids and onclick handlers are unchanged, the lock page is
untouched. These assertions pin the redesign's shape so a later edit
cannot silently drop the hero, a section, the code boxes, or the
full-width button class -- and cannot reintroduce inline styles in the
pop-up body (all styling lives in the 29 .lic-det-* CSS rules).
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


def test_badge_v3_5_1():
    # The badge tracks the CURRENT version label (it is static HTML, not
    # set from /api/version at runtime) -- update with each bump.
    assert '<span class="app-ver">3.8.24</span>' in source()


def test_settings_details_button_is_primary_grow():
    # v86 fix 2: the action row moved OUT of licSettingsBodyHtml into
    # licSettingsActionHtml, rendered by licSettingsCard as a direct
    # child of .set-card (outside .card-meta), like the users card --
    # so the button is as wide as its neighbours. The button classes,
    # icons, handlers and text are unchanged; only the nesting moved.
    fn = function("licSettingsActionHtml")
    # the licensed branch: details button, full-width like its neighbours
    assert 'class="primary grow" type="button" onclick="licShowDetails()">📄 مشاهدهٔ جزئیات' in fn
    # the unlicensed branches (trial active / locked) share one return
    assert fn.count('class="primary grow" onclick="licShowLock(null,true)">🔑 رفتن به فعال‌سازی') == 1
    # no plain (non-grow) button remains in the Settings licence actions
    assert '<button class="primary"' not in fn.replace('class="primary grow"', "")
    # the buttons are gone from the rows-only body builder ...
    body = function("licSettingsBodyHtml")
    assert "set-actions" not in body
    # ... and the card renders card-meta, then the action row as its sibling
    card = function("licSettingsCard")
    assert "</div><!-- /card-meta -->'" in card
    assert "licSettingsActionHtml(s)" in card


def test_details_button_matches_users_button_class():
    """The reference neighbour: «مدیریت کاربران» is also primary grow."""
    assert 'class="primary grow" onclick="openUserPanel()">👥 مدیریت کاربران' in source()
    assert 'class="primary grow" type="button" onclick="licShowDetails()">' in source()


def test_details_popup_has_hero():
    fn = function("licDetailsBodyHtml")
    assert 'class="lic-det-hero"' in fn
    assert 'class="lic-det-hero-title"' in fn
    assert 'class="lic-det-hero-chip"' in fn
    assert "فعال است" in fn


def test_details_popup_has_all_sections():
    fn = function("licDetailsBodyHtml")
    for section in ("مشخصات", "فعال‌سازی کد جدید",
                    "شناسهٔ دستگاه و کد درخواست", "تماس با فروشنده"):
        assert "sec('%s')" % section in fn, section
    assert 'class="lic-det-grid"' in fn
    assert 'class="lic-det-danger"' in fn
    assert 'class="lic-det-contact"' in fn


def test_details_popup_has_code_boxes_and_copy_buttons():
    fn = function("licDetailsBodyHtml")
    assert 'class="lic-det-codebox"' in fn
    assert 'class="lic-det-idbox"' in fn
    assert "licCopyRequestCode()" in fn
    assert "licCopyHwid()" in fn
    assert "کپی کد درخواست" in fn
    assert "REQ1" in fn


def test_details_popup_contact_block():
    fn = function("licDetailsBodyHtml")
    assert "امیرحسین وفایی" in fn
    assert "09211820675" in fn
    assert "vafaie.a.h@gmail.com" in fn


def test_details_popup_has_no_inline_styles():
    """Zero inline style= attributes in the new pop-up body: every rule
    lives in the stylesheet, so the pop-up follows the theme."""
    fn = function("licDetailsBodyHtml")
    assert "style=" not in fn


def test_details_popup_functional_ids_stable():
    fn = function("licDetailsBodyHtml")
    for element_id in ("lic-set-code", "lic-set-activate-btn",
                       "lic-set-revoke-btn", "lic-set-err", "lic-set-result"):
        assert 'id="%s"' % element_id in fn, element_id
    # the pop-up host id lives in licShowDetails, not in the body builder
    assert 'id="lic-det-body"' in function("licShowDetails")
    # revoke + activate handlers unchanged
    assert "licSettingsRevokeAsk()" in fn
    assert "licSettingsActivate()" in fn
    assert "licSettingsPaste()" in fn


def test_lic_det_css_rules():
    src = source()
    rules = re.findall(r"^\.lic-det-[^{]+\{", src, re.M)
    assert len(rules) == 29, len(rules)
    # spec grid: fixed 150px label column
    assert "grid-template-columns:150px minmax(0,1fr)" in src
    # danger zone is visually separated by a top border
    danger = re.search(r"\.lic-det-danger\{[^}]*\}", src)
    assert danger and "border-top:1px solid" in danger.group(0)
    # no hard-coded colours in the pop-up CSS: theme variables only
    bodies = re.findall(r"\.lic-det-[^{]+\{[^}]*\}", src)
    assert len(bodies) == 29, len(bodies)
    assert "#" not in "\n".join(bodies)


def test_lic_det_overflow_boxes_do_not_flex_shrink():
    """Regression (v86 smoke): .lic-det-grid and .lic-det-codebox both
    use overflow:hidden inside the column-flex .modal-body
    (line 689: display:flex;flex-direction:column) whose height is
    capped by the wide modal's max-height. A flex item with
    overflow != visible has automatic min-size 0, so without an
    explicit flex-shrink:0 both boxes absorb all shrinkage and
    collapse to their 2px borders, clipping the spec rows and the
    REQ1 code + copy button invisible -- while every other section
    (overflow:visible) keeps its height. Measured live: grid 2px
    tall (scrollHeight 338, 8 rows x ~42px), codebox 2px tall
    (576-char code + copy button inside, button squeezed to 16px
    and unclickable). The fix is flex-shrink:0 on both rules."""
    src = source()
    for selector in (r"\.lic-det-grid\{[^}]*\}", r"\.lic-det-codebox\{[^}]*\}"):
        m = re.search(selector, src)
        assert m, selector
        assert re.search(r"flex-shrink\s*:\s*0", m.group(0)), selector
