#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""پنل کنترل سرور — رابط گرافیکی Tkinter برای Inventory_Project.

جایگزین گرافیکی منوی server.bat: روشن/خاموش کردن سرور، وضعیت،
تغییر پورت، تغییر رمز عبور ادمین، نصب/تعمیر، راه‌اندازی خودکار و
بررسی به‌روزرسانی. همهٔ منطق در panel_logic.py است؛ این فایل فقط
دکمه‌ها و نمایش است و هیچ منطقی را خودش انجام نمی‌دهد.

استفاده:
    python tools/control_panel/control_panel.pyw
    (یا روی control_panel.pyw دوبار کلیک کنید)
    python tools/control_panel/panel.py

ساخت رابط در build_panel() انجام می‌شود تا بدون نمایشگر هم قابل
وارد کردن و تست باشد؛ main() فقط پنجره را می‌سازد، پوشهٔ پروژه را
پیدا می‌کند (ensure_root)، رابط را می‌سازد و حلقهٔ اصلی را اجرا
می‌کند.

چیدمان راست‌به‌چپ است (ورودی‌ها راست‌چین و کارت‌ها به راست
چسبیده‌اند). توجه: Tkinter مثل صفحهٔ وب چیدمان را آینه‌ای نمی‌کند؛
راست‌چینی و چسباندن به راست، نزدیک‌ترین تقریب ممکن است — آینه‌ای
کردن سطح پنجره (WS_EX_LAYOUTRTL) عمداً انجام نشده است.

محتوا داخل یک Canvas با نوار پیمایش است تا در صفحه‌های کوتاه یا
با مقیاس نمایش بالا چیزی بریده نشود؛ چرخ موس هم پیمایش می‌کند.

کارهای طولانی (نصب، روشن/خاموش کردن) در یک نخ جدا اجرا می‌شوند تا
پنجره قفل نکند؛ پیام‌ها از راه یک صف به نخ اصلی برمی‌گردند.

ظاهر (v3.5.8): سربرگ تیره، کارت‌های سفید با فاصلهٔ یکسان، دکمه‌های
هم‌عرض و رنگ‌بندی ثابت (سبز = روشن، قرمز = خاموش، فیروزه‌ای = اصلی).
"""

import ctypes
import os
import queue
import sys
import tempfile
import threading
import traceback

try:
    import tkinter as tk
    from tkinter import filedialog, font as tkfont, messagebox, ttk
except ImportError:  # pragma: no cover - tkinter is stdlib but optional
    tk = None
    filedialog = None
    tkfont = None
    messagebox = None
    ttk = None

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    import panel_logic as logic
except ImportError:  # package context: python -m tools.control_panel.panel
    from tools.control_panel import panel_logic as logic  # noqa: F401

ROOT = logic.project_root(_HERE)

# پالت پنل (v3.5.8): پس‌زمینهٔ روشن، سربرگ تیره، کارت سفید.
PANEL_PALETTE = {
    "bg": "#eef2f7",
    "card": "#ffffff",
    "text": "#1e293b",
    "header_bg": "#122b3c",
    "header_fg": "#ffffff",
    "accent": "#0f766e",
    "accent_dark": "#0b5d57",
    "go": "#15803d",
    "go_dark": "#116631",
    "stop": "#b91c1c",
    "stop_dark": "#991b1b",
    "ok": "#15803d",
    "warn": "#b45309",
    "muted": "#64748b",
    "border": "#d7dee8",
    "chip": "#1d4257",
}

# Right-to-left mark appended at the end of Persian lines: it keeps
# the paragraph direction stable when a line ends with a neutral
# character (a period after a Latin word, for example).
_RLM = "\u200f"


def _wrap_words(text, measure, max_px):
    """Split one LOGICAL line into pieces that fit in max_px pixels.

    measure(text) returns the pixel width of a string (tkinter.font
    .Font.measure). Words are never split; a single word wider than
    max_px is returned alone and the widget clips it rather than
    shuffling the reading order.
    """
    words = text.split(" ")
    lines, current = [], None
    for word in words:
        candidate = word if current is None else current + " " + word
        if current is None or measure(candidate) <= max_px:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current is not None:
        lines.append(current)
    return lines or [""]


# آیکون اختصاصی پنل کنترل (3٫5٫9): بشکه‌ها + کنسول کنترل، تا از آیکون
# برنامهٔ وب (بشکه‌ها + کلیپ‌بورد) در نوار وظیفه و میان‌برها تشخیص داده شود.
PANEL_ICON = os.path.normpath(
    os.path.join(os.path.dirname(_HERE), "build", "panel.ico"))


def _set_win_app_id():
    """Assign an explicit AppUserModelID before Tk init so the Windows taskbar
    uses panel.ico instead of pythonw.exe's default icon."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "InventoryProject.ControlPanel.3.6")
    except Exception:
        pass


def _apply_win32_icons(window):
    """Apply small + big HICON directly onto the top-level Win32 HWND."""
    if os.name != "nt" or not os.path.isfile(PANEL_ICON):
        return False
    try:
        user32 = ctypes.windll.user32
        wid = int(window.winfo_id())
        if not wid:
            return False
        hwnd = user32.GetAncestor(wid, 2) or user32.GetParent(wid) or wid
        lr_flags = 0x0010 | 0x0040  # LR_LOADFROMFILE | LR_DEFAULTSIZE
        h_small = user32.LoadImageW(None, PANEL_ICON, 1, 16, 16, 0x0010)
        h_big = user32.LoadImageW(None, PANEL_ICON, 1, 48, 48, 0x0010)
        if not h_big:
            h_big = user32.LoadImageW(None, PANEL_ICON, 1, 0, 0, lr_flags)
        if h_small:
            user32.SendMessageW(hwnd, 0x0080, 0, h_small)  # WM_SETICON ICON_SMALL
        if h_big:
            user32.SendMessageW(hwnd, 0x0080, 1, h_big)    # WM_SETICON ICON_BIG
        return bool(h_small or h_big)
    except Exception:
        return False


def _apply_app_icon(window):
    """Set the title-bar / taskbar icon; never fail because of it."""
    ok = False
    try:
        if not os.path.isfile(PANEL_ICON):
            return False
        window.iconbitmap(default=PANEL_ICON)
        try:
            window.iconbitmap(PANEL_ICON)
        except Exception:
            pass
        ok = True
    except Exception:
        pass
    try:
        if _apply_win32_icons(window):
            ok = True
    except Exception:
        pass
    return ok

# پیام «پوشهٔ پروژه پیدا نشد»: در وضعیت و در گزارش همهٔ دکمه‌ها یکی است.
_NOT_FOUND_STATUS = ("پوشهٔ پروژه پیدا نشد؛ «روشن کردن سرور» یا "
                     "«نصب / تعمیر» پوشهٔ پروژه را از شما می‌پرسد.")
_NOT_FOUND_LOG = ("No project folder selected; pick a folder that "
                  "contains app\\main.py to continue.")


