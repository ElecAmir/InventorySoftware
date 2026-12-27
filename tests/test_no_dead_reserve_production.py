"""Q9 (v90, DECIDED): the 'رزرو برای تولید' button idea was dropped.

User decision 2026-12-04: «من الان میتونم قطعات رو برای یک سفارش رزرو
کنم. اما برای یک سفارش تجمیعی نمیتونم کاری انجام بدم. به نظرم اون چیزی
که میگی رو بیخیال شو» — no button was added and no aggregate-order
reservation was built. The dead function askReserveProduction (zero
call sites) was deleted, and the two toasts that told the user to press
the non-existent button were reworded to point at the reservation
action that actually exists: the order page's «🔒 رزرو قطعات» button
(reserveOrderNow).

These assertions pin that: no UI text anywhere may point at the dropped
button, and the reworded toasts must keep pointing at the real button.
"""

from pathlib import Path

PAGE = Path(__file__).parents[1] / "app" / "frontend" / "index.html"


def source():
    return PAGE.read_text(encoding="utf-8")


def test_dead_ask_reserve_production_function_is_gone():
    # v90 Q9: the function was dead (zero call sites) and is deleted.
    assert "askReserveProduction" not in source()


def test_no_ui_text_points_at_dropped_button():
    # v90 Q9: the modal title and both misleading toasts used this
    # string; after the patch it must not appear anywhere in the page.
    assert "رزرو برای تولید" not in source()


def test_order_page_reserve_button_still_exists():
    # The real reservation action the toasts now route to.
    src = source()
    assert "🔒 رزرو قطعات" in src
    assert "reserveOrderNow(" in src


def test_reworded_toasts_point_at_real_button():
    src = source()
    # openReserveHint (project page — no reserve button there): routes
    # via «＋ سفارش جدید» to the order page's «رزرو قطعات».
    assert ("با «＋ سفارش جدید» یک سفارش ثبت کن و در صفحه‌ی سفارش "
            "«🔒 رزرو قطعات» را بزن") in src
    # askConsumeOrder (already on the order page): the button is in the
    # header of that same page.
    assert "دکمه‌ی «🔒 رزرو قطعات» در بالای همین صفحه را بزن" in src
