#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""نقطهٔ ورود پنل کنترل سرور — بدون پنجرهٔ کنسول.

روی این فایل در ویندوز دوبار کلیک کنید (پسوند ‎.pyw یعنی بدون
کنسول)، یا از خط فرمان اجرا کنید:

    python tools/control_panel/control_panel.pyw

پنل خودش پوشهٔ پروژه را پیدا می‌کند: اول از روی مسیر همین فایل به
بالا می‌گردد، بعد از روی پوشهٔ کاری، بعد از پوشه‌ای که قبلاً انتخاب
کرده‌اید (در ⁧AppData⁩ ذخیره می‌شود تا بعد از به‌روزرسانی هم بماند)؛
اگر هیچ‌کدام پیدا نشد، از شما می‌پرسد پوشهٔ پروژه کجاست. پس دیگر لازم
نیست پنل حتماً کنار کل پوشهٔ پروژه بماند.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _path in (_HERE, _ROOT):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _show_error(text):
    """Show a startup error without a console (pythonw has none)."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        _root = tk.Tk()
        _root.withdraw()
        messagebox.showerror("پنل کنترل سرور — خطا", text)
        _root.destroy()
    except Exception:
        pass


def main():
    try:
        from panel import main as panel_main
    except ImportError as exc:
        _show_error("راه‌اندازی پنل ممکن نشد: %s" % (exc,))
        return 2
    return panel_main()


if __name__ == "__main__":
    raise SystemExit(main())