# ---------------------------------------------------------------------------
# Root resolution (folder picker lives here, logic in panel_logic.py)
# ---------------------------------------------------------------------------

def _default_ask_directory():
    """Folder picker; None when filedialog is unavailable."""
    if filedialog is None:
        return None
    try:
        return filedialog.askdirectory(title="پوشهٔ پروژه را انتخاب کنید")
    except Exception:
        return None


def resolve_root(ask_directory=None):
    """Resolve the project root (discovery, else one folder pick)."""
    return logic.resolve_project_root(
        panel_file=_HERE,
        ask_directory=(ask_directory if ask_directory is not None
                       else _default_ask_directory))


def ensure_root(ask_directory=None):
    """Return the module-global ROOT, resolving it first if needed.

    Runs on the main thread only: it may open the folder picker.
    Returns the root, or None when the user cancels / nothing is found.
    """
    global ROOT
    if ROOT and logic.is_project_root(ROOT):
        return ROOT
    ROOT = resolve_root(ask_directory)
    return ROOT


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

class _Worker:
    """Run a function in a thread; results come back via a queue that
    the main loop drains with root.after()."""

    def __init__(self, root, log):
        self.root = root
        self.log = log
        self.jobs = queue.Queue()
        self._after_id = None
        # The 120 ms poll below must be cancelled when the window dies,
        # otherwise Tk complains about an "invalid command name" after
        # destroy (seen in the panel smoke test).
        try:
            self.root.bind("<Destroy>", self._on_destroy, add="+")
        except Exception:
            pass
        self._schedule()

    def _on_destroy(self, event):
        if event.widget is not self.root:
            return
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _schedule(self):
        try:
            self._after_id = self.root.after(120, self._poll)
        except Exception:
            self._after_id = None

    def _poll(self):
        self._after_id = None
        try:
            while True:
                kind, payload = self.jobs.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "done":
                    payload()
        except queue.Empty:
            pass
        self._schedule()

    def run(self, fn, done=None, log_prefix=""):
        def target():
            try:
                fn(lambda line: self.jobs.put(
                    ("log", (log_prefix + line) if log_prefix else line)))
            except Exception as exc:  # noqa: BLE001 - never crash the UI
                self.jobs.put(("log", "خطا: %s" % (exc,)))
            finally:
                if done:
                    self.jobs.put(("done", done))
        threading.Thread(target=target, daemon=True).start()


def _log_panel_error(text):
    """Append an error to %TEMP%/InventoryProject-panel-error.log.

    pythonw has no console, so an unhandled exception used to vanish and
    leave the user with an empty white window. Never raises.
    """
    try:
        path = os.path.join(tempfile.gettempdir(),
                            "InventoryProject-panel-error.log")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n" + ("-" * 70) + "\n")
    except Exception:
        pass


def _show_startup_error(root, exc):
    """Draw the traceback inside the window instead of a blank white page."""
    text = "".join(traceback.format_exception(
        type(exc), exc, exc.__traceback__))
    _log_panel_error(text)
    try:
        root.deiconify()
        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="راه‌اندازی پنل با خطا متوقف شد",
                  font=("Tahoma", 12, "bold"), anchor="e").pack(fill="x")
        ttk.Label(frame,
                  text="جزئیات زیر را برای پشتیبانی بفرستید. نسخهٔ کامل در "
                       "%TEMP%\\InventoryProject-panel-error.log ذخیره شد.",
                  wraplength=640, justify="right",
                  anchor="e").pack(fill="x", pady=(6, 10))
        box = tk.Text(frame, height=22, wrap="word", font=("Consolas", 9),
                      relief="flat", bg="#fff5f5", fg="#7f1d1d")
        box.insert("1.0", text)
        box.config(state="disabled")
        box.pack(fill="both", expand=True)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def _configure_styles(root):
    """One place for the whole look (fonts, colours, button states)."""
    pal = PANEL_PALETTE
    style = ttk.Style(root)
    try:
        # 'clam' honours custom colours; the native 'vista' theme ignores them.
        style.theme_use("clam")
    except Exception:
        pass

    base_font = ("Tahoma", 10)
    style.configure(".", font=base_font)
    style.configure("TFrame", background=pal["bg"])
    style.configure("TLabel", background=pal["bg"], foreground=pal["text"],
                    font=base_font)
    style.configure("TButton", font=base_font, padding=(12, 6))

    # Cards
    style.configure("Card.TLabelframe", background=pal["card"],
                    bordercolor=pal["border"], borderwidth=1,
                    relief="solid")
    style.configure("Card.TLabelframe.Label", background=pal["card"],
                    foreground=pal["accent"], font=("Tahoma", 10, "bold"))
    style.configure("Card.TFrame", background=pal["card"])
    style.configure("Card.TLabel", background=pal["card"],
                    foreground=pal["text"])
    style.configure("Hint.TLabel", background=pal["card"],
                    foreground=pal["muted"], font=("Tahoma", 9))
    style.configure("Value.TLabel", background=pal["card"],
                    foreground=pal["text"], font=("Tahoma", 10, "bold"))
    style.configure("CardTitle.TLabel", background=pal["card"],
                    foreground=pal["accent"], font=("Tahoma", 10, "bold"))

    # Header band
    style.configure("Header.TFrame", background=pal["header_bg"])
    style.configure("Header.TLabel", background=pal["header_bg"],
                    foreground=pal["header_fg"], font=("Tahoma", 15, "bold"))
    style.configure("HeaderSub.TLabel", background=pal["header_bg"],
                    foreground="#9fc3d4", font=("Tahoma", 9))
    style.configure("HeaderVersion.TLabel", background=pal["chip"],
                    foreground="white", font=("Tahoma", 9), padding=(8, 3))

    # Buttons
    style.configure("Primary.TButton", font=("Tahoma", 10, "bold"),
                    padding=(14, 7), background=pal["accent"],
                    foreground="white")
    style.map("Primary.TButton",
              background=[("active", pal["accent_dark"]),
                          ("disabled", "#94a3b8")])
    style.configure("Go.TButton", font=("Tahoma", 11, "bold"),
                    padding=(14, 8), background=pal["go"], foreground="white")
    style.map("Go.TButton",
              background=[("active", pal["go_dark"]),
                          ("disabled", "#94a3b8")])
    style.configure("Stop.TButton", font=("Tahoma", 11, "bold"),
                    padding=(14, 8), background=pal["stop"],
                    foreground="white")
    style.map("Stop.TButton",
              background=[("active", pal["stop_dark"]),
                          ("disabled", "#94a3b8")])
    style.configure("Ghost.TButton", font=("Tahoma", 10),
                    padding=(12, 6))

    # Paired buttons inside the narrow cards: slightly tighter
    # padding so both still fit side by side at the minimum
    # window width instead of clipping at the card edge.
    style.configure("Pair.TButton", font=base_font, padding=(10, 6))
    style.configure("PrimaryPair.TButton",
                    font=("Tahoma", 10, "bold"), padding=(10, 7),
                    background=pal["accent"], foreground="white")
    style.map("PrimaryPair.TButton",
              background=[("active", pal["accent_dark"]),
                          ("disabled", "#94a3b8")])

    # Entries
    style.configure("TEntry", font=("Tahoma", 10), padding=5)


