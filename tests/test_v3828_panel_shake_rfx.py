"""v3.8.28: panel shake fix + hover-only admin float close button."""
import pathlib
HTML = pathlib.Path("app/frontend/index.html").read_text(encoding="utf-8")

def test_no_panel_backdrop_blur_or_spring():
    panel = HTML.split("#sideBar .side-inner{position:fixed")[1].split("}")[0]
    assert "backdrop-filter" not in panel
    assert "cubic-bezier(.22,1.32" not in HTML  # spring overshoot gone
    rail = HTML.split(".side-rail-icon{")[1].split("}")[0]
    assert "backdrop-filter" not in rail

def test_hover_intent():
    assert "reopenCooldownUntil=Date.now()+900" in HTML
    assert "},120);});" in HTML          # open delay
    assert "},450);});" in HTML          # close delay

def test_rfx_hover_only():
    rf_x = HTML.split(".req-float .rf-x{")[1].split("}")[0]
    assert "opacity:0" in rf_x and "pointer-events:none" in rf_x
    assert ".req-float:hover .rf-x,.req-float:focus-within .rf-x{opacity:1;pointer-events:auto}" in HTML

def test_decimal_kpi_fix_not_included():
    # owner deferred it («تغییر قبلی رو فراموش کن»)
    assert "faNum(Math.round(doneCost))" not in HTML
    assert "faNum(Math.round(pendCost))" not in HTML
