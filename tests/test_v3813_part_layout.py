"""v3.8.13: approved fixed part-page spec layout.

The four key fields stay anchored in the first row, the image keeps its
own column, and long text is clamped outside the field grid.
"""

from pathlib import Path

INDEX = Path(__file__).resolve().parents[1] / "app" / "frontend" / "index.html"


def source():
    return INDEX.read_text(encoding="utf-8")


def test_fixed_grid_structure_is_pinned():
    src = source()
    assert 'grid-template-areas:"fields image" "note note"' in src
    assert ".spec-fields{grid-area:fields;display:grid;" \
        "grid-template-columns:repeat(4,minmax(0,1fr))" in src
    assert ".spec-img{grid-area:image;" in src
    assert ".spec-note{grid-area:note;}" in src
    # Higher specificity than .spec-copy-txt{display:inline-block},
    # which would otherwise defeat the clamp.
    assert ".spec-long .spec-clamp{display:-webkit-box;" \
        "-webkit-line-clamp:2" in src
    assert "function specToggleLong(btn)" in src
    # The expand button hides itself when the clamp hides nothing.
    assert "function specClampSync()" in src
    assert "clamp.scrollHeight>clamp.clientHeight+1" in src
    assert "requestAnimationFrame(specClampSync);" in src


def test_key_fields_render_first_in_approved_order():
    src = source()
    # v3.8.38: the fixed-slot card moved verbatim into the shared
    # partSpecCardHTML (part page + order-popup eye preview).
    render = src[src.index("function partSpecCardHTML("):]
    positions = [
        render.index("spec('موجودی فعلی'"),
        render.index("spec('قابل دسترس'"),
        render.index("spec('کد انبار'"),
        render.index("spec('پارت نامبر'"),
        render.index("spec('نام قطعه'"),
    ]
    assert positions == sorted(positions)
    for field in ("qty", "available", "stockCode", "partNumber"):
        assert "field:'%s'" % field in render
    assert "cls:'spec-key'" in render


def test_note_is_bottom_row_and_long_attrs_are_clamped_rows():
    src = source()
    assert "const noteSpec=longSpec('یادداشت',p.note||'','note','spec-note');" in src
    assert "'<div class=\"spec-card\"><div class=\"spec-fields\">'" \
        "+specs+'</div>'+partImgCellHTML(p,{readonly:!!opts.readonly" in src
    assert "partSpecCardHTML(p)" in src  # part page renders the shared card
    assert "if(val.length>90)_longAttrs.push(" \
        "longSpec(esc(k),val,'attr:'+k,'spec-long-attr'));" in src
    assert "text.length>70" in src
    assert "onclick=\"specToggleLong(this)\">بیشتر</button>" in src


def test_narrow_layout_keeps_field_order_two_then_one_column():
    src = source()
    assert "@media(max-width:980px)" in src
    assert "@media(max-width:620px)" in src
    assert "@media(max-width:420px)" in src
    narrow = src[src.index("/* v3.8.13 responsive fixed spec grid"):]
    assert narrow.index("repeat(2,minmax(0,1fr))") < narrow.index(
        ".spec-fields{grid-template-columns:minmax(0,1fr);}")