def _card(parent, title):
    """A white card with its title inside, at the top-right (RTL).

    Returns the OUTER frame (place this one); children go to
    outer._card_body. The title is a real ttk.Label on purpose:
    the clam theme draws Labelframe titles without bidi/shaping,
    so a Persian title came out reversed and disconnected
    (verified: the Port card title rendered as isolated letters
    in reverse order, while body labels shaped correctly).
    """
    outer = tk.Frame(parent, bg=PANEL_PALETTE["card"],
                     highlightthickness=1,
                     highlightbackground=PANEL_PALETTE["border"])
    ttk.Label(outer, text=title, style="CardTitle.TLabel",
              anchor="e").pack(fill="x", padx=14, pady=(8, 0))
    body = ttk.Frame(outer, style="Card.TFrame",
                     padding=(14, 6, 14, 12))
    body.pack(fill="both", expand=True)
    outer._card_body = body
    return outer


def _hint(parent, text, kind="card"):
    """Muted explanation label, registered for dynamic wraplength.

    kind is "card" (inside a half-width card) or "full" (across
    the whole panel). The wraplength is recomputed from the canvas
    width on every resize by build_panel(); 260 is only the
    pre-layout placeholder. The registry lives on the inner frame
    as _panel_wrapped; we climb the master chain to find it.
    """
    lbl = ttk.Label(parent, text=text + _RLM, style="Hint.TLabel",
                    wraplength=260, justify="right", anchor="e")
    widget = parent
    while widget is not None:
        registry = getattr(widget, "_panel_wrapped", None)
        if registry is not None:
            registry.append((lbl, kind))
            break
        widget = getattr(widget, "master", None)
    return lbl


def _form_row(parent, row, label, widget, columnspan=1):
    """Label on the right, widget on the left (RTL form row).

    Tk grids grow left-to-right, so the label must go in the LAST
    column (visually the right one) and the entry fills the first
    column to its left. (The previous version put the label in
    column 0 -- visually left -- despite this docstring.)
    """
    lbl = ttk.Label(parent, text=label, style="Card.TLabel", anchor="e")
    lbl.grid(row=row, column=1, sticky="e", padx=(8, 0), pady=4)
    parent.columnconfigure(0, weight=1)
    widget.grid(row=row, column=0, columnspan=columnspan, sticky="ew", pady=4)
    return lbl


