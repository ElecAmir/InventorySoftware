# -*- coding: utf-8 -*-
"""v3.8.38 — «سفارشات من» new-order popup, alike-capabilities pass.

1. The target-project field is the SAME shared collapsed PBS tree
   picker as stock-out / deduct / supply / request-edit
   (projectPickField, v3.8.33) — sub-branches expand level by level,
   search finds a deep branch, «بدون پروژه‌ی هدف» is the no-target
   row; the flat slash-path <select> is gone and the stored value is
   unchanged (project id or '').
2. The eye preview is a large popup shaped exactly like the part's
   own page: part-head title + the shared partSpecCardHTML fixed-slot
   card (anchored موجودی فعلی / قابل دسترس / کد انبار / پارت نامبر,
   image column, attrs, full-width note), scaled down by
   .part-preview-compact. Read-only: no edit/stock/delete/Mouser/
   history actions, project reference is plain text, the image cell
   can only enlarge.
3. Escape closes only the topmost layer: lightbox, then preview,
   then an open project picker, then the order popup.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")


def function(name):
    match = re.search(r"function " + name + r"\([^)]*\)\{.*?\n\}", INDEX, re.S)
    assert match, name
    return match.group(0)


def test_version_agreement():
    ver = json.loads((ROOT / "app" / "version.json").read_text(encoding="utf-8"))
    assert ver["version"] == "3.8.39" and ver["label"] == "3.8.39"  # bumped by v3.8.39
    assert ver["shell"] == 119  # bumped by v3.8.39
    assert '<span class="app-ver">3.8.39</span>' in INDEX
    sw = (ROOT / "app" / "frontend" / "service-worker.js").read_text(encoding="utf-8")
    assert "inventory-shell-v119" in sw


def test_order_target_project_is_the_shared_tree_picker():
    field = function("myOrdProjectFieldHTML")
    assert "projectPickField('myordprj-'+r.uid" in field
    assert "modalFieldHtml" in field
    init = function("myOrdInitProjectPickers")
    assert "tpickInit(f.key,f.items,f)" in init
    assert "row.projectId=v||''" in init  # stored format unchanged
    rows = function("myOrdRenderRows")
    assert "myOrdProjectFieldHTML(r)" in rows
    assert "myOrdInitProjectPickers()" in rows
    # the flat slash-path select is gone from the order popup
    assert "myOrdProjectOptions" not in INDEX
    # submit still sends the same projectId field
    assert "projectId:r.projectId||''" in function("myOrdSubmit")
    # the other order-flow selectors already use the shared picker
    assert "projectPickField" in function("myReqEdit")
    assert "projectPickField" in function("openStockOut")


def test_eye_preview_is_the_part_page_scaled_down():
    preview = function("myOrdPreview")
    assert "partTitleHTML(p)" in preview
    assert "partSpecCardHTML(p,{readonly:true,idSuffix:'-preview'})" in preview
    assert "myord-preview-modal part-preview-compact" in preview
    assert "انتخاب این قطعه" in preview
    # the old small spec grid is gone
    assert "myord-specs" not in INDEX and "myord-spec" not in INDEX
    # compact scaling: smaller popup type, same fixed-slot layout
    assert ".part-preview-compact .spec-card{grid-template-columns:minmax(0,1fr) 168px" in INDEX
    assert ".part-preview-compact .spec-item .v{font-size:12px" in INDEX
    assert ".myord-preview-modal{width:1020px" in INDEX


def test_one_shared_spec_card_for_part_page_and_preview():
    card = function("partSpecCardHTML")
    for needle in ("موجودی فعلی", "قابل دسترس", "کد انبار", "پارت نامبر",
                   "spec-card", "spec-fields", "spec-note",
                   "partImgCellHTML(p,{readonly:!!opts.readonly"):
        assert needle in card, needle
    # anchored key fields keep their order in the shared card
    order = [card.index(k) for k in
             ("موجودی فعلی", "قابل دسترس", "کد انبار", "پارت نامبر")]
    assert order == sorted(order)
    detail = function("renderPartDetail")
    assert "partSpecCardHTML(p)" in detail
    assert "partTitleHTML(p)" in detail
    # mutating actions stay on the part page, never in the card/preview
    for action in ("openEditPart", "askDeletePart", "openStockIn",
                   "openStockOut", "openMouserPart", "openPartHistory"):
        assert action not in card, action
        assert action not in function("myOrdPreview"), action
    # read-only: project reference is plain text, no navigation link
    assert "opts.readonly?esc(_prjRefLbl)" in card


def test_preview_image_enlarges_and_stays_readonly():
    cell = function("partImgCellHTML")
    assert "!opts.readonly&&ui.editMode&&permWarehouseFull()" in cell
    assert "data-part-img-readonly" in cell
    click = function("partImgCellClick")
    assert "partImgLightbox(img.src)" in click
    assert "cell.dataset.partImgReadonly" in click


def test_escape_closes_only_the_topmost_layer():
    esc = function("myOrdEsc")
    layers = [esc.index(k) for k in
              ("discard-wrap", "img-lightbox", "myOrdPreviewWrap",
               "adv-cat-panel:not([hidden])", "askDiscardModal")]
    assert layers == sorted(layers)
    assert "tpickClose(key)" in esc
    # closing the preview restores order-popup scroll/focus, rows intact
    close = function("myOrdClosePreview")
    assert "previewReturn" in close and "scrollTop" in close
    assert "MYORD.previewReturn={scrollTop" in function("myOrdPreview")
