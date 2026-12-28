"""3.8.32: purchase link, stock-out dropdown, part history, Mouser UI."""
from pathlib import Path

INDEX = (Path(__file__).resolve().parent.parent
         / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
MAIN = (Path(__file__).resolve().parent.parent
        / "app" / "main.py").read_text(encoding="utf-8")


def test_stock_in_purchase_link_optional_and_logged():
    assert "key:'purchaseLink',label:'لینک خرید (اختیاری)'" in INDEX
    assert "purchaseLink:buyLink" in INDEX
    assert "purchaseLink:extra.purchaseLink||''" in INDEX
    assert 'row.get("purchaseLink")' in MAIN  # searchable in events


def test_stock_out_project_dropdown():
    seg = INDEX[INDEX.index("function openStockOut"):]
    seg = seg[:seg.index("function askDeletePart")]
    # v3.8.33: shared collapsed PBS project-tree picker (was a flat select);
    # «بدون پروژه‌ی هدف» is the picker's none row in projectPickField
    assert "projectPickField('project','نام پروژه / دلیل مصرف'" in seg
    assert "valueMode:'name'" in seg
    assert "sug:'project'" not in seg


def test_part_history_button_and_sections():
    assert "تاریخچه‌ی قطعه" in INDEX
    assert "function openPartHistory" in INDEX
    assert "/purchase-history?limit=200" in INDEX
    assert "خریدهای این قطعه" in INDEX
    assert "تغییرات مشخصات قطعه" in INDEX
    assert '@app.get("/api/parts/{part_id}/purchase-history")' in MAIN


def test_img_hint_unbold_and_chip_hover():
    assert ".img-drop-hint b{color:var(--text);font-weight:400}" in INDEX
    assert ".img-remove-chip:hover{background:#b91c1c;color:#fff" in INDEX


def test_mouser_button_only_with_link():
    assert "p.imgLink2?`<button class=\"primary\" onclick=\"openMouserPart" in INDEX


def test_mouser_key_not_password_and_no_rates():
    assert 'id="mouser-key" type="text"' in INDEX
    assert "-webkit-text-security:disc" in INDEX
    assert "تومان" not in INDEX
    assert "mouser-usd" not in INDEX and "mouserToman" not in INDEX
    assert '"usdRate"' not in MAIN and '"eurRate"' not in MAIN


def test_login_real_form():
    assert '<form id="lf-form" method="post"' in INDEX
    assert 'type="submit" class="primary" id="lf-ok"' in INDEX
    assert 'autocomplete="username"' in INDEX
    assert 'autocomplete="current-password"' in INDEX