def build_panel(tk_root, project_root, auto_refresh=True):
    """Build the whole panel UI inside tk_root; no mainloop call.

    project_root is the root main() resolved (== the global ROOT);
    pass None when no project folder was found — the panel still
    opens, the version label shows "—" (never "0.0.0") and every
    action asks for the folder first. With auto_refresh=False no
    status refresh runs (deterministic for tests). Returns a dict of
    the widgets and helpers the tests / main() need.
    """
    _configure_styles(tk_root)
    pal = PANEL_PALETTE

    # ---- scrollable content: scrollbar on the left (RTL); the inner
    # frame is a canvas window anchored NW at (0, 0) whose width always
    # tracks the canvas width, so the content can never be pushed
    # off-screen or clipped on the right. (The previous anchor="ne"
    # with coords(width, 0) left the embedded window at its requested
    # size anchored to a moving point: the panel opened blank-white
    # and only appeared after maximize forced a redraw.)
    scrollbar = ttk.Scrollbar(tk_root, orient="vertical")
    scrollbar.pack(side="left", fill="y")
    canvas = tk.Canvas(tk_root, highlightthickness=0, bg=pal["bg"],
                       yscrollcommand=scrollbar.set)
    scrollbar.config(command=canvas.yview)
    canvas.pack(side="right", fill="both", expand=True)

    inner = ttk.Frame(canvas, padding=18)
    _window = canvas.create_window(0, 0, window=inner, anchor="nw")

    # Labels whose wraplength depends on the width: appended by
    # _hint() and by the inline labels below ("card" = inside a
    # half-width card, "full" = across the panel). Recomputed from
    # the canvas width on every resize so text always wraps INSIDE
    # the visible width. (The old fixed 520/560 wraplengths forced a
    # ~1140 px requested width into a 760 px window, and the overflow
    # clipped the first letters of right-aligned Persian lines.)
    wrapped = []
    inner._panel_wrapped = wrapped

    def _apply_wraplengths(width):
        full = max(200, width - 76)
        card = max(170, (width - 140) // 2)
        for lbl, kind in wrapped:
            want = card if kind == "card" else full
            try:
                if int(lbl.cget("wraplength")) != want:
                    lbl.config(wraplength=want)
            except Exception:
                pass

    def _update_scrollregion():
        # Total height == content height, so scrolling to the very
        # bottom always reaches the last card. The embedded window
        # height is deliberately NOT forced here: the canvas tracks
        # the requested height itself, the resulting <Configure> on
        # the inner frame re-runs this, and forcing a stale height
        # would suppress that event and strand the region below the
        # real content (last cards clipped at the bottom).
        w = canvas.winfo_width()
        if w <= 1:
            w = inner.winfo_reqwidth()
        h = max(inner.winfo_reqheight(), canvas.winfo_height())
        canvas.configure(scrollregion=(0, 0, w, h))

    def _on_canvas_configure(event):
        if event.width <= 1:  # pre-layout 1x1 configure: ignore
            return
        canvas.itemconfigure(_window, width=event.width)
        _apply_wraplengths(event.width)
        _update_scrollregion()

    canvas.bind("<Configure>", _on_canvas_configure)
    inner.bind("<Configure>", lambda event: _update_scrollregion())

    # Mouse wheel: scroll by pixels and accumulate fractional deltas,
    # so high-resolution wheels / precision touchpads (deltas smaller
    # than one 120-notch) still scroll instead of landing on integer
    # division and doing nothing. +-60 px per notch.
    _wheel = {"acc": 0}

    def _scroll_by_px(dy):
        try:
            _x0, _y0, _x1, total = [float(v) for v in
                                    str(canvas.cget("scrollregion")).split()]
        except Exception:
            return
        view_h = canvas.winfo_height()
        if total <= view_h or total <= 0:
            return
        top = canvas.yview()[0] * total
        new_top = min(max(top + dy, 0.0), total - view_h)
        canvas.yview_moveto(new_top / total)

    def _on_mousewheel(event):
        _wheel["acc"] += event.delta
        steps = int(_wheel["acc"] / 120)
        if steps:
            _wheel["acc"] -= steps * 120
            _scroll_by_px(-steps * 60)

    def _on_button4(event):
        _scroll_by_px(-60)

    def _on_button5(event):
        _scroll_by_px(60)

    tk_root.bind_all("<MouseWheel>", _on_mousewheel)
    tk_root.bind_all("<Button-4>", _on_button4)
    tk_root.bind_all("<Button-5>", _on_button5)

    # Keyboard scrolling while the canvas itself has focus (arrow and
    # Page keys keep working in entries/text -- those have focus then).
    def _key_scroll(dy):
        _scroll_by_px(dy)
        return "break"

    canvas.bind("<Button-1>", lambda event: canvas.focus_set())
    canvas.bind("<Down>", lambda event: _key_scroll(60))
    canvas.bind("<Up>", lambda event: _key_scroll(-60))
    canvas.bind("<Next>",
                lambda event: _key_scroll(
                    max(canvas.winfo_height() * 9 // 10, 60)))
    canvas.bind("<Prior>",
                lambda event: _key_scroll(
                    -max(canvas.winfo_height() * 9 // 10, 60)))
    canvas.bind("<Home>",
                lambda event: (canvas.yview_moveto(0.0), "break")[1])
    canvas.bind("<End>",
                lambda event: (canvas.yview_moveto(1.0), "break")[1])

    def _canvas_enter(event):
        # Hovering the page gives the canvas keyboard focus for the
        # keys above -- but never steal it from an Entry being typed in.
        try:
            cur = tk_root.focus_get()
            if cur is None or str(cur) == str(canvas):
                canvas.focus_set()
        except Exception:
            pass

    canvas.bind("<Enter>", _canvas_enter)

    # Windows wheel, any delta: subclass every panel HWND's window
    # procedure and intercept WM_MOUSEWHEEL *before* Tk sees it. Tk
    # drops wheel events whose delta is smaller than one notch
    # (120) -- precision touchpads and high-resolution wheels send
    # exactly those -- so with Tk bindings alone the wheel was dead
    # everywhere and only dragging the scrollbar worked. The
    # subclass swallows the message, accumulates any delta, and
    # scrolls by pixels on idle (+-60 px per notch, smooth for
    # touchpads). The Tk bindings above stay as fallback for
    # anything not subclassed (and for synthetic events).
    def _install_wheel_subclass():
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes as _wt
        except Exception:
            return
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        GWLP_WNDPROC, WM_MOUSEWHEEL = -4, 0x020A
        procs = {}
        state = {"delta": 0, "queued": False}
        try:
            user32.SetWindowLongPtrW.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.CallWindowProcW.argtypes = [
                ctypes.c_void_p, _wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
            user32.CallWindowProcW.restype = ctypes.c_ssize_t
            user32.DefWindowProcW.argtypes = [
                _wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
            user32.DefWindowProcW.restype = ctypes.c_ssize_t
            user32.EnumChildWindows.argtypes = [
                _wt.HWND,
                ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM),
                _wt.LPARAM]
        except Exception:
            return

        def _poll_wheel():
            # Runs on the Tk thread via after(): drains the delta the
            # window procedure accumulated. The WndProc callback must
            # never call Tk itself (re-entrancy inside Tcl's event
            # dispatch crashes the interpreter), so it only adds to
            # state["delta"] and this poll does the scrolling.
            try:
                total = state["delta"]
                if total:
                    state["delta"] = 0
                    _scroll_by_px(-total * 0.5)
            except Exception:
                pass
            try:
                tk_root.after(40, _poll_wheel)
            except Exception:
                pass

        def _proc(hwnd, msg, wparam, lparam):
            try:
                if msg == WM_MOUSEWHEEL:
                    delta = ctypes.c_short(
                        (int(wparam) >> 16) & 0xFFFF).value
                    if delta:
                        state["delta"] += delta
                    return 0
            except Exception:
                pass
            orig = procs.get(int(hwnd)) or 0
            try:
                if orig:
                    return user32.CallWindowProcW(
                        ctypes.c_void_p(orig), hwnd, msg, wparam, lparam)
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
            except Exception:
                return 0

        try:
            proc_cb = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, _wt.HWND, _wt.UINT, _wt.WPARAM,
                _wt.LPARAM)(_proc)
        except Exception:
            return
        # The callback and tables stay alive on the root widget.
        tk_root._wheel_subclass_state = (proc_cb, procs, state)
        try:
            tk_root.after(40, _poll_wheel)
        except Exception:
            pass

        def _try_install():
            hwnds = [int(tk_root.winfo_id())]
            CB = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)

            def _collect(h, _lp):
                hwnds.append(int(h))
                return True

            try:
                user32.EnumChildWindows(
                    ctypes.c_void_p(hwnds[0]), CB(_collect), 0)
            except Exception:
                pass
            for h in hwnds:
                if h in procs:
                    continue
                try:
                    kernel32.SetLastError(0)
                    orig = user32.SetWindowLongPtrW(
                        ctypes.c_void_p(h), GWLP_WNDPROC,
                        ctypes.cast(proc_cb, ctypes.c_void_p))
                    if orig and kernel32.GetLastError() == 0:
                        procs[h] = orig
                except Exception:
                    pass
            return bool(procs)

        def _restore_wheel_procs(event=None):
            if event is not None and event.widget is not tk_root:
                return
            for h, orig in list(procs.items()):
                try:
                    user32.SetWindowLongPtrW(
                        ctypes.c_void_p(h), GWLP_WNDPROC,
                        ctypes.c_void_p(orig))
                except Exception:
                    pass
            procs.clear()

        try:
            tk_root.bind("<Destroy>", _restore_wheel_procs, add="+")
        except Exception:
            pass

        # Child HWNDs may not exist until the window is first mapped
        # (main() builds while withdrawn): install now what exists,
        # and retry once on the first <Map> for the rest.
        _try_install()

        def _on_first_map(event=None):
            try:
                tk_root.unbind("<Map>", _map_id[0])
            except Exception:
                pass
            _try_install()

        _map_id = [None]
        try:
            _map_id[0] = tk_root.bind("<Map>", _on_first_map, add="+")
        except Exception:
            pass
        # Some HWNDs (the log Text) are created after that first
        # attempt; retry shortly after build so every panel window
        # ends up subclassed (installed ones are skipped).
        for _delay in (300, 1500):
            try:
                tk_root.after(_delay, _try_install)
            except Exception:
                pass

    _install_wheel_subclass()


    pad = inner

    # ---- header band: title + version (never "0.0.0") ----
    if project_root and logic.is_project_root(project_root):
        _version = logic.read_version(project_root)["version"]
    else:
        _version = ""
    if _version and _version != "0.0.0":
        version_var = tk.StringVar(
            value="نسخه " + logic.fa_digits(_version))
    else:
        version_var = tk.StringVar(value="—")
    header = ttk.Frame(pad, style="Header.TFrame", padding=(16, 12))
    header.pack(fill="x", pady=(0, 12))
    # RTL header: title block stacked at the right (start side),
    # version chip alone at the left (end), vertically centered.
    header_text = ttk.Frame(header, style="Header.TFrame")
    header_text.pack(side="right")
    title_label = ttk.Label(header_text, text="پنل کنترل سرور انبار",
                            style="Header.TLabel", anchor="e")
    title_label.pack(fill="x")
    header_sub = ttk.Label(header_text, text="Inventory Project",
                           style="HeaderSub.TLabel", anchor="e")
    header_sub.pack(fill="x", pady=(2, 0))
    version_label = ttk.Label(header, textvariable=version_var,
                              style="HeaderVersion.TLabel",
                              anchor="center")
    version_label.pack(side="left", fill="y", padx=(0, 8))

    # ---- status card ----
    status_frame = _card(pad, "وضعیت سرور")
    status_frame.pack(fill="x", pady=(0, 10))
    status_top = ttk.Frame(status_frame._card_body, style="Card.TFrame")
    status_top.pack(fill="x")
    ttk.Label(status_top, text="وضعیت", style="Value.TLabel",
              anchor="e").pack(side="right")
    status_dot = ttk.Label(status_top, text="●", style="Card.TLabel",
                           font=("Tahoma", 13))
    # Dot AFTER the label in reading order: it sits at the left
    # (sentence-end) side, not at the start of the row.
    status_dot.pack(side="right", padx=(4, 0))
    status_var = tk.StringVar(value="در حال بررسی وضعیت…" + _RLM)
    status_label = ttk.Label(status_frame._card_body, textvariable=status_var,
                             wraplength=560, justify="right", anchor="e",
                             style="Card.TLabel")
    status_label.pack(fill="x", padx=(0, 12), pady=(8, 0))
    wrapped.append((status_label, "full"))
    # Card actions live in a bottom row, right-aligned (start
    # side in RTL) -- the same rule every other card follows.
    refresh_btn = ttk.Button(status_frame._card_body, text="به‌روزرسانی وضعیت",
                             style="Ghost.TButton")
    refresh_btn.pack(anchor="e", pady=(8, 0))

    def _status_changed(*_args):
        # The status text grew/shrank: keep the scroll region exact
        # so the last cards stay reachable at any size. Double
        # after_idle: the first idle round runs the geometry update
        # for the new text, the second reads the fresh height.
        try:
            tk_root.after_idle(
                lambda: tk_root.after_idle(_update_scrollregion))
        except Exception:
            pass

    status_var.trace_add("write", _status_changed)

    # ---- log area (defined before the worker needs it) ----
    log_frame = _card(pad, "Events")
    log_frame.pack(fill="both", expand=True, pady=(0, 10))
    # The Events log is English/LTR by design: tk.Text has no bidi
    # layout, and the old attempt at visual-order Persian still
    # read backwards on some machines. Plain English lines need
    # no reordering at all -- they are drawn left to right exactly
    # as appended, in a Latin monospace font.
    log_text = tk.Text(log_frame._card_body, height=8,
                       font=("Consolas", 9),
                       wrap="none", state="disabled", relief="flat",
                       bg="#f8fafc", fg=pal["text"],
                       highlightthickness=1,
                       highlightbackground=pal["border"])
    # Left-justified tag (tk.Text has no -justify option) applied
    # to every line inserted by append_log below. wrap="none" on
    # purpose: every line handed to the widget is already wrapped
    # by _log_visual_lines, so letting Tk wrap it again could
    # still break a sentence at the wrong word.
    log_text.tag_configure("ltr", justify="left")
    log_text.pack(fill="both", expand=True)

    # The log keeps the logical messages so a window resize can
    # re-wrap them; the widget itself only ever holds visual lines.
    log_font = tkfont.Font(root=tk_root, font=log_text.cget("font"))
    log_history = []
    log_width = [0]

    def _log_usable_width():
        """Pixels available for one visual line of the log box."""
        width = log_text.winfo_width()
        if width <= 1:  # not mapped yet: no wrapping information
            return 0
        chrome = (2 * int(log_text.cget("highlightthickness")) +
                  2 * int(log_text.cget("borderwidth")) +
                  2 * int(float(log_text.cget("padx"))) + 14)
        return max(80, width - chrome)

    def _log_visual_lines(line):
        """Logical message -> list of ready-to-draw lines.

        English/LTR: lines are drawn exactly as appended. Physical
        lines first (a traceback after a header must not be wrapped
        across its own break), then each wrapped in logical order
        so a long line is not clipped by the widget's wrap="none".
        No word reordering, no marks.
        """
        width = _log_usable_width()
        out = []
        for text in line.rstrip().splitlines() or [""]:
            if width == 0:  # not mapped yet: re-wrapped on resize
                parts = [text]
            else:
                parts = _wrap_words(text, log_font.measure, width)
            out.extend(parts)
        return out

    def _log_insert(line):
        for visual in _log_visual_lines(line):
            log_text.insert("end", visual + "\n", "ltr")

    def _log_at_bottom():
        return log_text.yview()[1] >= 0.999

    def _log_rerender():
        stick = _log_at_bottom()
        log_text.config(state="normal")
        log_text.delete("1.0", "end")
        for line in log_history:
            _log_insert(line)
        if stick:
            log_text.see("end")
        log_text.config(state="disabled")

    def append_log(line):
        log_history.append(line)
        stick = _log_at_bottom()
        log_text.config(state="normal")
        _log_insert(line)
        if stick:
            log_text.see("end")
        log_text.config(state="disabled")

    def _log_resized(event):
        # Re-wrap when the box gets wider/narrower: the stored lines
        # are logical, so nothing is lost by drawing them again.
        if abs(event.width - log_width[0]) < 6:
            return
        log_width[0] = event.width
        _log_rerender()

    log_text.bind("<Configure>", _log_resized)

    worker = _Worker(tk_root, append_log)

    def render_status(st):
        version = st.get("version") or ""
        if version and version != "0.0.0":
            lines = ["نسخه: %s" % logic.fa_digits(version)]
            version_var.set("نسخه " + logic.fa_digits(version))
        else:
            lines = ["نسخه: —"]
            version_var.set("—")
        if st["label"]:
            lines.append(st["label"])
        if st["running"]:
            # Tk labels lay out an LTR paragraph: segments appear in
            # logical order left-to-right. A trailing Latin segment
            # would therefore land at the visual START of the RTL
            # line, so the PID segment goes first in the string
            # (it ends up at the visual end, where it belongs).
            if st["pid"]:
                lines.append("(PID %d) سرور: در حال اجرا روی پورت %s"
                             % (st["pid"], logic.fa_digits(st["port"])))
            else:
                lines.append("سرور: در حال اجرا روی پورت %s"
                             % logic.fa_digits(st["port"]))
            summary = logic.license_summary(st["license"])
            if summary:
                lines.append("لایسنس: " + summary)
            elif st["license_error"]:
                lines.append("لایسنس: " + st["license_error"])
            status_label.configure(foreground=pal["ok"])
            status_dot.configure(foreground=pal["ok"])
        elif st["port_state"] == "FOREIGN":
            lines.append("سرور: خاموش است؛ پورت %s را برنامهٔ دیگری گرفته "
                         "است." % logic.fa_digits(st["port"]))
            status_label.configure(foreground=pal["warn"])
            status_dot.configure(foreground=pal["warn"])
        elif st["port_state"] == "NONE":
            lines.append("سرور: خاموش است؛ هیچ پورت آزادی در بازهٔ 8000 تا "
                         "8009 نیست.")
            status_label.configure(foreground=pal["muted"])
            status_dot.configure(foreground=pal["muted"])
        else:
            lines.append("سرور: خاموش است؛ پورت %s آزاد است."
                         % logic.fa_digits(st["port"]))
            status_label.configure(foreground=pal["muted"])
            status_dot.configure(foreground=pal["muted"])
        # Address line: URL segment first in the string (Tk lays out
        # LTR), so it lands at the visual END of the RTL line and
        # «آدرس» reads first. Latin port digits keep it copyable.
        # (Directional isolates were tried first, but Tahoma has no
        # glyphs for them and Tk drew visible boxes around the URL.)
        lines.append("http://localhost:%d" % st["port"] + " :آدرس")
        auto = {"installed": "نصب شده است",
                "not_installed": "نصب نشده است",
                "unknown": "نامشخص است (شاید نیاز به ادمین باشد)",
                "unsupported": "در این سیستم بررسی نمی‌شود"}.get(
                    st["autostart"], st["autostart"])
        lines.append("راه‌اندازی خودکار: " + auto)
        if not st["is_admin"]:
            lines.append("پنل با دسترسی معمولی اجرا شده است؛ نصب "
                         "راه‌اندازی خودکار و فایروال به تأیید ادمین نیاز "
                         "دارند.")
        status_var.set("\n".join(line + _RLM for line in lines))

    def refresh_status():
        if not ROOT or not logic.is_project_root(ROOT):
            status_var.set(_NOT_FOUND_STATUS + _RLM)
            version_var.set("—")
            refresh_btn.config(state="normal")
            return
        refresh_btn.config(state="disabled")
        status_var.set("در حال بررسی وضعیت…" + _RLM)

        def work(emit):
            st = logic.server_status(ROOT)
            worker.jobs.put(("done", lambda: _after_status(st)))

        def _after_status(st):
            render_status(st)
            refresh_btn.config(state="normal")

        worker.run(work)

    refresh_btn.config(command=refresh_status)

    # ---- server control: equal-width action buttons ----
    ctrl_frame = _card(pad, "کنترل سرور")
    ctrl_frame.pack(fill="x", pady=(0, 10))
    ctrl_row = ttk.Frame(ctrl_frame._card_body, style="Card.TFrame")
    ctrl_row.pack(fill="x")
    for col in range(3):
        ctrl_row.columnconfigure(col, weight=1, uniform="server-buttons")
    start_btn = ttk.Button(ctrl_row, text="روشن کردن سرور",
                           style="Go.TButton")
    stop_btn = ttk.Button(ctrl_row, text="خاموش کردن سرور",
                          style="Stop.TButton")
    open_btn = ttk.Button(ctrl_row, text="باز کردن در مرورگر",
                          style="Ghost.TButton")
    # RTL: the primary action (start) sits on the right.
    start_btn.grid(row=0, column=2, sticky="ew", padx=(4, 0))
    stop_btn.grid(row=0, column=1, sticky="ew", padx=4)
    open_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))

    def on_start():
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        start_btn.config(state="disabled")
        append_log("Starting server…")

        def work(emit):
            result = logic.start_server(root_now)
            emit(result["message"])
            worker.jobs.put(("done", lambda: _after_start(result)))

        def _after_start(result):
            start_btn.config(state="normal")
            refresh_status()

        worker.run(work)

    def on_stop():
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        stop_btn.config(state="disabled")
        append_log("Stopping server…")

        def work(emit):
            result = logic.stop_server(root_now)
            emit(result["message"])
            worker.jobs.put(("done", lambda: _after_stop(result)))

        def _after_stop(result):
            stop_btn.config(state="normal")
            refresh_status()

        worker.run(work)

    def on_open():
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        port = logic.read_configured_port(root_now)
        ok, message = logic.open_in_browser(port)
        append_log(message)
        if not ok:
            messagebox.showwarning("هشدار", message)

    start_btn.config(command=on_start)
    stop_btn.config(command=on_stop)
    open_btn.config(command=on_open)

    # ---- two-column card grid (RTL: first column is the right one) ----
    grid = ttk.Frame(pad)
    grid.pack(fill="x")
    grid.columnconfigure(0, weight=1, uniform="cards")
    grid.columnconfigure(1, weight=1, uniform="cards")

    # ---- port ----
    port_frame = _card(grid, "پورت")
    port_frame.grid(row=0, column=1, sticky="nsew", padx=(0, 5), pady=(0, 10))
    if project_root and logic.is_project_root(project_root):
        _port = logic.read_configured_port(project_root)
    else:
        _port = 8000
    port_var = tk.StringVar(value=str(_port))
    port_entry = ttk.Entry(port_frame._card_body, textvariable=port_var, width=8,
                           font=("Tahoma", 10), justify="right")
    _form_row(port_frame._card_body, 0, "پورت فعلی:", port_entry)
    _hint(port_frame._card_body, "بازهٔ پیشنهادی: 8000 تا 8009. بعد از تغییر، سرور را "
                      "خاموش و دوباره روشن کنید.").grid(
        row=1, column=0, columnspan=2, sticky="ew", padx=(0, 12), pady=(2, 6))
    port_btn_row = ttk.Frame(port_frame._card_body, style="Card.TFrame")
    port_btn_row.grid(row=2, column=0, columnspan=2, sticky="ew")
    port_btn_row.columnconfigure(0, weight=1, uniform="port-buttons")
    port_btn_row.columnconfigure(1, weight=1, uniform="port-buttons")
    change_port_btn = ttk.Button(port_btn_row, text="تغییر پورت",
                                style="PrimaryPair.TButton")
    change_port_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))
    auto_port_btn = ttk.Button(port_btn_row,
                               text="انتخاب خودکار پورت آزاد", style="Pair.TButton")
    auto_port_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))

    def on_change_port(auto=False):
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        if not auto:
            port, err = logic.validate_panel_port(port_var.get())
            if err:
                append_log(err)
                messagebox.showwarning("هشدار", err)
                return
        change_port_btn.config(state="disabled")
        auto_port_btn.config(state="disabled")

        def work(emit):
            if auto:
                result = logic.change_port(root_now, auto=True)
            else:
                result = logic.change_port(root_now,
                                           new_port=port_var.get().strip())
            emit(result["message"])
            worker.jobs.put(("done", lambda: _after_port(result)))

        def _after_port(result):
            port_var.set(str(logic.read_configured_port(root_now)))
            change_port_btn.config(state="normal")
            auto_port_btn.config(state="normal")
            refresh_status()

        worker.run(work)

    change_port_btn.config(command=lambda: on_change_port(auto=False))
    auto_port_btn.config(command=lambda: on_change_port(auto=True))

    # ---- autostart ----
    auto_frame = _card(grid, "راه‌اندازی خودکار")
    auto_frame.grid(row=0, column=0, sticky="nsew", padx=(5, 0), pady=(0, 10))
    _hint(auto_frame._card_body,
          "با ورود به ویندوز، سرور خودبه‌خود روشن می‌شود. نصب و حذف آن به "
          "تأیید ادمین نیاز دارد؛ اگر پنجرهٔ تأیید را رد کنید، کاری انجام "
          "نمی‌شود.").pack(fill="x", padx=(0, 12), pady=(0, 6))
    auto_btn_row = ttk.Frame(auto_frame._card_body, style="Card.TFrame")
    auto_btn_row.pack(fill="x")
    auto_btn_row.columnconfigure(0, weight=1, uniform="auto-buttons")
    auto_btn_row.columnconfigure(1, weight=1, uniform="auto-buttons")
    install_auto_btn = ttk.Button(auto_btn_row,
                                  text="نصب راه‌اندازی خودکار",
                                  style="PrimaryPair.TButton")
    install_auto_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))
    uninstall_auto_btn = ttk.Button(auto_btn_row,
                                    text="حذف راه‌اندازی خودکار", style="Pair.TButton")
    uninstall_auto_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))

    def on_autostart(install):
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        install_auto_btn.config(state="disabled")
        uninstall_auto_btn.config(state="disabled")
        append_log("Working…; if an admin confirmation window "
                   "opens, confirm it…")

        def work(emit):
            if install:
                result = logic.install_autostart(root_now)
            else:
                result = logic.uninstall_autostart(root_now)
            emit(result["message"])
            worker.jobs.put(("done", _after_auto))

        def _after_auto():
            install_auto_btn.config(state="normal")
            uninstall_auto_btn.config(state="normal")
            refresh_status()

        worker.run(work)

    install_auto_btn.config(command=lambda: on_autostart(True))
    uninstall_auto_btn.config(command=lambda: on_autostart(False))

    # ---- admin password ----
    pass_frame = _card(grid, "رمز عبور ادمین")
    pass_frame.grid(row=1, column=1, sticky="nsew", padx=(0, 5), pady=(0, 10))
    pass1_var = tk.StringVar()
    pass2_var = tk.StringVar()
    pass1_entry = ttk.Entry(pass_frame._card_body, textvariable=pass1_var, show="•",
                            font=("Tahoma", 10), justify="right")
    _form_row(pass_frame._card_body, 0, "رمز جدید:", pass1_entry)
    pass2_entry = ttk.Entry(pass_frame._card_body, textvariable=pass2_var, show="•",
                            font=("Tahoma", 10), justify="right")
    _form_row(pass_frame._card_body, 1, "تکرار رمز:", pass2_entry)
    pass_btn = ttk.Button(pass_frame._card_body, text="تغییر رمز عبور",
                          style="Primary.TButton")
    pass_btn.grid(row=2, column=0, columnspan=2, sticky="e", pady=(6, 0))

    def on_change_password():
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        new = pass1_var.get()
        confirm = pass2_var.get()
        if not new:
            messagebox.showwarning("هشدار", "رمز عبور جدید را وارد کنید.")
            return
        pass_btn.config(state="disabled")
        append_log("Changing admin password…")

        def work(emit):
            result = logic.change_admin_password(root_now, new, confirm)
            emit(result["message"])
            worker.jobs.put(("done", lambda: _after_pass(result)))

        def _after_pass(result):
            pass_btn.config(state="normal")
            pass1_var.set("")
            pass2_var.set("")
            if not result["ok"]:
                messagebox.showwarning("هشدار", result["message"])

        worker.run(work)

    pass_btn.config(command=on_change_password)

    # ---- setup / repair ----
    setup_frame = _card(grid, "نصب / تعمیر")
    setup_frame.grid(row=1, column=0, sticky="nsew", padx=(5, 0), pady=(0, 10))
    _hint(setup_frame._card_body,
          "پایتون را پیدا می‌کند، محیط مجازی را می‌سازد و وابستگی‌های سرور "
          "را نصب می‌کند. چند دقیقه طول می‌کشد.").pack(fill="x", padx=(0, 12), pady=(0, 6))
    setup_btn = ttk.Button(setup_frame._card_body, text="اجرای نصب / تعمیر",
                           style="Primary.TButton")
    setup_btn.pack(anchor="e")

    def on_setup():
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        setup_btn.config(state="disabled")
        append_log("Setup / repair started…")

        def work(emit):
            result = logic.run_setup(root_now, emit=emit)
            emit(result["message"])
            worker.jobs.put(("done", lambda: _after_setup(result)))

        def _after_setup(result):
            setup_btn.config(state="normal")
            refresh_status()

        worker.run(work)

    setup_btn.config(command=on_setup)

    # ---- updates ----
    upd_frame = _card(pad, "به‌روزرسانی")
    upd_frame.pack(fill="x", pady=(0, 10))
    upd_var = tk.StringVar(value="نسخهٔ نصب‌شده را با آخرین انتشار گیت‌هاب مقایسه می‌کند." + _RLM)
    upd_label = ttk.Label(upd_frame._card_body, textvariable=upd_var, wraplength=560,
                          justify="right", anchor="e",
                          style="Card.TLabel")
    upd_label.pack(fill="x", padx=(0, 12))
    wrapped.append((upd_label, "full"))
    upd_btn = ttk.Button(upd_frame._card_body, text="بررسی به‌روزرسانی",
                         style="Primary.TButton")
    upd_btn.pack(anchor="e", pady=(6, 0))
    _hint(upd_frame._card_body,
          "نصب نسخهٔ جدید در خود برنامه انجام می‌شود (ورود به‌عنوان ادمین "
          "لازم است). اگر وابستگی‌ها عوض شده باشند، آپدیت‌گیر شما را به "
          "نصب‌کنندهٔ کامل راهنمایی می‌کند.", kind="full").pack(fill="x", padx=(0, 12), pady=(6, 0))

    def on_check_update():
        root_now = ensure_root()
        if root_now is None:
            append_log(_NOT_FOUND_LOG)
            return
        upd_btn.config(state="disabled")
        upd_var.set("در حال بررسی به‌روزرسانی…" + _RLM)

        def work(emit):
            result = logic.check_for_updates(root_now)
            emit(result["message"])
            worker.jobs.put(("done", lambda: _after_upd(result)))

        def _after_upd(result):
            upd_var.set(result["message"] + _RLM)
            upd_btn.config(state="normal")

        worker.run(work)

    upd_btn.config(command=on_check_update)

    # Initial scrollregion (the inner <Configure> binding keeps it
    # updated afterwards): set it once here so the panel is
    # scrollable from the start even before the first layout pass.
    _update_scrollregion()

    if auto_refresh:
        refresh_status()

    return {
        "root": tk_root,
        "canvas": canvas,
        "scrollbar": scrollbar,
        "inner": inner,
        "version_label": version_label,
        "version_var": version_var,
        "status_label": status_label,
        "status_var": status_var,
        "start_btn": start_btn,
        "stop_btn": stop_btn,
        "setup_btn": setup_btn,
        "port_var": port_var,
        "port_entry": port_entry,
        "pass1_entry": pass1_entry,
        "pass2_entry": pass2_entry,
        "title_label": title_label,
        "header": header,
        # extras (handy for tests / debugging, not part of the contract)
        "refresh_btn": refresh_btn,
        "open_btn": open_btn,
        "change_port_btn": change_port_btn,
        "auto_port_btn": auto_port_btn,
        "install_auto_btn": install_auto_btn,
        "uninstall_auto_btn": uninstall_auto_btn,
        "pass_btn": pass_btn,
        "upd_btn": upd_btn,
        "upd_var": upd_var,
        "pass1_var": pass1_var,
        "pass2_var": pass2_var,
        "log_text": log_text,
        "log_history": log_history,
        "worker": worker,
        "refresh_status": refresh_status,
        "append_log": append_log,
        "wrapped_labels": wrapped,
    }


