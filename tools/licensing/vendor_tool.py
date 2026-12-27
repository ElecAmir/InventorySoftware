#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ابزار فروشنده — صدور کد فعال‌سازی از کد درخواست مشتری (نسخهٔ 82).

مشتری از صفحهٔ قفل برنامه فقط «یک» کد می‌فرستد (کد درخواست REQ1…) و
شما با همین ابزار کد فعال‌سازی (LIC1…) را می‌سازید و برایش می‌فرستید؛
دیگر نیازی به پاورشل و تایپ دستور نیست.

ابزار برای صدور، همان generate_license.py آزموده‌شده را با همین
اینترپریتر فراخوانی می‌کند؛ پس منطق صدور و امنیت لایسنس دقیقاً همان
چیزی است که در خط فرمان تست شده است.

استفاده:
    python tools/licensing/vendor_tool.py
    (یا روی tools/licensing/make_license.bat دوبار کلیک کنید)

سوابق صدور در دو جا ذخیره می‌شود:
- tools/licensing/issued_licenses.json (فهرست خلاصهٔ صدورها)؛
- برای هر لایسنس صادرشده یک فایل متنی جدا در پوشهٔ
  issued_licenses در کنار کلید خصوصی، با همهٔ مشخصات لایسنس
  (نام مشتری، شناسهٔ کوتاه دستگاه، نوع و مدت، تاریخ صدور و انقضا،
  شناسهٔ کلید، کد لایسنس و کد درخواست).
هر دو فایل روی کامپیوتر شما ساخته می‌شوند و هرگز در زیپ تحویلی نیستند.
اگر پوشهٔ کلید قابل نوشتن نباشد، لایسنس باز هم صادر و نمایش داده
می‌شود و فقط ذخیرهٔ فایل متنی با هشدار رد می‌شود.

چیدمان پنجره راست‌به‌چپ است (ورودی‌ها راست‌چین و گروه‌ها به راست
چسبیده‌اند). توجه: Tkinter مثل صفحهٔ وب چیدمان را آینه‌ای نمی‌کند؛
راست‌چینی و چسباندن به راست، نزدیک‌ترین تقریب ممکن است.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:  # pragma: no cover - tkinter is stdlib but optional
    tk = None
    filedialog = None
    messagebox = None
    ttk = None

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "..", "app"))

import licensing  # noqa: E402

GENERATOR = os.path.join(_HERE, "generate_license.py")
DEFAULT_KEY_PATH = r"C:\private\v75-vendor-private-key.pem"
# v3.5.3: the issuance log holds customer data. Keep it OUT of the working
# copy (it used to live in tools\licensing and could be committed/zipped)
# and in the vendor's per-user AppData instead.
VENDOR_DATA_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"),
    "InventoryProjectVendor")
ISSUED_LOG = os.path.join(VENDOR_DATA_DIR, "issued_licenses.json")


# ---------------------------------------------------------------------------
# Logic (no GUI) -- reused by the window and by the tests
# ---------------------------------------------------------------------------

def build_command(python_exe, key_path, request_code, name, days):
    """argv for generate_license.py; days=None means perpetual.

    v85 (5): --type is passed explicitly so a time-limited code is never
    mislabelled perpetual (the generator used to default --type to
    "perpetual" regardless of --days)."""
    cmd = [python_exe, GENERATOR, "--private-key", key_path,
           "--hwid", request_code, "--name", name or ""]
    if days is None:
        cmd += ["--perpetual", "--type", "perpetual"]
    else:
        cmd += ["--days", str(days), "--type", "time-limited"]
    return cmd


def run_generate(python_exe, key_path, request_code, name, days):
    """Run the generator; return (True, LIC1 code) or (False, error text)."""
    try:
        proc = subprocess.run(build_command(python_exe, key_path,
                                            request_code, name, days),
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=120)
    except Exception as exc:  # noqa: BLE001 - surface any launch failure
        return False, "اجرای ابزار صدور ممکن نشد: %s" % (exc,)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        return False, err or "ابزار صدور با خطا تمام شد."
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("LIC1"):
            return True, line
    return False, "ابزار صدور کدی چاپ نکرد: %s" % proc.stdout.strip()[:200]