def _system_dpi():
    """System DPI (96 = 100%); 96 when unavailable."""
    if os.name != "nt":
        return 96
    try:
        dpi = int(ctypes.windll.user32.GetDpiForSystem())
        return dpi if dpi > 0 else 96
    except Exception:
        return 96


def _tk_scaling():
    """Tk scaling preserving the pre-DPI-awareness apparent font
    size: 1.25 (the old virtualized size) times the display scale,
    so a 150% screen gets 1.875 and text keeps its physical size
    (but renders crisp instead of as a scaled-up bitmap)."""
    return 1.25 * _system_dpi() / 96.0


def _fit_width(needed, wa_w, current_w):
    """Window width widened to `needed` when buttons would clip,
    capped to the work area minus a 16px margin."""
    return min(max(current_w, needed), max(wa_w - 16, 320))


def _needed_window_width(ui):
    """Width at which no button text clips: the content frame's own
    requested width (the grid has already resolved the two equal
    cards, the button rows and every padding) plus the scrollbar,
    both measured from the real requests at the current font/DPI
    scaling.

    NOTE: winfo_width() is 1 (not 0) while the window is still
    withdrawn, so `winfo_width() or 17` silently returned 1 and the
    window opened ~20 px too narrow -- the install-autostart button
    was clipped by 5 px. winfo_reqwidth() is correct both before and
    after the first layout pass."""
    sb = ui["scrollbar"].winfo_reqwidth() or 17
    return ui["inner"].winfo_reqwidth() + sb


def _set_dpi_aware():
    """Per-monitor DPI awareness (Windows), before any window exists.

    Without it Windows virtualizes this process at the display
    scaling (e.g. 150%): Tk coordinates are logical, the
    requested 880px height is clamped in virtual space, and the
    physical window still overflows the bottom of the screen --
    the panel opened low with its last cards off-screen.
    Best-effort: any failure keeps the previous behaviour.
    """
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(-4))
    except Exception:
        pass


def _work_area(root):
    """(x, y, w, h) of the usable screen area, in Tk coordinates."""
    try:
        from ctypes import wintypes as _wt
        rect = _wt.RECT()
        user32 = ctypes.windll.user32
        user32.SystemParametersInfoW.argtypes = [
            ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        user32.SystemParametersInfoW.restype = ctypes.c_int
        if user32.SystemParametersInfoW(0x002F, 0, ctypes.byref(rect), 0):
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w > 100 and h > 100:
                return rect.left, rect.top, w, h
    except Exception:
        pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def _initial_geometry(wa_x, wa_y, wa_w, wa_h):
    """Panel size/position fitted inside the work area: at most
    760x880, 16px margin, centred -- the window never starts
    taller than the user's screen."""
    w = min(760, max(wa_w - 16, 320))
    h = min(880, max(wa_h - 16, 320))
    x = wa_x + max(0, (wa_w - w) // 2)
    y = wa_y + max(0, (wa_h - h) // 2)
    return w, h, x, y


def main(argv=None):
    if tk is None:
        print("خطا: Tkinter در این پایتون در دسترس نیست.", file=sys.stderr)
        print("برای استفاده از پنل گرافیکی، پایتونی نصب کنید که Tkinter "
              "داشته باشد (نصب استاندارد python.org آن را دارد).",
              file=sys.stderr)
        return 2

    _set_dpi_aware()
    _set_win_app_id()
    root = tk.Tk()
    _apply_app_icon(root)
    # Build everything while withdrawn and map the window only
    # after the first layout pass (see below): mapping first let
    # Windows paint the still-empty canvas -- the blank-white
    # panel users saw on open, which only showed up once a
    # maximize forced a redraw with real geometry.
    root.withdraw()
    root.title("پنل کنترل سرور — Inventory")
    root.configure(bg=PANEL_PALETTE["bg"])
    wa_x, wa_y, wa_w, wa_h = 0, 0, 760, 880
    width, height, x, y = 760, 880, 0, 0
    try:
        wa_x, wa_y, wa_w, wa_h = _work_area(root)
        width, height, x, y = _initial_geometry(wa_x, wa_y, wa_w, wa_h)
        root.geometry("%dx%d+%d+%d" % (width, height, x, y))
        root.minsize(min(720, wa_w), min(560, wa_h))
    except Exception:
        root.geometry("760x880")
        root.minsize(720, 560)
    try:
        root.tk.call("tk", "scaling", _tk_scaling())
    except Exception:
        pass

    # No folder dialog at startup: a modal picker opened before the window is
    # drawn can end up BEHIND it, leaving the user with a blank white window.
    # The panel opens first; every action resolves (and asks for) the folder.
    try:
        ui = build_panel(root, ROOT)
    except Exception as exc:  # noqa: BLE001 - never leave a blank window
        _show_startup_error(root, exc)
        root.mainloop()
        return 1

    # Widen the window when the buttons need it (their text must
    # never clip at the startup size): measured from the real
    # requests at the current font/DPI scaling, capped to the
    # work area. Also raises the minimum width to the same fit.
    try:
        root.update_idletasks()
        needed_w = _needed_window_width(ui)
        new_w = _fit_width(needed_w, wa_w, root.winfo_width())
        if new_w > root.winfo_width():
            nx = wa_x + max(0, (wa_w - new_w) // 2)
            root.geometry("%dx%d+%d+%d" % (new_w, height, nx, y))
        root.minsize(min(max(720, needed_w), wa_w), min(560, wa_h))
    except Exception:
        pass

    # First paint only AFTER the panel has been laid out once, so
    # the canvas gets its real size (and the content window its
    # real width) before Windows draws the window.
    try:
        root.update_idletasks()
        root.deiconify()
        _apply_app_icon(root)
        root.lift()
        root.update_idletasks()
    except Exception:
        pass

    def _report_callback_exception(exc, value, tb):
        text = "".join(traceback.format_exception(exc, value, tb))
        _log_panel_error(text)
        try:
            ui["append_log"]("Internal panel error:")
            ui["append_log"](text)
        except Exception:
            pass

    root.report_callback_exception = _report_callback_exception
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