def request_hwid_short(request_code):
    """Short HWID of a request code ('' when the code is invalid)."""
    try:
        return licensing.hwid_short(
            licensing.parse_request_code(request_code))
    except Exception:
        return ""


def append_record(log_path, name, hwid_short, code, log_file=None):
    """Append one issuance record (date, name, hwid_short, code).

    log_file, when given, is the path of the per-license .txt record
    saved next to the private key.

    v88 (D-minor-9): the old read-append-rewrite had no lock and no
    atomic write, so two concurrent instances could lose a record.
    The write is now temp-file + os.replace (atomic), under a
    best-effort lock file (<log>.lock, O_EXCL, short retries). This
    is a single-user tool, so if the lock cannot be taken the record
    is still written -- a lost update is worse than a lost lock -- and
    a stale lock never blocks issuance.
    """
    # v3.5.2: returns None on success, or a warning string when the
    # existing log was corrupt. The corrupt file is renamed to
    # <log>.corrupt-<stamp> (previous records preserved there), never
    # silently discarded -- the old code reset records=[] and rewrote,
    # losing every earlier issuance record without a word.
    warning = None
    try:
        os.makedirs(os.path.dirname(os.path.abspath(str(log_path))),
                    exist_ok=True)
    except OSError:
        pass
    lock_path = str(log_path) + ".lock"
    lock_fd = None
    for _attempt in range(50):
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            import time as _time
            _time.sleep(0.1)
        except OSError:
            break
    try:
        records = []
        if os.path.isfile(log_path):
            try:
                with open(log_path, "r", encoding="utf-8") as fh:
                    records = json.load(fh)
                if not isinstance(records, list):
                    raise ValueError("issued-licenses log is not a list")
            except Exception:
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                corrupt_path = "%s.corrupt-%s" % (log_path, stamp)
                try:
                    os.replace(log_path, corrupt_path)
                    warning = ("سوابق صدور قبلی خراب بود؛ فایل به %s "
                               "منتقل شد." % os.path.basename(corrupt_path))
                except OSError:
                    warning = "سوابق صدور قبلی خراب بود و قابل خواندن نیست."
                records = []
        record = {
            "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "name": name or "",
            "hwid_short": hwid_short or "",
            "code": code or "",
        }
        if log_file:
            record["log_file"] = log_file
        records.append(record)
        # Unique temp file (mkstemp): two threads in one process share
        # a PID, so a PID-only name could still collide.
        import tempfile
        _fd, tmp_path = tempfile.mkstemp(
            dir=os.path.dirname(os.path.abspath(str(log_path))) or ".",
            prefix=".issued-", suffix=".tmp")
        try:
            with os.fdopen(_fd, "w", encoding="utf-8") as fh:
                json.dump(records, fh, ensure_ascii=False, indent=2)
            os.replace(tmp_path, log_path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        return warning
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
                os.remove(lock_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Per-license text log next to the private key
# ---------------------------------------------------------------------------



def _fa_digits(value):
    """Identity since 3.6.0: licence text logs use Latin digits."""
    return str(value)


def _sanitize_filename_part(name):
    """Make a filename-safe customer-name fragment.

    Keeps letters and digits (Persian letters included), turns anything
    else into "_", collapses repeats, caps the length. Never empty.
    """
    part = re.sub(r"[^\w\-]+", "_", (name or "").strip(), flags=re.UNICODE)
    part = re.sub(r"_+", "_", part).strip("_-")[:40].strip("_-")
    return part or "customer"


def _decode_license_payload(code, request_code):
    """Payload of an issued LIC1 code, verified against the request.

    Returns the payload dict, or None when the code cannot be verified
    here (e.g. the vendor machine clock is off) -- callers fall back
    to the values they already know (name, days).
    """
    try:
        fp = licensing.parse_request_code(request_code)
        _ok, payload, _reason = licensing.verify_license(
            code, fp, datetime.now(timezone.utc).replace(tzinfo=None))
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass
    return None


def save_license_text_log(key_path, name, hwid_short, code, request_code,
                          days):
    """Save one .txt record for an issued license, next to the key.

    Folder: <key dir>/issued_licenses/ (created when missing).
    Filename: YYYYMMDD-HHMMSS_<sanitized name>_<hwid_short>.txt, with a
    -2 / -3 suffix when the name already exists, so a record is never
    overwritten. Content is UTF-8, Persian-first lines.

    Returns (path, None) on success or (None, error text) on failure.
    A failure here must NEVER block the issuance itself.
    """
    try:
        key_dir = os.path.dirname(os.path.abspath(key_path))
        log_dir = os.path.join(key_dir, "issued_licenses")
        os.makedirs(log_dir, exist_ok=True)

        payload = _decode_license_payload(code, request_code)
        kid = (payload or {}).get("kid") or "inv-2026-12-a"
        issued = (payload or {}).get("iat")
        expires = (payload or {}).get("exp")
        if not issued:
            issued = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if days is None:
            lic_type = "دائمی"
            duration = "بدون انقضا"
        else:
            lic_type = "مدت‌دار"
            duration = "%s روز" % _fa_digits(days)
        if not expires:
            if days is None:
                expires_text = "بدون انقضا"
            else:
                expires_text = (datetime.now(timezone.utc)
                                + timedelta(days=days)).strftime(
                                    "%Y-%m-%dT%H:%M:%SZ")
        else:
            expires_text = str(expires)

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = "%s_%s_%s" % (stamp, _sanitize_filename_part(name),
                             hwid_short or "unknown")
        filename = base + ".txt"
        path = os.path.join(log_dir, filename)
        suffix = 2
        while os.path.exists(path):
            filename = "%s-%d.txt" % (base, suffix)
            path = os.path.join(log_dir, filename)
            suffix += 1

        lines = [
            "نام مشتری: %s" % (name or "—"),
            "شناسهٔ کوتاه دستگاه: %s" % (hwid_short or "—"),
            "نوع لایسنس: %s" % lic_type,
            "مدت: %s" % duration,
            "تاریخ صدور (UTC): %s" % issued,
            "تاریخ انقضا (UTC): %s" % expires_text,
            "شناسهٔ کلید: %s" % kid,
            "کد درخواست:",
            (request_code or "—").strip(),
            "کد لایسنس:",
            (code or "—").strip(),
            "",
        ]
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return path, None
    except Exception as exc:  # noqa: BLE001 - log failure must not block issuance
        return None, str(exc)


def issue_license(python_exe, key_path, request_code, name, days,
                  json_log_path=ISSUED_LOG):
    """Issue one license end to end (used by the GUI and the tests).

    Runs the generator, saves the per-license .txt record next to the
    private key, and appends the JSON record. A log failure never blocks
    the issued code: it is reported in log_error / record_error instead.

    Returns a dict: ok, code (LIC1 code) or error (text), log_file,
    log_error, record_error.
    """
    ok, result = run_generate(python_exe, key_path, request_code, name,
                              days)
    if not ok:
        return {"ok": False, "error": result, "code": None,
                "log_file": None, "log_error": None, "record_error": None}
    hwid_short = request_hwid_short(request_code)
    # v3.5.2 (auditor B2): the code was just issued for this request, so
    # it MUST verify against the embedded public key. If it does not
    # (wrong vendor key file -- e.g. a regenerated key whose public key
    # was never shipped in the app -- or a vendor clock so far off the
    # code is already issued_in_future), the code would fail activation
    # on the customer machine. Never present it as success: the old
    # code fell back to a default kid / recomputed expiry and the UI
    # showed "کد فعال‌سازی ساخته شد" for a dead code.
    if hwid_short and _decode_license_payload(result, request_code) is None:
        return {"ok": False,
                "error": "کد صادرشده با کلید عمومی برنامه قابل تایید "
                         "نیست؛ فایل کلید خصوصی اشتباه است یا با نسخهٔ "
                         "برنامه هم‌خوانی ندارد (ساعت دستگاه را هم "
                         "بررسی کنید).",
                "code": None, "log_file": None, "log_error": None,
                "record_error": None}
    log_file, log_error = save_license_text_log(
        key_path, name, hwid_short, result, request_code, days)
    record_error = None
    try:
        record_error = append_record(json_log_path, name, hwid_short,
                                     result, log_file=log_file)
    except Exception as exc:  # noqa: BLE001 - log failure must not hide the code
        record_error = str(exc)
    return {"ok": True, "code": result, "error": None,
            "log_file": log_file, "log_error": log_error,
            "record_error": record_error}


# ---------------------------------------------------------------------------
# GUI (Tkinter, stdlib only)
# ---------------------------------------------------------------------------

def _group(parent, title):
    """A right-labelled group box (LabelFrame, label at top-right)."""
    frame = ttk.LabelFrame(parent, text=title, labelanchor="ne",
                           padding=(10, 8, 10, 10))
    frame.pack(fill="x", pady=(10, 0))
    return frame


def main(argv=None):
    if tk is None:
        print("خطا: Tkinter در این پایتون در دسترس نیست.", file=sys.stderr)
        print("برای استفاده از ابزار گرافیکی، پایتونی نصب کنید که Tkinter "
              "داشته باشد (نصب استاندارد python.org آن را دارد)، یا از خط "
              "فرمان استفاده کنید:", file=sys.stderr)
        print("  python tools/licensing/generate_license.py --help",
              file=sys.stderr)
        return 2

    root = tk.Tk()
    root.title("ابزار صدور لایسنس — Inventory")
    root.geometry("700x720")
    # v3.5.2: the fixed 700x720 geometry clipped on small / high-scaling
    # displays (no min-size, no scrolling). Same scrollable-content
    # pattern as the 3.4.4 control panel: scrollbar on the left, canvas
    # on the right (RTL: content right-aligned, window anchored "ne").
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass

    _build_ui(root)
    root.mainloop()
    return 0


def _build_ui(root):
    """Build the vendor-tool window on an existing Tk root.

    Extracted from main() (v3.5.2) so the window is unit-testable
    without a mainloop thread, like the 3.4.4 control panel's
    build_panel. Returns the widgets the tests drive.
    """
    # Modest ttk polish: clam theme when available, Tahoma throughout,
    # consistent padding. Falls back to the default theme silently.
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure("TLabel", font=("Tahoma", 11))
    style.configure("TButton", font=("Tahoma", 11), padding=(10, 4))
    style.configure("TEntry", font=("Tahoma", 11))
    style.configure("TRadiobutton", font=("Tahoma", 11))
    style.configure("TLabelframe", padding=6)
    style.configure("TLabelframe.Label", font=("Tahoma", 11, "bold"))
    try:
        style.configure("Issue.TButton", font=("Tahoma", 12, "bold"),
                        background="#2e7d32", foreground="white",
                        padding=(16, 8))
        style.map("Issue.TButton",
                  background=[("active", "#388e3c"), ("disabled", "#9e9e9e")])
    except Exception:
        pass

    # v3.5.2: minimum size (with the scrollable content below) so the
    # window does not clip on small / high-scaling displays.
    root.minsize(560, 420)
    scrollbar = ttk.Scrollbar(root, orient="vertical")
    scrollbar.pack(side="left", fill="y")
    canvas = tk.Canvas(root, highlightthickness=0,
                       yscrollcommand=scrollbar.set)
    scrollbar.config(command=canvas.yview)
    canvas.pack(side="right", fill="both", expand=True)

    inner = ttk.Frame(canvas, padding=16)
    _window = canvas.create_window(0, 0, window=inner, anchor="ne")

    def _on_canvas_configure(event):
        canvas.itemconfigure(_window, width=event.width)
        canvas.coords(_window, event.width, 0)

    canvas.bind("<Configure>", _on_canvas_configure)
    inner.bind("<Configure>",
               lambda event: canvas.configure(
                   scrollregion=canvas.bbox("all")))

    def _on_mousewheel(event):
        canvas.yview_scroll(-(event.delta // 120), "units")

    def _on_button4(event):
        canvas.yview_scroll(-1, "units")

    def _on_button5(event):
        canvas.yview_scroll(1, "units")

    root.bind_all("<MouseWheel>", _on_mousewheel)
    root.bind_all("<Button-4>", _on_button4)
    root.bind_all("<Button-5>", _on_button5)

    pad = inner

    title = ttk.Label(pad, text="صدور کد فعال‌سازی برای مشتری",
                      font=("Tahoma", 14, "bold"), anchor="e")
    title.pack(fill="x")

    # 1. Request code
    row1 = _group(pad, "1. کد درخواست مشتری (REQ1…)")
    req_text = tk.Text(row1, height=5, font=("Consolas", 10), wrap="word")
    req_text.pack(fill="x")
    paste_btn = ttk.Button(row1, text="چسباندن از حافظه",
                           command=lambda: _paste_from_clipboard(root, req_text))
    paste_btn.pack(anchor="e", pady=(6, 0))

    # 2. Customer name
    row2 = _group(pad, "2. نام مشتری / شرکت")
    name_entry = ttk.Entry(row2, font=("Tahoma", 11), justify="right")
    name_entry.pack(fill="x")

    # 3. Duration
    row3 = _group(pad, "3. مدت لایسنس")
    dur_var = tk.StringVar(value="perpetual")
    dur_frame = ttk.Frame(row3)
    dur_frame.pack(fill="x")
    ttk.Radiobutton(dur_frame, text="دائمی", variable=dur_var,
                    value="perpetual").pack(side="right")
    ttk.Radiobutton(dur_frame, text="مدت‌دار:", variable=dur_var,
                    value="days").pack(side="right")
    days_entry = ttk.Entry(dur_frame, width=8, font=("Tahoma", 11),
                           justify="right")
    days_entry.insert(0, "365")
    days_entry.pack(side="right", padx=(4, 0))
    ttk.Label(dur_frame, text="روز").pack(side="right")

    # 4. Private key
    row4 = _group(pad, "4. مسیر کلید خصوصی فروشنده")
    key_frame = ttk.Frame(row4)
    key_frame.pack(fill="x")
    key_entry = ttk.Entry(key_frame, font=("Tahoma", 10), justify="right")
    key_entry.insert(0, DEFAULT_KEY_PATH)
    key_entry.pack(side="right", fill="x", expand=True)
    browse_btn = ttk.Button(
        key_frame, text="مرور…",
        command=lambda: _browse_key(root, key_entry))
    browse_btn.pack(side="right", padx=(6, 0))

    # Issue button + status
    issue_btn = ttk.Button(pad, text="ساختن کد فعال‌سازی",
                           style="Issue.TButton")
    issue_btn.pack(pady=(16, 4))
    status = tk.Label(pad, text="", font=("Tahoma", 11), fg="#b00020",
                      wraplength=640, justify="right", anchor="e")
    status.pack(fill="x")

    # 5. Issued code
    row5 = _group(pad, "5. کد فعال‌سازی صادرشده")
    code_text = tk.Text(row5, height=4, font=("Consolas", 10), wrap="word")
    code_text.pack(fill="x")
    # v3.5.2: read-only, not disabled -- a disabled Text widget does not
    # allow mouse selection, so with the Copy button dead (see below)
    # there was NO GUI way to get the code out. Block typing, allow
    # selection + Ctrl+C; programmatic insert/delete still work.
    code_text.bind("<Key>", lambda _e: "break")
    copy_btn = ttk.Button(row5, text="کپی کد فعال‌سازی", state="disabled",
                          command=lambda: _copy_code(root, code_text, status))
    copy_btn.pack(anchor="e", pady=(6, 0))

    def on_issue():
        request_code = req_text.get("1.0", "end").strip()
        name = name_entry.get().strip()
        key_path = key_entry.get().strip()
        status.config(text="")
        if not request_code:
            status.config(text="کد درخواست مشتری را وارد کنید.")
            return
        if request_hwid_short(request_code) == "":
            status.config(text="کد درخواست معتبر نیست؛ مطمئن شوید کل کد "
                               "REQ1… را کامل کپی کرده‌اید.")
            return
        days = None
        if dur_var.get() == "days":
            try:
                days = int(days_entry.get().strip())
                if days <= 0:
                    raise ValueError
            except ValueError:
                status.config(text="تعداد روز باید یک عدد مثبت باشد.")
                return
        if not key_path or not os.path.isfile(key_path):
            status.config(text="فایل کلید خصوصی پیدا نشد؛ مسیر را بررسی کنید.")
            return
        issue_btn.config(state="disabled")
        status.config(fg="#555555", text="در حال صدور…")
        root.update()
        try:
            result = issue_license(sys.executable, key_path,
                                   request_code, name, days)
        finally:
            issue_btn.config(state="normal")
        if not result["ok"]:
            status.config(fg="#b00020", text=result["error"])
            return
        code_text.delete("1.0", "end")
        code_text.insert("1.0", result["code"])
        copy_btn.config(state="normal")
        notes = []
        if result["log_file"]:
            notes.append("فایل مشخصات لایسنس کنار کلید خصوصی ذخیره شد.")
        elif result["log_error"]:
            notes.append("هشدار: ذخیرهٔ فایل مشخصات ممکن نشد (%s) — "
                         "کد بالا معتبر است." % result["log_error"])
        if result["record_error"]:
            notes.append("هشدار: ذخیرهٔ سوابق ممکن نشد (%s) — کد بالا "
                         "معتبر است." % result["record_error"])
        if not notes:
            notes.append("سوابق صدور ذخیره شد.")
        status.config(fg="#2e7d32",
                      text="کد فعال‌سازی ساخته شد. آن را برای مشتری "
                           "بفرستید. " + " ".join(notes))

    issue_btn.config(command=on_issue)
    canvas.configure(scrollregion=canvas.bbox("all"))
    return {"root": root, "req_text": req_text,
            "name_entry": name_entry, "dur_var": dur_var,
            "days_entry": days_entry, "key_entry": key_entry,
            "issue_btn": issue_btn, "status": status,
            "code_text": code_text, "copy_btn": copy_btn,
            "paste_btn": paste_btn, "browse_btn": browse_btn,
            "canvas": canvas, "scrollbar": scrollbar,
            "inner": inner}


def _paste_from_clipboard(root, widget):
    try:
        widget.delete("1.0", "end")
        widget.insert("1.0", root.clipboard_get())
    except Exception:
        messagebox.showwarning("هشدار", "حافظه خالی است یا قابل خواندن نیست.")


def _copy_code(root, widget, status=None):
    """Copy the issued LIC1 code to the clipboard (v3.5.2).

    The Copy button used to call this name, which did not exist --
    NameError in the Tk callback, nothing copied, and the code display
    was a disabled Text widget (not mouse-selectable), so there was NO
    GUI way to get the code out. status, when given, is the status
    label: it confirms the copy.
    """
    try:
        code = widget.get("1.0", "end").strip()
    except Exception:
        return
    if not code:
        return
    try:
        root.clipboard_clear()
        root.clipboard_append(code)
        root.update()
    except Exception:
        messagebox.showwarning("هشدار", "کپی در حافظه ممکن نشد.")
        return
    if status is not None:
        try:
            status.config(fg="#2e7d32", text="کد فعال‌سازی در حافظه کپی شد.")
        except Exception:
            pass


def _browse_key(root, entry):
    """Pick the vendor private key file and put its path in the entry.

    Does nothing when the user cancels the dialog (or when no file
    dialog is available — the no-tkinter case never reaches the GUI).
    """
    if filedialog is None:
        return
    path = filedialog.askopenfilename(
        parent=root,
        title="انتخاب فایل کلید خصوصی فروشنده",
        filetypes=[("فایل کلید خصوصی", "*.pem"), ("همهٔ فایل‌ها", "*.*")])
    if not path:
        return
    entry.delete(0, "end")
    entry.insert(0, path)


if __name__ == "__main__":
    raise SystemExit(main())
