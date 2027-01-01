import os
import sys

# 3.5.3: a print() must never kill a thread on a non-UTF-8 Windows console.
# cp1252 + Persian text raised UnicodeEncodeError inside the clock-sync
# thread (and left the write gate closed). Replace undecodable characters.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except Exception:
        pass
import socket
import threading
import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends, status, Header, Response, Request, UploadFile, File
from fastapi.security import HTTPBasicCredentials
from base64 import b64decode
import binascii
import ipaddress
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, Column, Integer, String, Boolean, DateTime, Text, Float, LargeBinary, Index, case, text, event, or_, and_, not_, func, literal_column
from sqlalchemy.exc import DBAPIError  # A33: DB failures are 500s, not 402s
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import sessionmaker, Session
from passlib.context import CryptContext
from datetime import datetime
# zeroconf is imported lazily inside _run_zeroconf() (3.5.3): mDNS is
# optional and its import is part of the measured startup cost.
import json
import math
import re
import struct
import hashlib
import hmac
import time
import urllib.request
import urllib.error
import urllib.parse
import base64
import io
import zipfile

# ==== Offline licensing (v75; v76 ships it as source) — fail closed ====
# The license module (app/licensing.py, stdlib-only, Python >= 3.10) is
# the only thing standing between the app and unlicensed use. If it
# cannot be imported — missing file, or an incompatible Python — the
# server must refuse to start, with a clear Persian message, instead of
# ever running unlicensed.
try:
    import licensing
except Exception as _licensing_import_error:  # noqa: F841 (kept for the log line below)
    print("خطا: ماژول مجوز (licensing) یافت نشد یا با این نسخهٔ پایتون سازگار نیست.")
    print("سرور بدون ماژول مجوز اجرا نمی‌شود. لطفاً نسخهٔ درست برنامه را نصب کنید")
    print("(این نسخه به Python 3.10 یا جدیدتر نیاز دارد) و دوباره تلاش کنید.")
    sys.exit(1)
_LICENSE_REQUIRED_ATTRS = (
    "VENDOR_PUBLIC_KEYS", "verify_license", "get_trial_state", "effective_now",
    "collect_fingerprint", "read_trial_markers", "write_trial_marker",
    "update_last_seen",
)
for _license_attr in _LICENSE_REQUIRED_ATTRS:
    if not hasattr(licensing, _license_attr):
        print("خطا: ماژول مجوز (licensing) ناقص است؛ سرور بدون مجوز کامل اجرا نمی‌شود.")
        sys.exit(1)
del _license_attr

# ==== Part images (v71): Pillow is optional ====
# Pillow is NOT declared in requirements.txt (it happens to be installed in
# the test venv, but the production venv may not have it). Import it lazily
# v87: Pillow IS now declared in requirements.txt — the Excel export embeds
# images with it. The lazy import stays, so an install without it still
# runs and only image embedding is refused (with a setup-[6] message).
# and degrade gracefully: without Pillow the full image is still stored and
# served, only thumbnails are skipped (hasThumb False). Nothing in this
# feature may crash the server when Pillow is missing.
try:
    from PIL import Image as _PILImage, ImageOps as _PILImageOps
except Exception:  # Pillow not installed — thumbnails are skipped, not fatal
    _PILImage = None
    _PILImageOps = None

# ==== Excel export of parts lists (v87): openpyxl is REQUIRED for the ====
# export, Pillow only when images are embedded ====
# SheetJS (vendored in the frontend) cannot embed images in .xlsx, so the
# export is built server-side with openpyxl. Both are declared in
# app/requirements.txt and installed by server.bat setup [6]; the import
# stays lazy so a missing install fails one endpoint with a clear Persian
# message (telling the user to run setup [6] once) instead of crashing
# the whole server. openpyxl's image support itself needs Pillow, so the
# drawing-image import is guarded separately: without Pillow the export
# still works, only image embedding is refused.
try:
    import openpyxl as _openpyxl
    from openpyxl.styles import Font as _XLFont
    from openpyxl.utils import get_column_letter as _xl_col_letter
except Exception:  # openpyxl not installed — /api/parts/export answers 503
    _openpyxl = None
    _XLFont = None
    _xl_col_letter = None
try:
    from openpyxl.drawing.image import Image as _XLImage
except Exception:  # Pillow missing — image embedding refused, export works
    _XLImage = None

PART_IMAGE_MAX_BYTES = 5 * 1024 * 1024  # 5 MB cap for upload and fetch
PART_IMAGE_FETCH_TIMEOUT = 10  # seconds; a slow site must not hang the server
PART_IMAGE_THUMB_MAX = 200  # thumbnail long side, px
PART_IMAGE_THUMB_JPEG_QUALITY = 82
PART_IMAGE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
# Hosts that cannot be fetched server-side, with the reason the user gets:
# Mouser needs an API key, DigiKey puts a human-verification challenge in
# front of its pages. The fetch is rejected with that explanation instead of
# failing silently; the user can download the image by hand and upload it.
PART_IMAGE_BLOCKED_HOSTS = {
    "mouser.com": "دریافت تصویر از Mouser ممکن نیست؛ این سایت برای دسترسی به تصویر به کلید API نیاز دارد. لطفاً تصویر را دستی دانلود و از طریق بارگذاری فایل اضافه کنید.",
    "digikey.com": "دریافت تصویر از DigiKey ممکن نیست؛ این سایت پیش از نمایش تصویر، بررسی انسانی می‌خواهد. لطفاً تصویر را دستی دانلود و از طریق بارگذاری فایل اضافه کنید.",
}
# URL fragments that mark a non-product picture (logo, icon, ...).
_PART_IMAGE_LOGO_PATTERNS = ("logo", "icon", "sprite", "banner", "avatar", "qr",
                             "payment", "social", "favicon", "placeholder",
                             "spinner", "loading")
_PART_IMAGE_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif)(?:[?#]|$)", re.IGNORECASE)

# ==== Config ====
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "inventory.db")
# v3.7.0 long-term storage: full part images live as hashed files under
# app/media/parts (only the small thumbnail stays in SQLite), and yearly
# log archives are written under app/archives. Both folders are user data:
# the installer/updater must preserve them like inventory.db. The env
# overrides exist for tests and for moving media to a bigger disk.
MEDIA_DIR = os.environ.get("INVENTORY_MEDIA_DIR") or os.path.join(os.path.dirname(APP_DIR), "media", "parts")
ARCHIVE_DIR = os.environ.get("INVENTORY_ARCHIVE_DIR") or os.path.join(os.path.dirname(APP_DIR), "archives")
DATABASE_URL = "sqlite:///" + DB_PATH.replace("\\", "/")
# v3.8.15: point tempfile beside the database. A full-backup upload
# spools through tempfile before the handler streams it to disk; the
# OS temp folder can be a small tmpfs or a nearly-full system drive,
# which would break restoring a many-year backup. The database
# folder is writable by design and sized for the data.
try:
    _APP_TMP_DIR = os.path.join(APP_DIR, ".tmp")
    os.makedirs(_APP_TMP_DIR, exist_ok=True)
except OSError:
    _APP_TMP_DIR = None
SERVICE_TYPE = "_inventory._tcp.local."
SERVICE_NAME = "inventory._inventory._tcp.local."
# Port: single source of truth is app/port.txt (written by server.bat option 9
# or auto-picked from 8000-8009 when the default is busy). Missing/invalid -> 8000.
PORT_FILE = os.path.join(os.path.dirname(__file__), "port.txt")
PORT_DEFAULT = 8000

def _get_configured_port(path=None):
    try:
        with open(path or PORT_FILE, encoding="utf-8") as f:
            raw = f.read().strip()
    except OSError:
        return PORT_DEFAULT
    try:
        n = int(raw)
    except ValueError:
        return PORT_DEFAULT
    if 1 <= n <= 65535:
        return n
    return PORT_DEFAULT

PORT = _get_configured_port()

# v3.8.11: explicit pool sizing. The SQLAlchemy default (5 + 10 overflow
# = 15) deadlocked under image bursts: sync handlers held connections
# while their responses waited on the event loop, and the licence
# middleware awaited a free connection on that same loop — everything
# stalled for the 30s pool timeout at ~16 concurrent requests.
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 10},
                       pool_size=25, max_overflow=25, pool_timeout=10)

# SQLite tuning: WAL lets readers keep working while a write is in progress, and
# the longer busy timeout absorbs the short write bursts of the client poll
# instead of failing a request with "database is locked".
@event.listens_for(engine, "connect")
def _apply_sqlite_pragmas(dbapi_connection, _connection_record):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=10000")
    finally:
        cursor.close()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()
async def basic_credentials(request: Request) -> HTTPBasicCredentials:
    """HTTP Basic with UTF-8 decoding (RFC 7617).

    Starlette's HTTPBasic decodes the base64 payload as ASCII and rejects
    any non-ASCII byte, so a Persian username or password could never
    authenticate. Decode UTF-8 instead; ASCII credentials are unchanged.
    """
    authorization = request.headers.get("Authorization")
    scheme, _, param = (authorization or "").partition(" ")
    if scheme.lower() != "basic" or not param:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Not authenticated",
                            headers={"WWW-Authenticate": "Basic"})
    try:
        data = b64decode(param).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Not authenticated",
                            headers={"WWW-Authenticate": "Basic"})
    username, separator, password = data.partition(":")
    if not separator:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Not authenticated",
                            headers={"WWW-Authenticate": "Basic"})
    return HTTPBasicCredentials(username=username, password=password)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Lock tuning: a lock lives LOCK_TTL seconds; the client renews it every
# LOCK_HEARTBEAT seconds. If no renewal arrives before expiry, a background
# reaper frees the lock automatically (so a crashed client can't hold it forever).
LOCK_TTL = 90            # seconds a lock is valid after acquire/renew
LOCK_HEARTBEAT = 30      # client renews every 30s (must be < LOCK_TTL)

# ==== mDNS advertisement (background thread) ====
_zc = None
_zc_thread = None

def _get_lan_ips():
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ip = info[4][0]
            if ":" not in ip and ip != "127.0.0.1":
                ips.append(ip)
    except Exception:
        pass
    # fallback: ask the default route
    if not ips:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
        except Exception:
            pass
        finally:
            s.close()
    return list(dict.fromkeys(ips)) or ["127.0.0.1"]

def _run_zeroconf():
    global _zc
    # Imported here, not at module top: mDNS is optional and its import was
    # part of the measured startup cost. A missing/broken package must not
    # stop the server.
    try:
        from zeroconf import Zeroconf, ServiceInfo
    except Exception as exc:  # noqa: BLE001
        print(f"[mdns] zeroconf is not available "
              f"(technical detail, server log only): {exc!r}")
        return
    _zc = Zeroconf()
    ips = _get_lan_ips()
    info = ServiceInfo(
        SERVICE_TYPE,
        SERVICE_NAME,
        addresses=[socket.inet_aton(ip) for ip in ips],
        port=PORT,
        properties={"path": "/"},
        server="inventory.local.",
    )
    try:
        # allow_name_change: on a LAN with another Inventory instance (or a
        # stale advertisement) the fixed name is taken and zeroconf raised
        # NonUniqueNameException, which killed this thread silently and made
        # the server undiscoverable. Let zeroconf pick a suffix instead.
        _zc.register_service(info, allow_name_change=True)
    except Exception as exc:  # noqa: BLE001 - discovery must never kill startup
        print(f"[mdns] could not advertise {SERVICE_NAME} "
              f"(technical detail, server log only): {exc!r}")
        return
    # keep the thread alive
    import time
    while True:
        time.sleep(60)

def start_mdns():
    global _zc_thread
    _zc_thread = threading.Thread(target=_run_zeroconf, daemon=True)
    _zc_thread.start()

def stop_mdns():
    global _zc
    if _zc:
        _zc.unregister_all_services()
        _zc.close()
        _zc = None

def _startup_time_sync_thread():
    """Finish the internet clock sync without holding application startup.

    The write gate is already closed by lifespan(); this thread only reports
    the result and lets sync_time_from_internet() reopen the gate on success.
    """
    try:
        with SessionLocal() as db:
            prefer = _get_saved_provider(db)
            _load_time_offset(db)
            print(f"[time] syncing server clock from the internet (via {prefer})...")
            ok, msg = sync_time_from_internet(db, prefer=prefer, mark_unconfirmed=True)
            print(f"[time] {msg}")
            if not ok:
                print("=" * 64)
                print("[time] ⚠ هشدار: ساعت و تاریخ درست دریافت نشد!")
                print("[time] ⚠ ادمین باید در تب «تنظیمات» یک ساعت و تقویم شمسی درست ثبت کند.")
                print("[time] ⚠ تا آن زمان هیچ تغییری در دیتابیس ذخیره نمی‌شود.")
                print("=" * 64)
    except Exception as exc:
        print(f"[time] background clock sync failed (technical detail, server log only): {exc!r}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Persisted clock offset first: migrate_database() deletes
    # yesterday's Mouser cache by Tehran date, which must be computed
    # with the corrected clock, not the raw (possibly broken-RTC) one.
    try:
        with SessionLocal() as db:
            _load_time_offset(db)
    except Exception:
        pass  # fresh DB: server_time table does not exist yet
    migrate_database()
    with SessionLocal() as db:
        seed_data(db)
        # v75 licensing: adopt a license stored in the DB or in the
        # license files (a DB restore must not un-license a paying
        # customer), then start the 24-hour trial on first run.
        _license_readopt(db)
        _license_start_trial(db)
    # Clock: close the write gate immediately, then finish the internet sync
    # on a daemon thread. A slow/unreachable time server must not hold
    # "Waiting for application startup"; admin is warned through /api/time
    # until the sync succeeds or the clock is set manually.
    # NOTE (A22): INVENTORY_NO_TIMESYNC=1 is a DELIBERATE test seam, not
    # an accident: the pytest suite sets it (see tests/conftest.py) so no
    # test ever hits the real internet clock. It also opens the clock
    # gate (clock_ok=True) unconditionally — including in production if
    # anyone sets it there. That behaviour is intentional and kept (the
    # test suite depends on it); it is documented here so the seam stays
    # visible instead of looking like an overlooked backdoor.
    if os.environ.get("INVENTORY_NO_TIMESYNC") == "1":
        print("[time] auto-sync disabled (INVENTORY_NO_TIMESYNC=1)")
        with SessionLocal() as db:
            row = db.query(ServerTime).filter_by(id=1).first()
            if row is None:
                row = ServerTime(id=1)
                db.add(row)
            row.clock_ok = True
            db.commit()
            _load_time_offset(db)
    else:
        # Close the write gate first, then finish the sync on a daemon thread.
        # A slow/unreachable time server must never keep uvicorn in
        # "Waiting for application startup" for its network timeout.
        with SessionLocal() as db:
            row = _load_time_offset(db)
            if row is None:
                row = ServerTime(id=1, clock_ok=False)
                db.add(row)
            else:
                row.clock_ok = False
            db.commit()
        threading.Thread(target=_startup_time_sync_thread, daemon=True).start()
    # start mDNS advertisement
    start_mdns()
    # start the expired-lock reaper thread
    _reaper_stop.clear()
    _reaper_thread = threading.Thread(target=_reaper_loop, daemon=True)
    _reaper_thread.start()
    # start the automatic-backup scheduler thread (same pattern as the reaper)
    _backup_stop.clear()
    _backup_thread = threading.Thread(target=_backup_loop, daemon=True)
    _backup_thread.start()
    # start the periodic internet re-sync thread (every AUTO_SYNC_INTERVAL)
    _AUTO_SYNC_STOP.clear()
    _auto_sync_thread = threading.Thread(target=_auto_sync_loop, daemon=True)
    _auto_sync_thread.start()
    _UPDATE_STOP.clear()
    _update_thread = threading.Thread(target=_update_loop, daemon=True)
    _update_thread.start()
    # One row per boot in the user-activity trail, whatever launched uvicorn
    # (server.bat, the auto-start task, or a manual command). Skipped under
    # pytest so a test never invents a boot that did not happen.
    if "pytest" not in sys.modules:
        try:
            with SessionLocal() as db:
                db.add(Log(user=SERVER_ACTOR, action_type="server_start",
                           details=f"سرور روشن شد — پورت {_fa(_runtime_port())}"))
                db.commit()
                prune_history(db)
        except Exception:
            pass
    yield
    stop_mdns()
    _reaper_stop.set()
    _backup_stop.set()
    _AUTO_SYNC_STOP.set()
    _UPDATE_STOP.set()
    # A graceful stop (Ctrl+C, Stop-ScheduledTask) is a real shutdown; a forced
    # kill can write nothing, and server.bat records that one itself. Skipped
    # under pytest and while --reload restarts the app on every edit.
    if "pytest" not in sys.modules and "--reload" not in sys.argv:
        try:
            with SessionLocal() as db:
                db.add(Log(user=SERVER_ACTOR, action_type="server_stop",
                           details="سرور خاموش شد (توقف عادی)"))
                db.commit()
                prune_history(db)
        except Exception:
            pass

# ==== Server clock (internet sync + manual override) ====
# History rows are stamped with server_now(): system clock plus a persisted
# offset. At startup the offset syncs from the internet (timeapi.io, Tehran
# zone); the admin can re-sync or set the clock manually from the settings
# tab. When the machine is offline the last known offset (or the plain
# system clock) stays in effect and the failure is reported through
# /api/time instead of blocking startup.
# NOTE (A22): INVENTORY_NO_TIMESYNC=1 disables the auto-sync and opens
# the clock gate unconditionally (see the lifespan gate below). It is a
# DELIBERATE test seam — the pytest suite sets it so tests never touch
# the real internet clock — and the behaviour is kept on purpose; anyone
# setting it in production gets an un-gated clock, by design, not by
# oversight.
TEHRAN_OFFSET = timedelta(hours=3, minutes=30)  # Iran abolished DST in 2022
# Primary clock: Iran's official NTP server (ntp.time.ir, advertised on
# time.ir itself). Plain HTTP time APIs stay as automatic fallback for
# networks that block UDP port 123.
NTP_HOSTS = ["ntp.time.ir"]
NTP_FETCH_TIMEOUT = 4  # seconds; NTP normally answers in well under a second
TIME_HTTP_SOURCES = [
    "https://timeapi.io/api/time/current/zone?timeZone=Asia/Tehran",
    "https://timeapi.io/api/Time/current/coordinate?latitude=35.6892&longitude=51.3890",
]
TIME_FETCH_TIMEOUT = 5  # seconds per HTTP source
# Providers the user can choose from in the settings tab. The first entry is
# the default; sync always tries the chosen one first, then the other.
TIME_PROVIDERS = ("ntp.time.ir", "timeapi.io")
TIME_PROVIDER_DEFAULT = "ntp.time.ir"
_TIME_OFFSET = {"seconds": 0.0}
# Auto re-sync: every AUTO_SYNC_INTERVAL seconds, refresh the offset from
# the internet so a long-running server never drifts with the motherboard
# clock. Failures just keep the old offset (the gate state is untouched).
AUTO_SYNC_INTERVAL = 3 * 3600  # 3 hours
_AUTO_SYNC_STOP = threading.Event()
AUTO_SYNC_SOURCE_OFF = "off"  # clock_source == this => no internet sync at all
# A20: sanity bound for a clock sync. The only bound used to be 366 days;
# an unauthenticated NTP/HTTP reply must never move the clock by months.
# 30 days is generous — the broken RTC this app is built for is hours
# off, never months — and any accepted offset over 1 day is logged as a
# warning so a suspicious source is visible in the server log.
CLOCK_SYNC_MAX_OFFSET_SECONDS = 30 * 86400
CLOCK_SYNC_WARN_OFFSET_SECONDS = 86400

def server_now() -> datetime:
    """Current server time with the configured offset applied (naive UTC)."""
    return datetime.utcnow() + timedelta(seconds=_TIME_OFFSET["seconds"])

def _parse_history_ts(value) -> datetime:
    """Parse a backup history timestamp back to naive UTC (raises ValueError)."""
    if not value:
        return server_now()
    s = str(value).strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    moment = datetime.fromisoformat(s)
    if moment.tzinfo is not None:
        moment = (moment - moment.utcoffset()).replace(tzinfo=None)
    return moment

# ==== Models ====
class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    is_admin = Column(Boolean, default=False)
    can_edit = Column(Boolean, default=False)  # regular users may enter edit mode only if True
    perm_stock_io = Column(Boolean, nullable=False, default=False, server_default="0")
    perm_warehouse_full = Column(Boolean, nullable=False, default=False, server_default="0")
    perm_project_orders = Column(Boolean, nullable=False, default=False, server_default="0")
    perm_projects_full = Column(Boolean, nullable=False, default=False, server_default="0")
    approver = Column(String, nullable=True, default=None)
    created_at = Column(DateTime, default=server_now)

class AppState(Base):
    __tablename__ = "app_state"
    id = Column(Integer, primary_key=True, index=True, default=1)
    data = Column(Text, nullable=False)  # JSON string
    version = Column(Integer, nullable=False, default=0, server_default="0")
    updated_at = Column(DateTime, default=server_now, onupdate=server_now)

class BackupState(Base):
    """Newest backup *download* — one row (id=1) shared by every client.

    Deliberately its own table instead of a key inside app_state: stamping
    a backup must not bump the state version, take the edit lock, or make
    every other open tab re-render.
    """
    __tablename__ = "backup_state"
    id = Column(Integer, primary_key=True, default=1)
    last_at = Column(DateTime, nullable=True)  # server_now(): naive UTC
    last_by = Column(String, nullable=False, default="")


class MouserConfig(Base):
    """Mouser Search API key (one row, id=1).

    The key lives server-side only: the admin UI sees a masked form,
    and part lookups run from the server so the key never reaches a
    browser. Rates are Toman per 1 USD / 1 EUR, set by the admin.
    """
    __tablename__ = "mouser_config"
    id = Column(Integer, primary_key=True, default=1)
    api_key = Column(String, nullable=False, default="")
    usd_rate = Column(Float, nullable=False, default=0)
    eur_rate = Column(Float, nullable=False, default=0)
    currency_seen = Column(String, nullable=False, default="")
    last_test_ok = Column(Boolean, nullable=False, default=False)
    last_test_at = Column(DateTime, nullable=True)
    last_test_error = Column(String, nullable=False, default="")
    updated_at = Column(DateTime, nullable=True)


class MouserDailyCache(Base):
    """Shared Mouser price/stock/specs cache for ONE Tehran day (v3.8.35).

    Whoever fetches first (admin or preview user) stores the confirmed
    exact-match result here; every other user that day reads it instead
    of spending another API call. Rows from previous Tehran days are
    deleted on startup and lazily on the first Mouser request of a new
    day, so the table never grows beyond one day of viewed parts.
    """
    __tablename__ = "mouser_daily_cache"
    cache_key = Column(String, primary_key=True)
    tehran_date = Column(String, nullable=False, index=True)
    payload_json = Column(String, nullable=False, default="{}")
    fetched_at = Column(String, nullable=False, default="")
    fetched_by = Column(String, nullable=False, default="")


class BackupConfig(Base):
    """Automatic backup settings — one row (id=1), admin-only writes.

    Deliberately its own table instead of a key inside app_state: the
    scheduler reads it every minute without parsing the whole warehouse
    blob, and changing it must not bump the state version or take the
    edit lock.
    """
    __tablename__ = "backup_config"
    id = Column(Integer, primary_key=True, default=1)
    enabled = Column(Boolean, nullable=False, default=False)
    interval_hours = Column(Integer, nullable=False, default=24)
    dest_dir = Column(String, nullable=False, default="")
    last_auto_at = Column(DateTime, nullable=True)
    last_auto_file = Column(String, nullable=False, default="")
    last_auto_error = Column(String, nullable=False, default="")
    next_run_at = Column(DateTime, nullable=True)

class UpdateConfig(Base):
    """GitHub update source + the last result (one row, admin-only writes).

    Stored in its own table so a warehouse state save can never lose it and
    the background checker can read it without parsing the state blob.
    """
    __tablename__ = "update_config"
    id = Column(Integer, primary_key=True, default=1)
    repo_url = Column(String, nullable=False, default="")
    enabled = Column(Boolean, nullable=False, default=True)
    interval_minutes = Column(Integer, nullable=False, default=60)
    updated_at = Column(DateTime, nullable=True)
    updated_by = Column(String, nullable=False, default="")
    last_check_at = Column(DateTime, nullable=True)
    last_status = Column(String, nullable=False, default="")
    last_error = Column(String, nullable=False, default="")
    latest_version = Column(String, nullable=False, default="")
    latest_tag = Column(String, nullable=False, default="")
    latest_name = Column(String, nullable=False, default="")
    latest_notes = Column(Text, nullable=False, default="")
    latest_asset = Column(String, nullable=False, default="")
    latest_size = Column(Integer, nullable=False, default=0)
    latest_published = Column(String, nullable=False, default="")
    last_notified_tag = Column(String, nullable=False, default="")
    prepared_tag = Column(String, nullable=False, default="")
    prepared_file = Column(String, nullable=False, default="")


class UpdateHistory(Base):
    """Admin audit trail for update checks, downloads and prepared installs."""
    __tablename__ = "update_history"
    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime, default=server_now, index=True)
    actor = Column(String, nullable=False, default="")
    from_version = Column(String, nullable=False, default="")
    to_version = Column(String, nullable=False, default="")
    tag = Column(String, nullable=False, default="")
    status = Column(String, nullable=False, default="")
    details = Column(Text, nullable=False, default="")


class Log(Base):
    __tablename__ = "history"
    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=server_now)
    user = Column(String)
    action_type = Column(String)
    item_id = Column(Integer, nullable=True)
    details = Column(Text)

class StateCollectionItem(Base):
    """One batch / reservation / aggregate order (v3.8.1).

    These three collections grow for the life of the installation, so
    they no longer live inside the app_state JSON blob (which every
    save re-serializes and the 64 MB cap could eventually brick).
    One row per item, payload verbatim, hash for change detection so
    a save only writes rows that actually changed. The /api/state
    wire shape is unchanged: the server merges them back on load and
    extracts them on save.
    """
    __tablename__ = "state_collections"
    id = Column(Integer, primary_key=True, index=True)
    collection = Column(String, nullable=False, index=True)
    seq = Column(Integer, nullable=False, default=0)
    item_id = Column(String, nullable=False, default="")
    payload_hash = Column(String, nullable=False, default="")
    payload = Column(Text, nullable=False, default="{}")
    __table_args__ = (
        Index("ix_state_coll_seq", "collection", "seq"),
    )


class WarehouseLog(Base):
    """One warehouse event (v3.7.0) — formerly a row of state["logs"].

    The full original row is kept verbatim in `payload` (JSON) so the
    /api/logs response shape never changes; the extracted columns exist
    only for indexed filtering/sorting/analytics. There is deliberately
    NO retention cap: purchase and warehouse history is kept for the
    life of the installation (15+ years), and indexed SQLite queries
    stay fast at millions of rows where re-serializing a JSON blob
    inside app_state on every save did not.
    """
    __tablename__ = "warehouse_logs"
    id = Column(Integer, primary_key=True, index=True)
    log_key = Column(String, index=True, nullable=True)  # original row id; legacy dupes exist, so NOT unique
    ts = Column(String, nullable=False, default="", index=True)
    ts_utc = Column(Float, nullable=True, index=True)  # parsed epoch seconds for analytics/sort
    action = Column(String, nullable=False, default="", index=True)
    action_type = Column(String, nullable=False, default="")
    kind = Column(String, nullable=False, default="other", index=True)
    entity_type = Column(String, nullable=False, default="")
    entity_id = Column(String, nullable=False, default="")
    part_id = Column(String, nullable=False, default="")
    part_name = Column(String, nullable=False, default="")
    qty = Column(Float, nullable=True)
    user = Column(String, nullable=False, default="")
    source = Column(String, nullable=False, default="")
    project = Column(String, nullable=False, default="")
    details = Column(Text, nullable=False, default="")
    note = Column(Text, nullable=False, default="")
    search_text = Column(Text, nullable=False, default="")
    payload = Column(Text, nullable=False, default="{}")
    __table_args__ = (
        Index("ix_wlogs_part_ts", "part_id", "ts"),
        Index("ix_wlogs_action_ts", "action", "ts"),
        Index("ix_wlogs_kind_ts", "kind", "ts"),
        Index("ix_wlogs_entity_ts", "entity_type", "entity_id", "ts"),
    )


class Lock(Base):
    __tablename__ = "locks"
    id = Column(Integer, primary_key=True, index=True)
    resource = Column(String, index=True, nullable=False)  # e.g., "edit"
    user = Column(String, nullable=False)
    # v3.8.20: the edit "lock" is a per-tab capability, not a global
    # exclusion — many users/tabs hold rows at once and every write is
    # serialized by its BEGIN IMMEDIATE transaction + merge/CAS checks.
    device_id = Column(String, nullable=False, default="", server_default="")
    tab_id = Column(String, nullable=False, default="", server_default="")
    token = Column(String, nullable=False, default=lambda: secrets.token_urlsafe(32))
    locked_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, default=lambda: datetime.utcnow() + timedelta(seconds=LOCK_TTL))

class MutationOp(Base):
    """Idempotency record for one client mutation (v3.8.20).

    A retried request (lost response, double submit, aborted async save
    re-sent synchronously) carries the same op id; the second arrival
    returns the recorded result instead of applying twice. Rows are
    pruned by age in the reaper; they are not warehouse history.
    """
    __tablename__ = "mutation_ops"
    op_id = Column(String, primary_key=True)
    username = Column(String, nullable=False, default="", server_default="")
    kind = Column(String, nullable=False, default="", server_default="")
    result_json = Column(Text, nullable=False, default="{}", server_default="{}")
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class UserSession(Base):
    __tablename__ = "user_sessions"
    id = Column(String, primary_key=True)
    username = Column(String, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow, index=True)
    # v3.8.19: one account may have many tab sessions, but only on one
    # browser/device. device_id is a persistent random id in that
    # browser's localStorage; tab_id is per-tab sessionStorage. IP and
    # user-agent are audit/secondary signals only (NAT/DHCP/VPN make IP
    # unsuitable as identity).
    device_id = Column(String, nullable=False, default="", server_default="", index=True)
    tab_id = Column(String, nullable=False, default="", server_default="", index=True)
    ip_address = Column(String, nullable=False, default="", server_default="")
    user_agent = Column(String, nullable=False, default="", server_default="")

class StockRequest(Base):
    """A part-deduction request filed by a read-only user.

    Requests are not part of app_state so filing one needs only a valid
    session; fulfilling one is a single atomic server-side state write that
    records both the requester and the approver in the warehouse log.
    """
    __tablename__ = "stock_requests"
    id = Column(Integer, primary_key=True, index=True)
    part_id = Column(String, index=True, nullable=False)
    part_code = Column(String, nullable=False, default="")
    part_name = Column(String, nullable=False, default="")
    unit = Column(String, nullable=False, default="")
    # v88: quantities are floats (a request may deduct 2.5 of a part whose
    # stock is a float). SQLite stores a REAL in this column even on
    # databases created when it was INTEGER, so no migration is needed.
    qty = Column(Float, nullable=False)
    project_id = Column(String, nullable=False)
    project_name = Column(String, nullable=False, default="")
    note = Column(Text, nullable=False, default="")
    requester = Column(String, index=True, nullable=False)
    created_at = Column(DateTime, default=server_now)
    status = Column(String, nullable=False, default="pending")
    # v3.5.0 Stage C: supply requests (درخواست تامین) extend this table
    # instead of getting their own — a supply request IS a stock request
    # (same part/qty/project/requester/audit shape), only its lifecycle
    # differs (pending → added_to_purchase | canceled, never fulfilled).
    # 'deduct' = the v41/v72 withdrawal request; 'supply' = Stage C.
    kind = Column(String, nullable=False, default="deduct")
    approved_by = Column(String, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejected_by = Column(String, nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    canceled_by = Column(String, nullable=True)
    canceled_at = Column(DateTime, nullable=True)
    # v3.5.0 Stage D: the admin who completed the purchase that arrived
    # for this supply request, and when — so the requester's own list can
    # show «کالا رسید» with the right actor/time (see _stock_request_row).
    completed_by = Column(String, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    current_approver = Column(String, nullable=True, index=True)
    approval_history = Column(Text, nullable=False, default="[]")
    # v3.8.37 «سفارشات من»: an order may name an item that is not in the
    # warehouse yet. part_id/part_code stay '' (NOT NULL columns) until
    # the admin resolves it at receive time; the typed identity lives
    # in item_* so approval/purchase/receive never lose it.
    is_unregistered = Column(Integer, nullable=False, default=0,
                             server_default="0")
    item_mpn = Column(String, nullable=False, default="", server_default="")
    item_manufacturer = Column(String, nullable=False, default="",
                               server_default="")
    item_value = Column(String, nullable=False, default="", server_default="")
    item_link = Column(String, nullable=False, default="", server_default="")
    similar_ack = Column(String, nullable=False, default="", server_default="")
    order_source = Column(String, nullable=False, default="", server_default="")
    # v3.8.39 supplier suggestion + admin review audit (per order item).
    # suggested_* is what the requester typed (registered vendor id when
    # picked from the registry, free-text name otherwise); chosen_* is
    # what the admin confirmed at the add-to-purchase review step, with
    # its source: user | auto_last | alternative | manual.
    suggested_supplier = Column(String, nullable=False, default="",
                                server_default="")
    suggested_vendor_id = Column(Integer, nullable=True)
    suggested_link = Column(String, nullable=False, default="",
                            server_default="")
    chosen_supplier = Column(String, nullable=False, default="",
                             server_default="")
    chosen_vendor_id = Column(Integer, nullable=True)
    chosen_link = Column(String, nullable=False, default="",
                         server_default="")
    chosen_source = Column(String, nullable=False, default="",
                           server_default="")
    chosen_by = Column(String, nullable=False, default="",
                       server_default="")
    chosen_at = Column(DateTime, nullable=True)


class PurchaseOrder(Base):
    """One purchase order (v3.5.0 Stage D — «مدیریت خرید»).

    Storage decision: a NEW table, not an extension of stock_requests.
    A purchase order is not a stock request: (a) shortage-sourced orders
    have no stock_requests row at all — the shortage is computed live
    from open orders (aggData / feasData), so there is nothing to extend;
    (b) the order carries its own data (link, price, order date/code,
    ordered/completed/canceled actors and times, received quantity) and
    its own lifecycle (requested → ordered → completed / canceled) that
    must survive after the supply row leaves the Stage C queue; (c) the
    supply row keeps its own lifecycle and only mirrors the order's
    outcome in its status (ordered / completed / canceled) so the
    requester still sees the final state in their own list.
    The 'requested' stage is the item sitting in the purchase list
    before ordering (a queued supply row, or a computed shortage row);
    a row is created here the moment the admin confirms the order
    pop-up, with status 'ordered'.
    """
    __tablename__ = "purchase_orders"
    id = Column(Integer, primary_key=True, index=True)
    # 'supply' = filed by a preview user (supply_request_id set);
    # 'shortage' = computed shortage of an ongoing order (source_ref JSON).
    source_kind = Column(String, nullable=False, default="supply")
    supply_request_id = Column(Integer, nullable=True, index=True)
    part_id = Column(String, index=True, nullable=False)
    part_code = Column(String, nullable=False, default="")
    part_name = Column(String, nullable=False, default="")
    unit = Column(String, nullable=False, default="")
    qty_needed = Column(Float, nullable=False, default=0.0)
    qty_ordered = Column(Float, nullable=False)
    qty_received = Column(Float, nullable=False, default=0.0)
    # Closed short with zero received: spend is 0 and it is not a
    # lead-time sample (a legacy completed/0 row without the marker
    # is a pre-tracking full receipt and still counts in full).
    closed_short_zero = Column(Boolean, nullable=False, default=False,
                               server_default="0")
    # 'ordered' (pending) | 'completed' | 'canceled'
    status = Column(String, nullable=False, default="ordered")
    link = Column(String, nullable=False, default="")
    price = Column(Float, nullable=False, default=0.0)
    # ISO datetime as typed by the admin (purchase date + time).
    order_date = Column(String, nullable=False, default="")
    order_code = Column(String, nullable=False, default="")
    # JSON: for a shortage order, the ongoing orders/projects behind the
    # need ([{orderCode, orderKind, projectName, need}]); for a supply
    # order, the request's project name. Kept so the completed record
    # still says what the order was for.
    source_ref = Column(Text, nullable=False, default="[]")
    requester = Column(String, nullable=False, default="")
    project_name = Column(String, nullable=False, default="")
    ordered_by = Column(String, nullable=False, default="")
    ordered_at = Column(DateTime, nullable=True)
    completed_by = Column(String, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    # v3.8.6: current_approver / approval_history removed — approval
    # lives on StockRequest; the PO copies were never read or written.
    # Existing DBs keep the physical columns harmlessly (no DROP, so
    # downgrading stays safe); backups never carried them.
    supplier = Column(String, nullable=False, default="")
    vendor_id = Column(Integer, nullable=True, index=True)
    canceled_by = Column(String, nullable=True)
    canceled_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=server_now)
    # v3.7.0: normalized search haystack for server-side history search
    search_text = Column(Text, nullable=False, default="")
    # v3.8.37: copied from the supply row for unregistered items.
    is_unregistered = Column(Integer, nullable=False, default=0,
                             server_default="0")
    item_mpn = Column(String, nullable=False, default="", server_default="")
    item_manufacturer = Column(String, nullable=False, default="",
                               server_default="")
    item_value = Column(String, nullable=False, default="", server_default="")
    item_link = Column(String, nullable=False, default="", server_default="")
    similar_ack = Column(String, nullable=False, default="",
                         server_default="")
    order_source = Column(String, nullable=False, default="",
                          server_default="")
    # v3.8.39: copied from the supply row at PO creation (see
    # StockRequest); if the admin orders from a different supplier/link
    # than the reviewed choice, chosen_* is re-stamped manual/by them.
    suggested_supplier = Column(String, nullable=False, default="",
                                server_default="")
    suggested_vendor_id = Column(Integer, nullable=True)
    suggested_link = Column(String, nullable=False, default="",
                            server_default="")
    chosen_supplier = Column(String, nullable=False, default="",
                             server_default="")
    chosen_vendor_id = Column(Integer, nullable=True)
    chosen_link = Column(String, nullable=False, default="",
                         server_default="")
    chosen_source = Column(String, nullable=False, default="",
                           server_default="")
    chosen_by = Column(String, nullable=False, default="",
                       server_default="")
    chosen_at = Column(DateTime, nullable=True)
    __table_args__ = (
        Index("ix_po_status_created", "status", "created_at", "id"),
        Index("ix_po_vendor_status", "vendor_id", "status"),
        Index("ix_po_part_status", "part_id", "status"),
        Index("ix_po_order_code", "order_code"),
    )


class Vendor(Base):
    """Registered supplier / store profile with normalized dedup key and contact info."""
    __tablename__ = "vendors"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    norm_key = Column(String, unique=True, index=True, nullable=False)
    website = Column(String, nullable=False, default="")
    phone = Column(String, nullable=False, default="")
    mobile = Column(String, nullable=False, default="")
    contact_person = Column(String, nullable=False, default="")
    address = Column(Text, nullable=False, default="")
    category_tags = Column(String, nullable=False, default="")
    notes = Column(Text, nullable=False, default="")
    manual_lead_days = Column(Float, nullable=True)
    created_by = Column(String, nullable=False, default="")
    created_at = Column(DateTime, default=server_now)
    updated_at = Column(DateTime, default=server_now)


class PartImage(Base):
    """One stored image per part (part_id is the part's id in app_state).

    `image`/`thumb` are raw bytes; `mime` is detected from magic bytes, never
    trusted from a remote Content-Type alone. `source_url` is the canonical
    page URL the image was fetched from ("" for a manual upload). The link
    itself (`part.imgLink`) lives on the part record in app_state (frontend);
    only the bytes live here, so the state JSON stays small.
    """
    __tablename__ = "part_images"
    part_id = Column(String, primary_key=True, index=True)
    image = Column(LargeBinary, nullable=False)
    mime = Column(String, nullable=False, default="image/jpeg")
    source_url = Column(String, nullable=False, default="")
    thumb = Column(LargeBinary, nullable=True)
    # v3.7.0: the full image is a hashed file in MEDIA_DIR; `image` is
    # kept only as a legacy column (emptied by migration) so old DBs and
    # old backups still open. file_name is "<sha256>.<ext>".
    file_name = Column(String, nullable=False, default="")
    sha256 = Column(String, nullable=False, default="", index=True)
    size = Column(Integer, nullable=False, default=0)
    created_at = Column(String, nullable=False, default=lambda: server_now().isoformat())
    updated_at = Column(String, nullable=False, default=lambda: server_now().isoformat())


class PartSubstitute(Base):
    """One symmetric substitute relation between two parts (v3.5.0 Stage A).

    Storage decision: ONE row per unordered pair, stored canonically with
    part_id < substitute_id (plain string order). The relation is symmetric
    by definition — adding B as a substitute of A must make A appear on B's
    page — so a single canonical row is the whole relation: a read for part
    X returns every row where X is in either column, the other column being
    the substitute. This makes symmetry automatic (no second row to keep in
    sync), makes duplicates impossible (the composite PK rejects the same
    pair twice, in either order), and makes a delete remove both directions
    at once (there is only one row to delete). Two-row storage was rejected:
    it doubles the rows, needs both rows written/deleted atomically, and a
    crash between the two writes would leave a one-sided relation.
    """
    __tablename__ = "part_substitutes"
    part_id = Column(String, primary_key=True, index=True)
    substitute_id = Column(String, primary_key=True, index=True)
    created_at = Column(String, nullable=False, server_default="",
                        default=lambda: server_now().isoformat())


MAX_SUBSTITUTES_PER_PART = 10


class LicenseState(Base):
    """The active license + the trial clock (v75, offline licensing).

    One row (id=1). license_code is the full pasted code; payload_json is
    the verified payload. trial_started_at / trial_last_seen are the DB
    copies of the trial markers — the file/registry markers live outside
    the DB (design §Q4), and the earliest start among all four wins.
    """
    __tablename__ = "license_state"
    id = Column(Integer, primary_key=True, default=1)
    license_code = Column(Text, nullable=False, default="")
    payload_json = Column(Text, nullable=False, default="")
    activated_at = Column(DateTime, nullable=True)
    activated_by = Column(String, nullable=False, default="")
    hwid_hash = Column(String, nullable=False, default="")
    trial_started_at = Column(DateTime, nullable=True)
    trial_last_seen = Column(DateTime, nullable=True)
    stacked_expires_at = Column(DateTime, nullable=True)
    # v82 stacking: the effective expiry of a time-limited license. When
    # set, it governs instead of the code payload's exp (a second code
    # extends the FIRST code's remaining time); NULL means the payload's
    # exp governs, and a perpetual license always clears it.


SESSION_TTL = 600  # seconds without a heartbeat before a session row goes stale.
# Every authenticated request used to rewrite last_seen, so the 15s client poll
# turned into a stream of SQLite writes. A minute is far below SESSION_TTL, so
# sessions stay alive while the write load drops sharply.
SESSION_TOUCH_INTERVAL = 60  # seconds between last_seen writes for one session
# This is a backstop, not a user-visible timeout: the browser deletes its
# session on clean tab close (pagehide beacon) and silently re-logs in with
# the in-memory credentials whenever the row is gone, so editing is never
# interrupted by this timer. It only bounds how long a crashed client can
# block the same account from logging in on another device.

# v3.7.0 long-term retention: warehouse logs live in the indexed
# warehouse_logs table and server audit rows in history; NEITHER is capped
# any more — purchase/warehouse history is kept for the life of the
# installation. The old 50000-row caps are gone (they silently deleted
# history). STATE_LOGS_CAP/HISTORY_KEEP remain only as names old tests and
# tools may import; nothing enforces them.
STATE_LOGS_CAP = 0      # 0 = unlimited (warehouse_logs table)
BATCH_LOGS_CAP = 200    # per-batch b["logs"] entries kept (newest) — the
                        # batch's own activity trail; the warehouse log
                        # table keeps the full record regardless
HISTORY_KEEP = 0        # 0 = unlimited (history table)
# State payload ceiling: parts/projects/BOM for ~4000 parts is ~1 MB; the
# ceiling only rejects absurd payloads. Log rows no longer travel inside
# the state blob, so this no longer needs to scale with history size.
MAX_STATE_BYTES = 64 * 1024 * 1024  # reject absurd state payloads

def _normalize_session_id(session_id: Optional[str]) -> Optional[str]:
    """Return the single session id even if the client sent a merged header.

    Calling XHR.setRequestHeader('X-Session-Id', ...) twice merges the values
    into one comma-joined header ('id, id'). Take the first token so such
    requests still match the stored session instead of silently missing it.
    """
    if not session_id:
        return session_id
    return session_id.split(",")[0].strip() or session_id

# ==== Idempotent startup migration, before any ORM table queries ====
def migrate_database():
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(bind=connection)
        # v3.8.35: shared daily Mouser cache (see MouserDailyCache).
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS mouser_daily_cache ("
            "cache_key VARCHAR PRIMARY KEY, "
            "tehran_date VARCHAR NOT NULL, "
            "payload_json VARCHAR NOT NULL DEFAULT '{}', "
            "fetched_at VARCHAR NOT NULL DEFAULT '', "
            "fetched_by VARCHAR NOT NULL DEFAULT '')")
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_mouser_daily_cache_date "
            "ON mouser_daily_cache(tehran_date)")
        # Startup cleanup: yesterday's Mouser rows never survive a restart.
        _tehran_today = (server_now() + TEHRAN_OFFSET).date().isoformat()
        connection.exec_driver_sql(
            "DELETE FROM mouser_daily_cache WHERE tehran_date != ?",
            (_tehran_today,))
        # v71: part images live in their own table (bytes must never enter
        # app_state). create_all above already creates it for a fresh DB;
        # the explicit DDL below is belt-and-braces for a live DB whose
        # metadata may predate the model.
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS part_images ("
            "part_id VARCHAR PRIMARY KEY, image BLOB NOT NULL, "
            "mime VARCHAR NOT NULL DEFAULT 'image/jpeg', "
            "source_url VARCHAR NOT NULL DEFAULT '', thumb BLOB, "
            "created_at VARCHAR NOT NULL DEFAULT '', "
            "updated_at VARCHAR NOT NULL DEFAULT '')")
        # v3.5.0 Stage A: substitute parts — one canonical row per unordered
        # pair (part_id < substitute_id); see PartSubstitute. create_all
        # above already creates it for a fresh DB; the explicit DDL below is
        # belt-and-braces for a live DB whose metadata predates the model.
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS part_substitutes ("
            "part_id VARCHAR NOT NULL, substitute_id VARCHAR NOT NULL, "
            "created_at VARCHAR NOT NULL DEFAULT '', "
            "PRIMARY KEY (part_id, substitute_id))")
        # v75: offline licensing — the active license + the trial clock.
        # create_all above already creates it for a fresh DB; the explicit
        # DDL below is belt-and-braces for a live DB whose metadata may
        # predate the model.
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS license_state ("
            "id INTEGER PRIMARY KEY, license_code TEXT NOT NULL DEFAULT '', "
            "payload_json TEXT NOT NULL DEFAULT '', activated_at DATETIME, "
            "activated_by VARCHAR NOT NULL DEFAULT '', "
            "hwid_hash VARCHAR NOT NULL DEFAULT '', "
            "trial_started_at DATETIME, trial_last_seen DATETIME, "
            "stacked_expires_at DATETIME)")
        # v82: license stacking — the effective expiry lives in the DB.
        lic_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(license_state)")}
        if "stacked_expires_at" not in lic_columns:
            connection.exec_driver_sql("ALTER TABLE license_state ADD COLUMN stacked_expires_at DATETIME")
        state_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(app_state)")}
        if "version" not in state_columns:
            connection.exec_driver_sql("ALTER TABLE app_state ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
        lock_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(locks)")}
        if "token" not in lock_columns:
            connection.exec_driver_sql("ALTER TABLE locks ADD COLUMN token VARCHAR")
        for _name in ("device_id", "tab_id"):
            if _name not in lock_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE locks ADD COLUMN %s VARCHAR NOT NULL DEFAULT ''" % _name)
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS mutation_ops ("
            "op_id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL DEFAULT '', "
            "kind VARCHAR NOT NULL DEFAULT '', "
            "result_json TEXT NOT NULL DEFAULT '{}', created_at DATETIME)")
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_mutation_ops_created "
            "ON mutation_ops (created_at)")
        session_columns = {row[1] for row in connection.exec_driver_sql(
            "PRAGMA table_info(user_sessions)")}
        for _name in ("device_id", "tab_id", "ip_address", "user_agent"):
            if _name not in session_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE user_sessions ADD COLUMN %s VARCHAR NOT NULL DEFAULT ''" % _name)
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_user_sessions_device ON user_sessions (username, device_id)")
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_user_sessions_tab ON user_sessions (username, tab_id)")
        time_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(server_time)")}
        if "provider" not in time_cols:
            connection.exec_driver_sql("ALTER TABLE server_time ADD COLUMN provider VARCHAR DEFAULT 'ntp.time.ir'")
        if "clock_ok" not in time_cols:
            connection.exec_driver_sql("ALTER TABLE server_time ADD COLUMN clock_ok BOOLEAN DEFAULT 1")
        if "clock_source" not in time_cols:
            connection.exec_driver_sql("ALTER TABLE server_time ADD COLUMN clock_source VARCHAR DEFAULT 'internet'")
        req_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(stock_requests)")}
        for name, ddl in (("rejected_by", "VARCHAR"), ("rejected_at", "DATETIME"),
                          ("canceled_by", "VARCHAR"), ("canceled_at", "DATETIME")):
            if name not in req_cols:
                connection.exec_driver_sql(
                    "ALTER TABLE stock_requests ADD COLUMN %s %s" % (name, ddl))
        # v3.5.0 Stage C: supply requests live in stock_requests with
        # kind='supply' (see StockRequest). Old rows predate the column,
        # so backfill them as deduction requests after adding it.
        if "kind" not in req_cols:
            connection.exec_driver_sql(
                "ALTER TABLE stock_requests ADD COLUMN kind VARCHAR NOT NULL DEFAULT 'deduct'")
            connection.exec_driver_sql(
                "UPDATE stock_requests SET kind = 'deduct' WHERE kind IS NULL OR kind = ''")
        # v3.5.0 Stage D: purchase orders — one row per confirmed order
        # (see PurchaseOrder). create_all above already creates it for a
        # fresh DB; the explicit DDL below is belt-and-braces for a live
        # DB whose metadata predates the model.
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS purchase_orders ("
            "id INTEGER PRIMARY KEY, source_kind VARCHAR NOT NULL DEFAULT 'supply', "
            "supply_request_id INTEGER, part_id VARCHAR NOT NULL, "
            "part_code VARCHAR NOT NULL DEFAULT '', part_name VARCHAR NOT NULL DEFAULT '', "
            "unit VARCHAR NOT NULL DEFAULT '', qty_needed FLOAT NOT NULL DEFAULT 0.0, "
            "qty_ordered FLOAT NOT NULL, qty_received FLOAT NOT NULL DEFAULT 0.0, "
            "status VARCHAR NOT NULL DEFAULT 'ordered', link VARCHAR NOT NULL DEFAULT '', "
            "price FLOAT NOT NULL DEFAULT 0.0, order_date VARCHAR NOT NULL DEFAULT '', "
            "order_code VARCHAR NOT NULL DEFAULT '', source_ref TEXT NOT NULL DEFAULT '[]', "
            "requester VARCHAR NOT NULL DEFAULT '', project_name VARCHAR NOT NULL DEFAULT '', "
            "ordered_by VARCHAR NOT NULL DEFAULT '', ordered_at DATETIME, "
            "completed_by VARCHAR, completed_at DATETIME, "
            "supplier VARCHAR NOT NULL DEFAULT '', vendor_id INTEGER, "
            "canceled_by VARCHAR, canceled_at DATETIME, "
            "created_at DATETIME)")
        po_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(purchase_orders)")}
        if "supplier" not in po_cols:
            connection.exec_driver_sql(
                "ALTER TABLE purchase_orders ADD COLUMN supplier VARCHAR NOT NULL DEFAULT ''")
        if "vendor_id" not in po_cols:
            connection.exec_driver_sql(
                "ALTER TABLE purchase_orders ADD COLUMN vendor_id INTEGER")
        if "closed_short_zero" not in po_cols:
            connection.exec_driver_sql(
                "ALTER TABLE purchase_orders ADD COLUMN "
                "closed_short_zero BOOLEAN NOT NULL DEFAULT 0")
            # Legacy migration: a completed/0 row whose history holds
            # a purchase_close event WAS closed short with nothing
            # received — mark it. Ambiguous legacy rows (no such
            # event) keep counting as full receipts.
            try:
                connection.exec_driver_sql(
                    "UPDATE purchase_orders SET closed_short_zero = 1 "
                    "WHERE status = 'completed' AND qty_received = 0 "
                    "AND EXISTS (SELECT 1 FROM warehouse_logs "
                    "WHERE warehouse_logs.action_type = 'purchase_close' "
                    "AND warehouse_logs.entity_type = 'purchase_orders' "
                    "AND warehouse_logs.entity_id = "
                    "CAST(purchase_orders.id AS TEXT))")
            except Exception:
                pass
        # v3.8.42 repair: a pre-fix restore could store the text
        # 'True'/'False' in this BOOLEAN column; bool('False') is
        # truthy in Python while SQL is_(True) matches neither, so
        # supplier history skipped every restored PO. Normalise.
        try:
            connection.exec_driver_sql(
                "UPDATE purchase_orders SET closed_short_zero = "
                "CASE WHEN closed_short_zero IN ('True', 'true', '1') "
                "THEN 1 ELSE 0 END "
                "WHERE typeof(closed_short_zero) = 'text'")
        except Exception:
            pass
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS vendors ("
            "id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, "
            "norm_key VARCHAR NOT NULL UNIQUE, "
            "website VARCHAR NOT NULL DEFAULT '', phone VARCHAR NOT NULL DEFAULT '', "
            "mobile VARCHAR NOT NULL DEFAULT '', contact_person VARCHAR NOT NULL DEFAULT '', "
            "address TEXT NOT NULL DEFAULT '', category_tags VARCHAR NOT NULL DEFAULT '', "
            "notes TEXT NOT NULL DEFAULT '', manual_lead_days FLOAT, "
            "created_by VARCHAR NOT NULL DEFAULT '', "
            "created_at DATETIME, updated_at DATETIME)")
        # v3.5.0 Stage D: the supply row records who completed its purchase.
        req_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(stock_requests)")}
        for name, ddl in (("completed_by", "VARCHAR"), ("completed_at", "DATETIME"),
                          ("current_approver", "VARCHAR")):
            if name not in req_cols:
                connection.exec_driver_sql(
                    "ALTER TABLE stock_requests ADD COLUMN %s %s" % (name, ddl))
        if "approval_history" not in req_cols:
            connection.exec_driver_sql(
                "ALTER TABLE stock_requests ADD COLUMN approval_history TEXT NOT NULL DEFAULT '[]'")
        # v3.8.37 «سفارشات من» unregistered-item columns (both tables).
        _item_cols = (("is_unregistered", "INTEGER NOT NULL DEFAULT 0"),
                      ("item_mpn", "VARCHAR NOT NULL DEFAULT ''"),
                      ("item_manufacturer", "VARCHAR NOT NULL DEFAULT ''"),
                      ("item_value", "VARCHAR NOT NULL DEFAULT ''"),
                      ("item_link", "VARCHAR NOT NULL DEFAULT ''"),
                      ("similar_ack", "VARCHAR NOT NULL DEFAULT ''"),
                      ("order_source", "VARCHAR NOT NULL DEFAULT ''"))
        _sr_cols_now = {row[1] for row in connection.exec_driver_sql(
            "PRAGMA table_info(stock_requests)")}
        for _name, _ddl in _item_cols:
            if _name not in _sr_cols_now:
                connection.exec_driver_sql(
                    "ALTER TABLE stock_requests ADD COLUMN %s %s"
                    % (_name, _ddl))
        _po_cols_now2 = {row[1] for row in connection.exec_driver_sql(
            "PRAGMA table_info(purchase_orders)")}
        for _name, _ddl in _item_cols:
            if _name not in _po_cols_now2:
                connection.exec_driver_sql(
                    "ALTER TABLE purchase_orders ADD COLUMN %s %s"
                    % (_name, _ddl))
        # v3.8.39 supplier suggestion / chosen-supplier audit columns.
        _supplier_cols = (
            ("suggested_supplier", "VARCHAR NOT NULL DEFAULT ''"),
            ("suggested_vendor_id", "INTEGER"),
            ("suggested_link", "VARCHAR NOT NULL DEFAULT ''"),
            ("chosen_supplier", "VARCHAR NOT NULL DEFAULT ''"),
            ("chosen_vendor_id", "INTEGER"),
            ("chosen_link", "VARCHAR NOT NULL DEFAULT ''"),
            ("chosen_source", "VARCHAR NOT NULL DEFAULT ''"),
            ("chosen_by", "VARCHAR NOT NULL DEFAULT ''"),
            ("chosen_at", "DATETIME"))
        for _tbl in ("stock_requests", "purchase_orders"):
            _cols_now = {row[1] for row in connection.exec_driver_sql(
                "PRAGMA table_info(%s)" % _tbl)}
            for _name, _ddl in _supplier_cols:
                if _name not in _cols_now:
                    connection.exec_driver_sql(
                        "ALTER TABLE %s ADD COLUMN %s %s"
                        % (_tbl, _name, _ddl))
        # Granular per-user permissions: add columns on existing DBs and backfill
        # legacy non-admin editors (can_edit=1) once so existing accounts keep access.
        user_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(users)")}
        if "approver" not in user_cols:
            connection.exec_driver_sql("ALTER TABLE users ADD COLUMN approver VARCHAR")
        added_perm_cols = False
        for pcol in ("perm_stock_io", "perm_warehouse_full", "perm_project_orders", "perm_projects_full"):
            if pcol not in user_cols:
                connection.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN %s BOOLEAN NOT NULL DEFAULT 0" % pcol)
                added_perm_cols = True
        if added_perm_cols:
            connection.exec_driver_sql(
                "UPDATE users SET perm_stock_io=1, perm_warehouse_full=1, "
                "perm_project_orders=1, perm_projects_full=1 "
                "WHERE is_admin=0 AND can_edit=1")
        # v89: delete the duplicate test rows the user approved removing
        # (2026-12-04, «آره حذف کن. مهم نیستند.»). Exact ids only — the
        # 12 `test-part-activity` / `T-ACT-1` parts (the only duplicate
        # stock code in the DB; while present, no backup can be restored)
        # and the 8 prjItems rows for part `d3d4997aa34` in project
        # `59gju2bzo69` («تست»). The part itself is real and stays, as do
        # its BOM rows in other projects and the 181 multi-code names.
        # Idempotent: a second start finds nothing and writes nothing.
        # The cheap substring pre-check keeps a clean DB's startup cost
        # to one string scan of the stored JSON.
        try:
            row = connection.exec_driver_sql("SELECT data FROM app_state WHERE id = 1").first()
            if row and row[0] and ("test-part-activity" in row[0]
                                   or "d3d4997aa34" in row[0]):
                stored = json.loads(row[0])
                parts = stored.get("parts")
                items = stored.get("prjItems")
                removed_parts = removed_items = 0
                if isinstance(parts, list):
                    kept = [p for p in parts if not (
                        isinstance(p, dict)
                        and str(p.get("id")) == "test-part-activity"
                        and str(p.get("stockCode")) == "T-ACT-1")]
                    removed_parts = len(parts) - len(kept)
                    stored["parts"] = kept
                if isinstance(items, list):
                    kept = [r for r in items if not (
                        isinstance(r, dict)
                        and str(r.get("partId")) == "d3d4997aa34"
                        and str(r.get("prjId")) == "59gju2bzo69")]
                    removed_items = len(items) - len(kept)
                    stored["prjItems"] = kept
                if removed_parts or removed_items:
                    connection.exec_driver_sql(
                        "UPDATE app_state SET data = ? WHERE id = 1",
                        (json.dumps(stored, ensure_ascii=False),))
                    print("[migrate] v89 duplicate cleanup: removed %d test part(s) "
                          "and %d duplicate BOM row(s)"
                          % (removed_parts, removed_items), flush=True)
        except Exception:
            pass
        # ==== v3.7.0 long-term storage migration ====
        # Warehouse logs: app_state.data["logs"] -> warehouse_logs table
        # (indexed, uncapped), in this same transaction, then the blob is
        # rewritten without them. Idempotent: a second start sees no blob
        # logs. app_state.version is NOT bumped — log content is unchanged,
        # so connected clients' X-State-Version stays valid.
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS warehouse_logs ("
            "id INTEGER PRIMARY KEY, log_key VARCHAR, ts VARCHAR NOT NULL DEFAULT '', "
            "ts_utc FLOAT, action VARCHAR NOT NULL DEFAULT '', "
            "action_type VARCHAR NOT NULL DEFAULT '', kind VARCHAR NOT NULL DEFAULT 'other', "
            "entity_type VARCHAR NOT NULL DEFAULT '', entity_id VARCHAR NOT NULL DEFAULT '', "
            "part_id VARCHAR NOT NULL DEFAULT '', part_name VARCHAR NOT NULL DEFAULT '', "
            "qty FLOAT, user VARCHAR NOT NULL DEFAULT '', source VARCHAR NOT NULL DEFAULT '', "
            "project VARCHAR NOT NULL DEFAULT '', search_text TEXT NOT NULL DEFAULT '', "
            "details TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', "
            "payload TEXT NOT NULL DEFAULT '{}')")
        _wlog_cols = {row[1] for row in connection.exec_driver_sql(
            "PRAGMA table_info(warehouse_logs)")}
        for _name in ("details", "note"):
            if _name not in _wlog_cols:
                connection.exec_driver_sql(
                    "ALTER TABLE warehouse_logs ADD COLUMN %s "
                    "TEXT NOT NULL DEFAULT ''" % _name)
        # v3.8.14: details/note are extracted columns so sorting a page by
        # them stays in SQL instead of loading every matching payload into
        # Python. Backfill is a single json_extract UPDATE (idempotent:
        # only rows whose extracted copy is still empty are touched).
        try:
            connection.exec_driver_sql(
                "UPDATE warehouse_logs SET "
                "details = COALESCE(json_extract(payload, '$.details'), ''), "
                "note = COALESCE(json_extract(payload, '$.note'), '') "
                "WHERE details = '' AND note = '' AND payload LIKE '{%'")
        except Exception:
            pass
        # v3.8.14: refresh the stored kind of rows classified under the old
        # taxonomy (purchase rows hid inside part_request, project groups
        # and vendor merges inside "other", stocktake inside part_in/out).
        # Payloads are NOT rewritten — only the derived filter column.
        for _kind, _where in (
                ("project_group", "action_type LIKE 'prjGroup%'"),
                ("vendor_merge", "action_type = 'vendor_merge'"),
                ("stocktake_in", "action_type = 'stocktake_in'"),
                ("stocktake_out", "action_type = 'stocktake_out'"),
                ("stocktake", "action_type = 'stocktake'"),
                ("purchase_receive",
                 "details LIKE 'تکمیل خرید%' OR details LIKE 'دریافت جزئی خرید%'"),
                ("purchase_create", "details LIKE 'سفارش خرید ثبت شد%'"),
                ("purchase_edit", "details LIKE 'سفارش خرید ویرایش شد%'"),
                ("purchase_cancel",
                 "details LIKE 'سفارش خرید لغو شد%' "
                 "OR details LIKE 'باقی‌ماندهٔ سفارش خرید لغو%'"),
                ("purchase_close", "details LIKE 'بستن نهایی سفارش خرید%'"),
                ("supply_request",
                 "action_type = 'part_request' AND ("
                 "details LIKE 'درخواست تامین%' OR details LIKE 'تایید سرپرست%' "
                 "OR details LIKE 'تایید نهایی سرپرست%' "
                 "OR details LIKE 'رد سرپرست%')"),
                ("category", "part_name LIKE 'حذف گروه «%'")):
            try:
                connection.exec_driver_sql(
                    "UPDATE warehouse_logs SET kind = ? "
                    "WHERE kind != ? AND (%s)" % _where, (_kind, _kind))
            except Exception:
                pass
        # v3.8.16: an admin named as chain approver stranded the request
        # in awaiting_approval (admin desk/bell only holds pending rows).
        # The admin IS the desk, so release those rows to pending.
        try:
            connection.exec_driver_sql(
                "UPDATE stock_requests SET status = 'pending', "
                "current_approver = NULL WHERE status = 'awaiting_approval' "
                "AND current_approver IN "
                "(SELECT username FROM users WHERE is_admin = 1)")
        except Exception:
            pass
        for _ddl in (
                "CREATE INDEX IF NOT EXISTS ix_warehouse_logs_log_key ON warehouse_logs(log_key)",
                "CREATE INDEX IF NOT EXISTS ix_warehouse_logs_ts ON warehouse_logs(ts)",
                "CREATE INDEX IF NOT EXISTS ix_warehouse_logs_ts_utc ON warehouse_logs(ts_utc)",
                "CREATE INDEX IF NOT EXISTS ix_warehouse_logs_action ON warehouse_logs(action)",
                "CREATE INDEX IF NOT EXISTS ix_warehouse_logs_kind ON warehouse_logs(kind)",
                "CREATE INDEX IF NOT EXISTS ix_wlogs_part_ts ON warehouse_logs(part_id, ts)",
                "CREATE INDEX IF NOT EXISTS ix_wlogs_action_ts ON warehouse_logs(action, ts)",
                "CREATE INDEX IF NOT EXISTS ix_wlogs_kind_ts ON warehouse_logs(kind, ts)",
                "CREATE INDEX IF NOT EXISTS ix_wlogs_entity_ts ON warehouse_logs(entity_type, entity_id, ts)",
                "CREATE INDEX IF NOT EXISTS ix_po_status_created ON purchase_orders(status, created_at, id)",
                "CREATE INDEX IF NOT EXISTS ix_po_status_orderdate ON purchase_orders(status, order_date, id)",
                "CREATE INDEX IF NOT EXISTS ix_po_vendor_status ON purchase_orders(vendor_id, status)",
                "CREATE INDEX IF NOT EXISTS ix_po_part_status ON purchase_orders(part_id, status)",
                "CREATE INDEX IF NOT EXISTS ix_po_order_code ON purchase_orders(order_code)",
                "CREATE INDEX IF NOT EXISTS ix_po_supplier ON purchase_orders(supplier)",
                "CREATE INDEX IF NOT EXISTS ix_sr_status_kind ON stock_requests(status, kind, created_at)",
                "CREATE INDEX IF NOT EXISTS ix_sr_requester_status ON stock_requests(requester, status)",
                # v3.8.15 (15-year capacity proof): the purchase list's
                # default sort is coalesce(order_date, created_at) — an
                # expression no plain column index serves, so the first
                # page sorted the whole history (1.05 s at 274k orders).
                # These expression indexes match the query text exactly.
                "CREATE INDEX IF NOT EXISTS ix_po_date_expr ON purchase_orders"
                "((coalesce(nullif(order_date, ''), "
                "strftime('%Y-%m-%dT%H:%M', created_at))) DESC, id DESC)",
                "CREATE INDEX IF NOT EXISTS ix_po_status_date_expr "
                "ON purchase_orders(status, "
                "(coalesce(nullif(order_date, ''), "
                "strftime('%Y-%m-%dT%H:%M', created_at))) DESC, id DESC)",
                # Vendor aggregates + lead-time durations: covering
                # indexes so the vendors page never does row lookups
                # over the whole PO history (1.1 s of lookups at
                # 274k orders without them, 15-year capacity proof).
                "CREATE INDEX IF NOT EXISTS ix_po_vendor_status_date "
                "ON purchase_orders(vendor_id, status, order_date, id, "
                "price, qty_ordered, qty_received, created_at)",
                "CREATE INDEX IF NOT EXISTS ix_po_completed_durations "
                "ON purchase_orders(status, order_date DESC, id DESC, "
                "vendor_id, ordered_at, completed_at, created_at)",
                # Consumption analytics: action + time window + part,
                # covering action_type/qty so no table lookups per row.
                "CREATE INDEX IF NOT EXISTS ix_wlogs_analytics "
                "ON warehouse_logs(action, ts_utc, part_id, action_type, qty)",
                # Log counts by project kind + meta source/project pools.
                "CREATE INDEX IF NOT EXISTS ix_wlogs_kind_entity "
                "ON warehouse_logs(kind, entity_id)",
                "CREATE INDEX IF NOT EXISTS ix_wlogs_source "
                "ON warehouse_logs(source)",
                "CREATE INDEX IF NOT EXISTS ix_wlogs_project "
                "ON warehouse_logs(project)",
                # Idle-parts activity: last usage per part.
                "CREATE INDEX IF NOT EXISTS ix_wlogs_part_action_tsutc "
                "ON warehouse_logs(part_id, action, ts_utc)"): 
            connection.exec_driver_sql(_ddl)
        # Part images: hashed-file columns (full image moves to MEDIA_DIR).
        img_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(part_images)")}
        for _name, _ddl in (("file_name", "VARCHAR NOT NULL DEFAULT ''"),
                            ("sha256", "VARCHAR NOT NULL DEFAULT ''"),
                            ("size", "INTEGER NOT NULL DEFAULT 0")):
            if _name not in img_cols:
                connection.exec_driver_sql(
                    "ALTER TABLE part_images ADD COLUMN %s %s" % (_name, _ddl))
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_part_images_sha256 ON part_images(sha256)")
        po_cols_now = {row[1] for row in connection.exec_driver_sql(
            "PRAGMA table_info(purchase_orders)")}
        if "search_text" not in po_cols_now:
            connection.exec_driver_sql(
                "ALTER TABLE purchase_orders ADD COLUMN search_text TEXT NOT NULL DEFAULT ''")
        # Backfill search haystacks for orders written before v3.7.0.
        try:
            stale = connection.exec_driver_sql(
                "SELECT id, part_code, part_name, order_code, supplier, "
                "requester, project_name, link, source_ref FROM purchase_orders "
                "WHERE search_text = ''").fetchall()
            for _row in stale:
                connection.exec_driver_sql(
                    "UPDATE purchase_orders SET search_text = ? WHERE id = ?",
                    (_search_norm(" ".join(str(x or "") for x in _row[1:])), _row[0]))
        except Exception:
            pass
        try:
            connection.exec_driver_sql("SAVEPOINT v370_log_migration")
            row = connection.exec_driver_sql(
                "SELECT data FROM app_state WHERE id = 1").first()
            if row and row[0]:
                stored = json.loads(row[0])
                blob_logs = stored.get("logs") if isinstance(stored, dict) else None
                if isinstance(blob_logs, list) and blob_logs:
                    cols = ("log_key", "ts", "ts_utc", "action", "action_type",
                            "kind", "entity_type", "entity_id", "part_id",
                            "part_name", "qty", "user", "source", "project",
                            "search_text", "details", "note", "payload")
                    sql = ("INSERT INTO warehouse_logs (%s) VALUES (%s)"
                           % (", ".join(cols), ", ".join("?" * len(cols))))
                    migrated = 0
                    for entry in blob_logs:
                        if not isinstance(entry, dict):
                            continue
                        values = _warehouse_log_columns(entry)
                        connection.exec_driver_sql(
                            sql, tuple(values[c] for c in cols))
                        migrated += 1
                    stored["logs"] = []
                    connection.exec_driver_sql(
                        "UPDATE app_state SET data = ? WHERE id = 1",
                        (json.dumps(stored, ensure_ascii=False),))
                    print("[migrate] v3.7.0 warehouse logs: %d rows moved "
                          "to warehouse_logs" % migrated, flush=True)
                # Batch activity trails stay capped per batch.
                if isinstance(stored, dict):
                    before = json.dumps(stored, ensure_ascii=False)
                    trim_state_payload(stored)
                    after = json.dumps(stored, ensure_ascii=False)
                    if after != before:
                        connection.exec_driver_sql(
                            "UPDATE app_state SET data = ? WHERE id = 1", (after,))
            connection.exec_driver_sql("RELEASE v370_log_migration")
        except Exception as _mig_err:
            # A failed log migration must not brick startup; roll back to
            # the savepoint so no partial rows commit, the blob logs stay
            # put and the next start retries. (The transaction still
            # commits the DDL above.)
            try:
                connection.exec_driver_sql("ROLLBACK TO v370_log_migration")
                connection.exec_driver_sql("RELEASE v370_log_migration")
            except Exception:
                pass
            print("[migrate] v3.7.0 log migration deferred: %r" % (_mig_err,),
                  flush=True)
        # Part-image blobs -> hashed files. Best-effort and resumable: a
        # row whose file write fails keeps its blob and is retried on the
        # next start; reads dual-serve file-or-blob meanwhile.
        try:
            blob_rows = connection.exec_driver_sql(
                "SELECT part_id, image, mime FROM part_images "
                "WHERE image IS NOT NULL AND length(image) > 0").fetchall()
            moved = 0
            for part_id, blob, mime in blob_rows:
                try:
                    file_name, sha = _media_write(bytes(blob), mime or "image/jpeg")
                except Exception:
                    continue
                connection.exec_driver_sql(
                    "UPDATE part_images SET image = X'', file_name = ?, "
                    "sha256 = ?, size = ? WHERE part_id = ?",
                    (file_name, sha, len(blob), part_id))
                moved += 1
            if moved:
                print("[migrate] v3.7.0 part images: %d full images moved "
                      "to media files" % moved, flush=True)
        except Exception as _img_err:
            print("[migrate] v3.7.0 image migration deferred: %r" % (_img_err,),
                  flush=True)
        # get_history pages by (timestamp, id); without this index every page
        # sorts the whole audit table.
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_history_ts_id ON history(timestamp, id)")
        # v3.8.41: supplier picker aggregates stock-in event suppliers;
        # keep that read indexed as warehouse_logs grows for 15+ years.
        try:
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_warehouse_logs_action_source "
                "ON warehouse_logs(action, source)")
        except Exception:
            pass
        # v3.8.20: edit capability is per user/tab — the old unique
        # index on locks(resource) (one holder worldwide) must go.
        connection.exec_driver_sql("DROP INDEX IF EXISTS uq_locks_resource")
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_locks_resource_user_tab "
            "ON locks(resource, user, tab_id)")

# ==== Dependency ====
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

_PERM_KEYS = ("stock_io", "warehouse_full", "project_orders", "projects_full")
_PERM_LABELS = (
    ("read_only", "دسترسی فقط خواندنی (کاربر معمولی)"),
    ("stock_io", "ورود و خروجی قطعه"),
    ("warehouse_full", "دسترسی کامل بخش انبار قطعات و پالت‌ها"),
    ("project_orders", "سفارش‌گذاری پروژه‌ها و ویرایش سفارشات"),
    ("projects_full", "دسترسی کامل بخش پروژه‌ها"),
)
_PERM_LABEL_MAP = dict(_PERM_LABELS)
_PERM_TITLES = {
    "stock_io": "ورود و خروجی قطعه",
    "warehouse_full": "دسترسی کامل بخش انبار قطعات و پالت‌ها",
    "project_orders": "سفارش‌گذاری پروژه‌ها و ویرایش سفارشات",
    "projects_full": "دسترسی کامل بخش پروژه‌ها",
}


def _normalize_permissions(raw_perms=None, *, is_admin: bool = False,
                           legacy_can_edit: Optional[bool] = None) -> dict:
    """Normalize granular permissions with hierarchical inclusion and read_only flag."""
    if is_admin:
        return {
            "read_only": False,
            "stock_io": True,
            "warehouse_full": True,
            "project_orders": True,
            "projects_full": True,
        }
    if isinstance(raw_perms, dict):
        has_any_edit = any(bool(raw_perms.get(k)) for k in _PERM_KEYS)
        if raw_perms.get("read_only") and not has_any_edit:
            wh_full = stock_io = prj_full = prj_orders = False
        else:
            wh_full = bool(raw_perms.get("warehouse_full", False))
            stock_io = bool(raw_perms.get("stock_io", False)) or wh_full
            prj_full = bool(raw_perms.get("projects_full", False))
            prj_orders = bool(raw_perms.get("project_orders", False)) or prj_full
    elif legacy_can_edit is not None:
        v = bool(legacy_can_edit)
        wh_full = stock_io = prj_full = prj_orders = v
    else:
        wh_full = stock_io = prj_full = prj_orders = False
    return {
        "read_only": not (stock_io or wh_full or prj_orders or prj_full),
        "stock_io": stock_io,
        "warehouse_full": wh_full,
        "project_orders": prj_orders,
        "projects_full": prj_full,
    }


def _user_permissions(user) -> dict:
    """Return effective permissions dict for a User ORM object or snapshot."""
    is_admin = bool(getattr(user, "is_admin", False))
    if is_admin:
        return _normalize_permissions(None, is_admin=True)
    if hasattr(user, "perm_stock_io"):
        raw = {
            "stock_io": bool(getattr(user, "perm_stock_io", False)),
            "warehouse_full": bool(getattr(user, "perm_warehouse_full", False)),
            "project_orders": bool(getattr(user, "perm_project_orders", False)),
            "projects_full": bool(getattr(user, "perm_projects_full", False)),
        }
        # Support tests creating a User(can_edit=True) directly without perm_* cols.
        if bool(getattr(user, "can_edit", False)) and not any(raw.values()):
            raw = {k: True for k in _PERM_KEYS}
        return _normalize_permissions(raw, is_admin=False)
    if hasattr(user, "permissions") and isinstance(getattr(user, "permissions"), dict):
        return _normalize_permissions(user.permissions, is_admin=False)
    return _normalize_permissions(None, is_admin=False,
                                  legacy_can_edit=bool(getattr(user, "can_edit", False)))


def _permissions_summary_fa(perms: dict, is_admin: bool = False) -> str:
    if is_admin:
        return "دسترسی ادمین (کامل)"
    if perms.get("read_only"):
        return _PERM_LABEL_MAP["read_only"]
    active = [label for key, label in _PERM_LABELS if key != "read_only" and perms.get(key)]
    return "، ".join(active) if active else _PERM_LABEL_MAP["read_only"]


class AuthUser:
    """Detached snapshot of the authenticated user (no ORM session attached).

    Handlers mutate through their own injected session, so nothing they do can
    leak into a request-scoped connection that is never closed.
    """
    def __init__(self, username: str, is_admin: bool, can_edit: bool,
                 permissions: Optional[dict] = None):
        self.username = username
        self.is_admin = is_admin
        self.permissions = _normalize_permissions(
            permissions, is_admin=is_admin, legacy_can_edit=can_edit)
        self.can_edit = bool(is_admin or can_edit or not self.permissions.get("read_only", True))
        # Set by require_session to the validated device session id (v88).
        self.session_id = None
        self.device_id = ""
        self.tab_id = ""
        self.ip_address = ""

# bcrypt on every request cost ~200 ms per API call on the server, and every
# client polls. A verified (user, hash, password) triple is remembered for a few
# minutes so repeats skip the hash; the user row is still read on each request,
# so is_admin / can_edit changes apply immediately. The password is keyed with a
# per-process random salt, never stored in clear or as a plain digest.
AUTH_CACHE_TTL = 300  # seconds
_AUTH_CACHE = {}
_AUTH_CACHE_LOCK = threading.Lock()
_AUTH_KEY = secrets.token_bytes(32)


def _password_digest(password: str) -> str:
    return hmac.new(_AUTH_KEY, password.encode("utf-8"), hashlib.sha256).hexdigest()


def _password_ok(user: User, password: str) -> bool:
    key = (user.username, user.hashed_password, _password_digest(password))
    now = time.monotonic()
    with _AUTH_CACHE_LOCK:
        expires = _AUTH_CACHE.get(key)
        if expires and expires > now:
            return True
    try:
        verified = pwd_context.verify(password, user.hashed_password)
    except ValueError:
        # passlib/bcrypt rejects passwords longer than 72 bytes: that is a
        # wrong password, never a 500.
        return False
    if not verified:
        return False
    with _AUTH_CACHE_LOCK:
        if len(_AUTH_CACHE) >= 128:
            _AUTH_CACHE.clear()
        _AUTH_CACHE[key] = now + AUTH_CACHE_TTL
    return True


# Password length rules (v62): no minimum length; at most 72 bytes
# (bcrypt's cap — passlib refuses longer ones). Rejected with a 400 before
# any hashing/verifying so the failure is never a 500.
MAX_PASSWORD_BYTES = 72


def _validate_new_password(password):
    """400 when a new password is empty or cannot be hashed."""
    if not isinstance(password, str) or not password:
        raise HTTPException(status_code=400, detail="رمز عبور الزامی است")
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise HTTPException(status_code=400, detail="رمز عبور نمی‌تواند بیش از 72 بایت باشد")


def authenticate(credentials: HTTPBasicCredentials = Depends(basic_credentials)) -> AuthUser:
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == credentials.username).first()
        if not user or not _password_ok(user, credentials.password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username or password",
                headers={"WWW-Authenticate": "Basic"},
            )
        perms = _user_permissions(user)
        effective_edit = bool(user.is_admin or not perms.get("read_only", True))
        return AuthUser(user.username, bool(user.is_admin), effective_edit, perms)
    finally:
        db.close()

# ==== App ====
app = FastAPI(title="Inventory Management API", lifespan=lifespan)

# CORS for frontend dev
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-State-Version"],
)

# The app shell (HTML, Service Worker and manifest) must never be served from
# the browser's HTTP cache. Otherwise a restart can show an older UI until the
# heuristic cache expires or the user hard-refreshes several times.
APP_SHELL_PATHS = {"/", "/index.html", "/service-worker.js", "/manifest.webmanifest"}

def _is_app_shell(path: str) -> bool:
    return path in APP_SHELL_PATHS or path.endswith(".html")

@app.middleware("http")
async def no_cache_app_shell(request: Request, call_next):
    path = request.url.path
    if _is_app_shell(path):
        # Force a full 200 instead of a 304, so a browser that still has an old
        # body cannot revalidate it back into the page.
        request.scope["headers"] = [
            (k, v) for (k, v) in request.scope["headers"]
            if k.lower() not in (b"if-none-match", b"if-modified-since")
        ]
    response = await call_next(request)
    if _is_app_shell(path):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


@app.middleware("http")
async def limit_request_body(request: Request, call_next):
    """Reject oversized request bodies before they are parsed.

    The in-handler MAX_STATE_BYTES check in set_state only runs after the
    whole body was parsed and the audit diff computed; a declared
    Content-Length over the cap is refused here instead. Requests without a
    Content-Length (chunked / streamed) are read here in a bounded way
    (A30): the stream is consumed only up to the cap + 1 byte and anything
    past the cap is refused 413, so an unbounded chunked body can never
    exhaust memory before the handler runs. The buffered bytes are handed
    back to the handler through request._body, so downstream parsing
    (request.body() / request.json()) sees exactly what was sent.
    """
    # v3.8.15: a full-backup restore is legitimately larger than the
    # state cap after a few years of purchase history (the capacity
    # proof crossed 64 MB at ~year 6). That one endpoint streams the
    # upload to a temp file and validates before touching live data,
    # so it is exempt; every other request keeps the cap.
    if request.method == "POST" and \
            request.url.path == "/api/backup/restore-full":
        # The multipart parser spools the upload through tempfile
        # before the handler runs; point it beside the database for
        # this request only (a global tempdir change would leak into
        # unrelated code).
        import tempfile as _tempfile
        previous = _tempfile.tempdir
        if _APP_TMP_DIR:
            _tempfile.tempdir = _APP_TMP_DIR
        try:
            return await call_next(request)
        finally:
            _tempfile.tempdir = previous
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > MAX_STATE_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={"detail": "حجم درخواست بیش از حد مجاز است (حداکثر 64 مگابایت)"})
        except ValueError:
            pass
        return await call_next(request)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_STATE_BYTES:
            return JSONResponse(
                status_code=413,
                content={"detail": "حجم درخواست بیش از حد مجاز است (حداکثر 64 مگابایت)"})
    # stream() consumed the receive channel; replay the buffered body so
    # the handler still reads it (body() returns _body without touching
    # the channel, and stream() yields _body too).
    request._body = bytes(body)
    return await call_next(request)

# ==== Offline licensing (v75) ====
# Enforcement lives here, in main.py: one middleware refuses every /api/*
# request except the open list when the machine is locked (trial expired
# and no valid license). The frontend lock screen is presentation only;
# the API itself is the enforcement point.
#
# Decisions (design §2.4/§2.5/§Q5):
# - Verdict: the hardware fingerprint and the license SIGNATURE verdict
#   are cached per process (keyed by code + fingerprint hash); the
#   signature/fingerprint checks do not depend on the clock, so they are
#   safe to cache. The TIME checks (issued-at, expiry) are re-applied
#   fresh on every call inside _license_verify_cached — a cached verdict
#   must never keep a short-lived code licensed past its expiry, nor
#   keep a future-issued code rejected after its time arrives (D-M1).
#   Activation invalidates the cache.
# - The licensing check is INDEPENDENT of clock_ok: the existing 423
#   clock gate is unchanged, and the trial runs even while it is closed.
# - last_seen (the clock-rollback floor) is updated in exactly ONE place:
#   the helper _license_maybe_touch_last_seen(), called from the
#   license middleware below — which runs for every /api/ request,
#   including the open ones, before the open-list check. It is throttled
#   to one write per 60 s.
# - License files (license.dat) live in the same directories as the
#   trial markers, with the file name swapped (design §2.6); the blob
#   format is the same signed blob as the trial markers. The blob's
#   hwid field is recorded for diagnostics only — the binding check is
#   verify_license()'s fingerprint tolerance rule, so a disk/motherboard
#   swap within tolerance does not orphan the file copy.

_LICENSE_REASON_FA = {
    "bad_format": "قالب کد مجوز معتبر نیست",
    "unknown_version": "نسخهٔ کد مجوز پشتیبانی نمی‌شود",
    "unknown_key": "کلید این مجوز شناخته‌شده نیست",
    "bad_signature": "امضای کد مجوز معتبر نیست",
    "expired": "این مجوز منقضی شده است",
    "wrong_machine": "این مجوز برای دستگاه دیگری صادر شده است",
    # v3.5.2: the fingerprint could not be read at all (PowerShell/WMI
    # failure on Windows) -- not "wrong machine".
    "fingerprint_unreadable": "شناسه‌های سخت‌افزاری دستگاه خوانده نشد؛ "
                             "پاورشل یا WMI را بررسی کنید و دوباره تلاش کنید",
    # v3.5.2: iat is stamped by the VENDOR's clock at issuance -- a
    # vendor clock >1h fast fails every code on a correct customer
    # machine, so the message must name both clocks, not just the
    # customer's.
    "issued_in_future": "تاریخ صدور مجوز در آینده است؛ ساعت دستگاه یا "
                        "ساعت فروشنده جلو است",
}
# The cached verdict holds ONLY the clock-independent part of the
# verification (format, version, key, signature, fingerprint). The
# time checks (issued-at, expiry) are re-applied fresh per request in
# _license_verify_cached, so the cache key needs no time component.
_LICENSE_VERDICT_CACHE = {"code": None, "fp_hash": None,
                          "ok": False, "payload": None, "reason": "ok"}
_LICENSE_VERDICT_LOCK = threading.Lock()
# Far-future "now" used ONLY to obtain the clock-independent verdict
# from verify_license(): with check_expiry=False and a now no real code
# can outrun, the issued-at check always passes and expiry is skipped,
# leaving exactly the timeless checks (format/version/key/signature/
# fingerprint). datetime(9999, 1, 1) + 1h (the issued-at grace) cannot
# overflow, unlike datetime.max.
_LICENSE_FAR_FUTURE = datetime(9999, 1, 1)
_LICENSE_LAST_SEEN_MONO = 0.0
_LICENSE_LAST_SEEN_LOCK = threading.Lock()


def _license_reset_caches():
    """Test seam: drop the cached verdict and the last-seen throttle."""
    global _LICENSE_LAST_SEEN_MONO
    with _LICENSE_VERDICT_LOCK:
        _LICENSE_VERDICT_CACHE.update({"code": None, "fp_hash": None,
                                       "ok": False, "payload": None,
                                       "reason": "ok"})
    with _LICENSE_LAST_SEEN_LOCK:
        _LICENSE_LAST_SEEN_MONO = 0.0


def _license_fingerprint():
    try:
        return licensing.collect_fingerprint() or {}
    except Exception:
        return {}


def _license_effective_now(db):
    try:
        now = licensing.effective_now(db)
        if isinstance(now, datetime):
            return now
    except Exception:
        pass
    return datetime.utcnow()


def _license_verify_cached(code, fp, now, check_expiry=True):
    """Verify a license code with a cached signature verdict.

    Only the clock-independent part (format, version, key, signature,
    fingerprint) is cached, keyed by (code, fingerprint hash). The
    issued-at and expiry checks are re-applied FRESH against `now` on
    every call (D-M1): the verdict of verify_license() itself depends on
    `now`, so caching its whole result kept a 60-second file-only code
    licensed minutes past its expiry (the DB row held no license, so
    only the file-fallback call ran) and kept a future-issued code
    rejected after its time arrived. check_expiry=False still applies
    the issued-at check (v82 stacking: the caller applies its own
    expiry rule from stacked_expires_at), exactly like verify_license.
    """
    try:
        fp_hash = licensing.hwid_short(fp) if fp else ""
    except Exception:
        fp_hash = ""
    with _LICENSE_VERDICT_LOCK:
        cached = dict(_LICENSE_VERDICT_CACHE)
        if cached["code"] == code and cached["fp_hash"] == fp_hash:
            sig_ok, payload, sig_reason = (cached["ok"], cached["payload"],
                                           cached["reason"])
        else:
            sig_ok = payload = sig_reason = None
    if sig_ok is None:
        sig_ok, payload, sig_reason = licensing.verify_license(
            code, fp, _LICENSE_FAR_FUTURE, check_expiry=False)
        with _LICENSE_VERDICT_LOCK:
            _LICENSE_VERDICT_CACHE.update({"code": code, "fp_hash": fp_hash,
                                           "ok": sig_ok, "payload": payload,
                                           "reason": sig_reason})
    if not sig_ok:
        return sig_ok, payload, sig_reason
    # Fresh time checks, per request — never from the cache.
    if payload is not None:
        iat = _license_as_dt(payload.get("iat"))
        if iat is not None and iat > now + timedelta(hours=1):
            return False, payload, "issued_in_future"
        if check_expiry and payload.get("exp") is not None:
            exp_dt = _license_as_dt(payload.get("exp"))
            if exp_dt is None:
                return False, None, "bad_format"
            if now >= exp_dt:
                return False, payload, "expired"
    return True, payload, "ok"


def _license_invalidate_cache():
    with _LICENSE_VERDICT_LOCK:
        _LICENSE_VERDICT_CACHE.update({"code": None, "fp_hash": None,
                                       "ok": False, "payload": None,
                                       "reason": "ok"})


def _license_b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _license_b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _license_file_paths():
    """license.dat locations: the trial-marker directories, file name
    swapped (design §2.6). Registry markers have no license file."""
    paths = []
    try:
        for _kind, _path in licensing.marker_locations():
            if str(_path).lower().endswith("trial.dat"):
                paths.append(_path[:-len("trial.dat")] + "license.dat")
    except Exception:
        pass
    if not paths:
        # Fallback if the module reports no file locations (never
        # expected): the same platform directories, computed here.
        if os.name == "nt":
            bases = [os.environ.get("ProgramData", r"C:\ProgramData"),
                     os.environ.get("APPDATA", "")]
        else:
            bases = [os.path.expanduser("~/.config"),
                     "/var/lib",
                     os.path.expanduser("~/.local/share")]
        for base in bases:
            if base:
                paths.append(os.path.join(base, "InventoryProject"
                                          if os.name == "nt"
                                          else "inventory-project",
                                          "license.dat"))
    return paths


def _license_system_profile_paths():
    """license.dat copy in the SYSTEM-profile AppData (Windows only).

    When the server runs as SYSTEM (auto-start task), the license file
    lands in ProgramData AND in the SYSTEM profile's AppData — the
    current process's %APPDATA% never points there, so
    _license_file_paths() cannot see it. A revoke issued from a
    user-context process must delete this copy too, or _license_readopt
    writes it back into the DB at the next boot and silently undoes the
    revocation (D-M5). Resolved explicitly from %SystemRoot% (no
    %APPDATA% involved); [] on non-Windows and when %SystemRoot% is
    unavailable.
    """
    if os.name != "nt":
        return []
    root = os.environ.get("SystemRoot", r"C:\Windows") or r"C:\Windows"
    return [os.path.join(root, "System32", "config", "systemprofile",
                         "AppData", "Roaming", "InventoryProject",
                         "license.dat")]


def _license_blob_encode(code):
    body = {"v": 1, "code": code,
            "hwid": licensing.hwid_short(_license_fingerprint()),
            "t": server_now().strftime("%Y-%m-%dT%H:%M:%SZ")}
    raw = licensing.canonical_json(body)
    sig = hmac.new(licensing.MARKER_HMAC_KEY, raw, hashlib.sha256).digest()
    return _license_b64url(raw) + "." + _license_b64url(sig)


def _license_blob_decode(blob):
    """Return the license code from a license.dat blob, or None.

    The HMAC must check out; the hwid inside the blob is NOT exact-matched
    (see the block comment above — verify_license applies the tolerance
    rule to the code itself).
    """
    try:
        raw_b64, sig_b64 = blob.strip().split(".", 1)
        raw = _license_b64url_decode(raw_b64)
        sig = _license_b64url_decode(sig_b64)
    except Exception:
        return None
    expect = hmac.new(licensing.MARKER_HMAC_KEY, raw, hashlib.sha256).digest()
    if not hmac.compare_digest(expect, sig):
        return None
    try:
        body = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(body, dict) or body.get("v") != 1:
        return None
    code = body.get("code")
    return code if isinstance(code, str) and code.strip() else None


def _license_read_file_codes():
    codes = []
    for path in _license_file_paths():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                blob = fh.read()
        except Exception:
            continue
        code = _license_blob_decode(blob)
        if code:
            codes.append(code)
    return codes


def _license_write_files(code):
    """Best-effort: store the license in both license.dat files."""
    blob = _license_blob_encode(code)
    for path in _license_file_paths():
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(blob)
        except Exception:
            pass


def _license_effective_expiry(payload, stacked_expires_at):
    """Effective expiry of a verified license payload: the DB-stacked
    expiry when set, else the code payload's own exp. None = perpetual."""
    stacked = _license_as_dt(stacked_expires_at)
    if stacked is not None:
        return stacked
    return _license_as_dt(payload.get("exp")) if payload else None


def _license_db_license(db, fp, now):
    """(code, payload, stacked_expires_at) from the DB row if it is in
    effect now, else (None, None, None).

    Signature + fingerprint are verified WITHOUT the code's own expiry
    check (v82 stacking): the effective expiry is stacked_expires_at
    when set, else the payload's exp. A set-but-past stacked expiry, or
    a payload exp already passed with no stacked value, means the
    license is no longer in effect. The license.dat file copies have no
    stacking, so the file fallback keeps the NORMAL expiry check."""
    try:
        row = db.query(LicenseState).filter_by(id=1).first()
    except Exception:
        return None, None, None
    code = (row.license_code or "").strip() if row else ""
    if not code:
        return None, None, None
    ok, payload, _reason = _license_verify_cached(code, fp, now,
                                                  check_expiry=False)
    if not ok or payload is None:
        return None, None, None
    stacked = _license_as_dt(getattr(row, "stacked_expires_at", None))
    effective = _license_effective_expiry(payload, stacked)
    if effective is not None and now >= effective:
        return None, None, None
    return code, payload, stacked


def _license_as_dt(value):
    """A datetime, or an ISO string parsed to one, or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        s = str(value).strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        moment = datetime.fromisoformat(s)
        if moment.tzinfo is not None:
            moment = (moment - moment.utcoffset()).replace(tzinfo=None)
        return moment
    except ValueError:
        return None


def _license_trial_state(db, now):
    """Trial state merged across markers + the DB row (earliest wins)."""
    try:
        trial = licensing.get_trial_state(now) or {}
    except Exception:
        trial = {}
    start = _license_as_dt(trial.get("started_at"))
    try:
        row = db.query(LicenseState).filter_by(id=1).first()
        db_start = row.trial_started_at if row is not None else None
    except Exception:
        db_start = None
    if db_start is not None and (start is None or db_start < start):
        start = db_start
        ends = start + timedelta(seconds=licensing.TRIAL_SECONDS)
        if now < start:
            remaining = licensing.TRIAL_SECONDS
        else:
            remaining = int((ends - now).total_seconds())
        remaining = max(0, min(licensing.TRIAL_SECONDS, remaining))
        return {"status": "active" if remaining > 0 else "expired",
                "started_at": start, "ends_at": ends,
                "remaining_seconds": remaining}
    return {"status": trial.get("status") or "none",
            "started_at": start,
            "ends_at": _license_as_dt(trial.get("ends_at")),
            "remaining_seconds": int(trial.get("remaining_seconds") or 0)}


def _license_status_payload(db=None):
    """Full license status dict (also the 402 body payload)."""
    close = False
    if db is None:
        db = SessionLocal()
        close = True
    try:
        now = _license_effective_now(db)
        fp = _license_fingerprint()
        lic_code, lic_payload, lic_stacked = _license_db_license(db, fp, now)
        from_db = lic_payload is not None
        if lic_payload is None:
            # A DB restore must not un-license a paying customer: the
            # file copies are the fallback for the verdict too. File
            # codes have no stacking, so they keep the NORMAL expiry
            # check (their own exp governs; stacked extra time lives
            # only in the DB and is lost on DB loss/restore).
            for fcode in _license_read_file_codes():
                ok, fpayload, _reason = _license_verify_cached(fcode, fp, now)
                if ok:
                    lic_payload = fpayload
                    lic_code = fcode
                    break
        trial = _license_trial_state(db, now)
        licensed = lic_payload is not None
        trial_active = (not licensed) and trial["status"] == "active"
        license_info = None
        if lic_payload is not None:
            effective = _license_effective_expiry(lic_payload, lic_stacked)
            iat_dt = _license_as_dt(lic_payload.get("iat"))
            activated_at = None
            if from_db:
                try:
                    lic_row = db.query(LicenseState).filter_by(id=1).first()
                    activated_at = lic_row.activated_at if lic_row else None
                except Exception:
                    activated_at = None
            license_info = {
                # v85 (5): the displayed type is derived from the EFFECTIVE
                # expiry, not the raw label stored in the code -- old codes
                # issued with a "perpetual" label and a real exp (the
                # generator bug) display as time-limited without re-issue.
                # Perpetual iff there is no effective expiry.
                "type": "perpetual" if effective is None else "time-limited",
                # EFFECTIVE expiry: stacked when set, else the code's exp.
                "expires_at": effective.isoformat() + "Z" if effective else None,
                "licensee": lic_payload.get("name"),
                "key_id": lic_payload.get("kid"),
                "iat": iat_dt.isoformat() + "Z" if iat_dt else None,
                "activated_at": activated_at.isoformat() + "Z"
                    if isinstance(activated_at, datetime) else None,
                # 'stacked' means extra time was actually accumulated:
                # the effective expiry runs past the stored code's own
                # exp. A fresh activation stores stacked_expires_at ==
                # exp, which is NOT stacked.
                "stacked": bool(effective is not None
                               and _license_as_dt(lic_payload.get("exp")) is not None
                               and effective > _license_as_dt(lic_payload.get("exp"))),
            }
        return {
            "licensed": licensed,
            "trial_active": trial_active,
            "trial_remaining_seconds": trial["remaining_seconds"] if trial_active else 0,
            "trial_started_at": trial["started_at"].isoformat() + "Z" if trial["started_at"] else None,
            "trial_ends_at": trial["ends_at"].isoformat() + "Z" if trial["ends_at"] else None,
            "hwid": fp,
            "hwid_short": licensing.hwid_short(fp) if fp else "",
            # v3.5.2: how many fingerprint components were actually
            # collected (support can see a thin/unreadable fingerprint
            # without an activation attempt).
            "fingerprint_components": len(licensing._counted(fp)),
            "license": license_info,
            "clock_ok": _is_clock_ok(db),
            "server_time_iso": server_now().isoformat() + "Z",
            "app_version": _local_version_info().get("version", "0.0.0"),
        }
    finally:
        if close:
            db.close()


def _license_status_fallback():
    """Best-effort status payload when the DB cannot be read at all.

    Used only for the fail-closed 402: the machine is treated as locked.
    """
    try:
        fp = _license_fingerprint()
    except Exception:
        fp = {}
    try:
        version = _local_version_info().get("version", "0.0.0")
    except Exception:
        version = "0.0.0"
    return {
        "licensed": False,
        "trial_active": False,
        "trial_remaining_seconds": 0,
        "trial_started_at": None,
        "trial_ends_at": None,
        "hwid": fp,
        "hwid_short": licensing.hwid_short(fp) if fp else "",
        "fingerprint_components": len(licensing._counted(fp)),
        "license": None,
        "clock_ok": False,
        "server_time_iso": datetime.utcnow().isoformat() + "Z",
        "app_version": version,
    }


def _license_maybe_touch_last_seen(db, now):
    """Throttled (1 write/60 s) last-seen update — the single place that
    advances the clock-rollback floor (markers + DB row). Never raises."""
    global _LICENSE_LAST_SEEN_MONO
    now_mono = time.monotonic()
    with _LICENSE_LAST_SEEN_LOCK:
        if now_mono - _LICENSE_LAST_SEEN_MONO < 60:
            return
        _LICENSE_LAST_SEEN_MONO = now_mono
    try:
        licensing.update_last_seen(now)
    except Exception:
        pass
    try:
        row = db.query(LicenseState).filter_by(id=1).first()
        if row is not None:
            row.trial_last_seen = now
            db.commit()
    except Exception:
        db.rollback()


def _license_readopt(db):
    """Startup: adopt a valid license from the DB or the file copies.

    DB wins on disagreement and the files are re-written from it; a
    file copy re-adopts the license into the DB when the row is lost
    (e.g. the customer restored an old DB backup). Returns the payload
    or None.
    """
    now = _license_effective_now(db)
    fp = _license_fingerprint()
    db_code, db_payload, _db_stacked = _license_db_license(db, fp, now)
    file_codes = _license_read_file_codes()
    if db_payload is not None:
        if db_code not in file_codes:
            _license_write_files(db_code)
        return db_payload
    for fcode in file_codes:
        ok, payload, _reason = _license_verify_cached(fcode, fp, now)
        if ok:
            try:
                row = db.query(LicenseState).filter_by(id=1).first()
                if row is None:
                    row = LicenseState(id=1)
                    db.add(row)
                row.license_code = fcode
                row.payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
                row.activated_at = now
                row.activated_by = SERVER_ACTOR
                row.hwid_hash = licensing.hwid_short(fp)
                # A file copy carries no stacking: its own exp governs,
                # so any stacked value left over from a previous (now
                # expired) DB license must not survive the adoption.
                row.stacked_expires_at = None
                db.commit()
            except Exception:
                db.rollback()
            return payload
    return None


def _license_start_trial(db):
    """First run: record trial start = effective now in all four
    locations (markers + DB row). Returns True when a trial was started."""
    now = _license_effective_now(db)
    try:
        markers = licensing.read_trial_markers()
    except Exception:
        markers = []
    try:
        row = db.query(LicenseState).filter_by(id=1).first()
        has_db_start = bool(row is not None and row.trial_started_at is not None)
    except Exception:
        row = None
        has_db_start = False
    if markers or has_db_start:
        return False
    try:
        licensing.write_trial_marker(now, now)
    except Exception:
        pass
    try:
        if row is None:
            row = LicenseState(id=1)
            db.add(row)
        row.trial_started_at = now
        row.trial_last_seen = now
        db.commit()
    except Exception:
        db.rollback()
    try:
        log_action(db, SERVER_ACTOR, "license_trial_start",
                   details="دورهٔ آزمایشی 24 ساعته آغاز شد")
    except Exception:
        pass
    print(f"[license] trial started at {now.isoformat()}Z")
    return True


# Endpoints that stay open when locked (design §2.4): the lock screen
# needs status + HWID before login; login/session lifecycle must keep
# working so a locked machine can log in and activate; GET /api/time is
# read-only clock state; /api/update/* delivers code, not data, and
# blocking it would strand a locked customer with no path back.
_LICENSE_OPEN = {
    ("GET", "/api/license/status"),
    ("POST", "/api/license/activate"),
    ("POST", "/api/license/revoke"),
    ("POST", "/api/login"),
    ("POST", "/api/session/heartbeat"),
    ("DELETE", "/api/session"),
    ("POST", "/api/session/bye"),
    ("GET", "/api/time"),
    ("GET", "/api/health"),
}


@app.middleware("http")
async def license_middleware(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)
    open_path = ((request.method, path) in _LICENSE_OPEN
                 or path.startswith("/api/update/"))
    # v3.8.20 maintenance gate: while a restore holds exclusive
    # maintenance, every mutating /api call except the owner's own
    # (same username + edit token) and session/lock lifecycle is
    # refused 423 — including the lock-free writers (request create,
    # approvals, users, images) that the old edit lock never covered.
    # Reads stay open. The Basic username is parsed only to compare
    # with the maintenance owner; real auth still happens downstream.
    _maint_exempt = (
        request.method in ("GET", "HEAD", "OPTIONS")
        or (request.method, path) in _LICENSE_OPEN
        or path.startswith("/api/lock/")
        or path == "/api/maintenance"
        or path.startswith("/api/license/")
        or path.startswith("/api/update/"))
    _basic_user = ""
    _auth = request.headers.get("authorization") or ""
    if _auth.lower().startswith("basic "):
        try:
            _basic_user = b64decode(_auth[6:]).decode(
                "utf-8", "replace").split(":", 1)[0]
        except Exception:
            _basic_user = ""
    _edit_token = request.headers.get("x-edit-token") or ""
    def _gate():
        # v3.8.11: synchronous DB work must not run on the event loop.
        # It blocked every other request (including flushing responses
        # whose handlers held pool connections) and, with the old pool
        # size, wedged the server under concurrent image loads.
        with SessionLocal() as db:
            now = _license_effective_now(db)
            # last_seen floor: every /api/ request, throttled, one place.
            _license_maybe_touch_last_seen(db, now)
            maint_blocked = False
            if not _maint_exempt:
                row = _maintenance_lock_row(db)
                if row and not (row.user == _basic_user
                                and _edit_token
                                and row.token == _edit_token):
                    maint_blocked = True
            return (None if open_path else _license_status_payload(db),
                    maint_blocked)
    try:
        status, maint_blocked = await run_in_threadpool(_gate)
    except DBAPIError as exc:
        # A33: a database failure is NOT a missing license. Returning 402
        # here hid e.g. "database is locked" behind "license_required";
        # report 500 so the real failure is visible (and diagnosable).
        # The technical detail goes to the server log only.
        print(f"[license] license check failed: database error "
              f"(technical detail, server log only): {exc!r}")
        return JSONResponse(
            status_code=500,
            content={"detail": "license_check_unavailable"})
    except Exception:
        # Could not determine the license state: fail closed.
        return JSONResponse(
            status_code=402,
            content={"detail": "license_required",
                     "license_status": _license_status_fallback()})
    # The downstream handler runs OUTSIDE the try above: its own errors
    # must never be re-labelled as a license failure either.
    if open_path:
        return await call_next(request)
    if maint_blocked:
        return JSONResponse(
            status_code=423,
            content={"detail": "بازیابی پشتیبان در حال انجام است؛ چند لحظه دیگر دوباره تلاش کنید"})
    if status["licensed"] or status["trial_active"]:
        return await call_next(request)
    return JSONResponse(
        status_code=402,
        content={"detail": "license_required", "license_status": status})


# Rate limits for the public license endpoints (same shape as the
# /api/session/bye limiter: per-IP sliding window).
_LICENSE_STATUS_RATE = {"window": 60, "max": 60}
_LICENSE_STATUS_CALLS = {}
_LICENSE_ACTIVATE_RATE = {"window": 60, "max": 10}
_LICENSE_ACTIVATE_CALLS = {}
_LICENSE_REVOKE_RATE = {"window": 60, "max": 10}
_LICENSE_REVOKE_CALLS = {}
_LICENSE_RATE_LOCK = threading.Lock()


def _license_rate_limited(calls, limit, client_ip):
    now = time.monotonic()
    with _LICENSE_RATE_LOCK:
        recent = [t for t in calls.get(client_ip, []) if now - t < limit["window"]]
        if len(recent) >= limit["max"]:
            calls[client_ip] = recent
            return True
        recent.append(now)
        calls[client_ip] = recent
        return False

# ==== Seed (called at startup) ====
def seed_data(db: Session):
    # admin user
    admin = db.query(User).filter(User.username == "admin").first()
    if not admin:
        hashed = pwd_context.hash("admin123")
        admin_user = User(username="admin", hashed_password=hashed, is_admin=True)
        db.add(admin_user)
    # initial state if not exists
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        # seed from original seed function (simplified)
        # We'll instead use empty state; frontend will work with empty.
        initial_state = {
            "tree": [],
            "palGroups": [],
            "pallets": [],
            "parts": [],
            "logs": [],
            "projects": [],
            "prjItems": [],
            "reservations": [],
            "batches": [],
            # v88 A1: PUT /api/state requires every collection, so the seed
            # must already carry all of them — a fresh install's first
            # GET → PUT round-trip would otherwise be rejected as incomplete.
            "prjGroups": [],
            "aggOrders": []
        }
        state = AppState(id=1, data=json.dumps(initial_state))
        db.add(state)
    # Item 11: «بردهای مونتاژ شده» category in every database (empty;
    # the seeded flag means deleting it is respected). Example board
    # items are NOT seeded here: the app never creates demo records in
    # a real database — boards live in the demo/test database instead.
    if state:
        try:
            _data = json.loads(state.data or "{}")
        except (TypeError, ValueError):
            _data = {}
        if isinstance(_data, dict) and not _data.get("boardsCategorySeeded"):
            _tree = _data.get("tree") if isinstance(_data.get("tree"), list) else []
            _parts = _data.get("parts") if isinstance(_data.get("parts"), list) else []
            _cat = next((n for n in _tree if isinstance(n, dict)
                         and str(n.get("name") or "").strip() == "بردهای مونتاژ شده"),
                        None)
            if _cat is None:
                _cat = {"id": "cat-assembled-boards",
                        "name": "بردهای مونتاژ شده", "parentId": None}
                _tree.append(_cat)
            _data["tree"] = _tree
            _data["parts"] = _parts
            _data["boardsCategorySeeded"] = True
            state.data = json.dumps(_data, ensure_ascii=False)
    # Backfill: accounts created before the created_at column existed get
    # today's date, so the settings page always has something to show.
    db.query(User).filter(User.created_at == None).update(
        {User.created_at: datetime.utcnow()}, synchronize_session=False)
    db.commit()

# ==== Helper ====
def _trim_list_tail(items, keep):
    """Keep only the newest `keep` entries of a push-only list (in place)."""
    if isinstance(items, list) and len(items) > keep:
        del items[:len(items) - keep]
    return items


def trim_state_payload(payload: dict) -> dict:
    """Enforce bounds on push-only lists inside a state payload (in place).

    Runs on the server so already-stored data and old clients stay bounded too.
    """
    if not isinstance(payload, dict):
        return payload
    batches = payload.get("batches")
    if isinstance(batches, list):
        for b in batches:
            if isinstance(b, dict):
                _trim_list_tail(b.get("logs"), BATCH_LOGS_CAP)
    return payload


def prune_history(db: Session, keep: int = HISTORY_KEEP):
    """No-op since v3.7.0: audit history is retained without a cap.

    Kept as a function because callers invoke it after commits; indexed
    pagination keeps reads fast at any row count.
    """
    return None


def log_action(db: Session, username: str, action_type: str, item_id: Optional[int] = None, details: str = ""):
    log = Log(user=username, action_type=action_type, item_id=item_id, details=details)
    db.add(log)
    db.commit()
    prune_history(db)


# ==== User-activity trail ====
# Rows in `history` are read by people, so every detail written here is a
# Persian sentence with Latin digits (3.6.0) — the same shape the UI shows.


def _fa(value) -> str:
    """Identity since 3.6.0: all displayed numbers are Latin digits.

    Kept (same name/call sites) so the audit/licence/backup strings
    that used to Persian-ise their numbers need no other change.
    Input parsing is untouched: Persian digits in stored data are
    still normalised to Latin where they are read."""
    return str(value)


# Who a row belongs to when no person did it (boot, shutdown, port change).
SERVER_ACTOR = "server"

# The audit tab reports exactly these families: sign-ins, edit-mode switches,
# admin actions and server lifecycle. Warehouse edits (part_edit, project_add,
# state_update, ...) are recorded in «رویدادهای انبار» and must never leak in
# here — not even from an older backup file. Licence rows and rows written
# before groups existed have their own groups so nothing in the trail is
# invisible in the paged view: "legacy" is the catch-all for old types
# (test_clock, and user_update / history_restored, which are also in "admin").
HISTORY_GROUPS = {
    "session": ("login", "logout", "lock_acquire", "lock_release", "lock_expired"),
    "admin": ("user_create", "user_update", "user_permission", "user_password",
              "user_delete", "password_change", "backup_download", "backup_restore",
              "server_time", "history_restored"),
    "server": ("server_start", "server_stop", "server_port"),
    "license": ("license_trial_start", "license_activate", "license_revoke"),
    "legacy": ("test_clock", "user_update", "history_restored"),
}
ACTIVITY_TYPES = tuple(name for names in HISTORY_GROUPS.values() for name in names)


def _history_scope(db: Session, group: str):
    """Base query for GET /api/history: always bounded to real user activity."""
    query = db.query(Log)
    if group in HISTORY_GROUPS:
        return query.filter(Log.action_type.in_(HISTORY_GROUPS[group]))
    return query.filter(Log.action_type.in_(ACTIVITY_TYPES))


def _runtime_port() -> int:
    """The port uvicorn was actually started with (port.txt only as fallback)."""
    try:
        argv = sys.argv
        for i, arg in enumerate(argv):
            if arg == "--port" and i + 1 < len(argv):
                return int(argv[i + 1])
            if arg.startswith("--port="):
                return int(arg.split("=", 1)[1])
    except (TypeError, ValueError):
        pass
    return PORT

# ==== Server clock storage & internet sync ====
class ServerTime(Base):
    __tablename__ = "server_time"
    id = Column(Integer, primary_key=True, index=True, default=1)
    offset_seconds = Column(Float, default=0.0, nullable=False)
    source = Column(String, default="system", nullable=False)  # system|manual|<provider host>
    synced_at = Column(DateTime, nullable=True)  # last successful sync/set
    last_error = Column(Text, default="", nullable=False)
    provider = Column(String, default="ntp.time.ir")  # preferred time provider (user-chosen)
    # Time source mode: "internet" = NTP/HTTP auto + 3h periodic;
    # "admin-pc" = clock browser sends (see /api/time action=admin-pc).
    clock_source = Column(String, default="internet", nullable=False)
    # False after a failed startup sync: no data-changing request is accepted
    # until the admin confirms the clock (internet re-sync or manual set).
    clock_ok = Column(Boolean, default=True, nullable=False)

def _load_time_offset(db: Session):
    row = db.query(ServerTime).filter_by(id=1).first()
    if row:
        _TIME_OFFSET["seconds"] = float(row.offset_seconds or 0.0)
    return row

def _save_time_state(db: Session, offset: float, source: str, error: str = ""):
    row = db.query(ServerTime).filter_by(id=1).first()
    if not row:
        row = ServerTime(id=1)
        db.add(row)
    row.offset_seconds = float(offset)
    row.source = source
    # Stamp with the taken time itself (new offset applied), not the raw
    # system clock, so "last set" matches what every log row uses.
    _TIME_OFFSET["seconds"] = float(offset)
    row.synced_at = server_now()
    row.last_error = error or ""
    row.clock_ok = True  # a confirmed clock re-opens the write gate
    db.commit()
    return row

CLOCK_GATE_MESSAGE = ("ساعت سرور هنوز تنظیم نشده است؛ تا ادمین در تب تنظیمات "
                      "ساعت و تاریخ درست را ثبت نکند، هیچ تغییری ذخیره نمی‌شود")

def _is_clock_ok(db: Session) -> bool:
    row = db.query(ServerTime).filter_by(id=1).first()
    if row is None:
        return True  # nothing recorded yet (dev/test); lifespan decides
    return bool(getattr(row, "clock_ok", True))

def require_clock_ok(db: Session):
    """Block every data-changing request while the clock is unconfirmed."""
    if not _is_clock_ok(db):
        raise HTTPException(status_code=423, detail=CLOCK_GATE_MESSAGE)

NTP_EPOCH_OFFSET = 2208988800  # seconds between 1900-01-01 (NTP) and 1970-01-01 (Unix)

def fetch_ntp_utc(host: str, timeout: int = NTP_FETCH_TIMEOUT, port: int = 123) -> datetime:
    """Current UTC from an NTP server using only the standard library.

    Sends one client packet and reads the server's transmit timestamp.
    Seconds precision is plenty for a wall clock; any failure (blocked UDP,
    down server, short reply) raises so the caller can try the next source.
    """
    packet = bytearray(48)
    packet[0] = 0x1B  # NTP client request
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (host, port))
        data, _ = sock.recvfrom(48)
    finally:
        sock.close()
    if len(data) < 48:
        raise RuntimeError(f"پاسخ ناقص از {host}")
    (tx_secs,) = struct.unpack_from("!I", data, 40)
    return datetime(1970, 1, 1) + timedelta(seconds=tx_secs - NTP_EPOCH_OFFSET)

def fetch_http_utc(url: str, timeout: int = TIME_FETCH_TIMEOUT) -> datetime:
    """Current UTC from a public time API (Tehran wall clock minus 3:30)."""
    req = urllib.request.Request(url, headers={"User-Agent": "inventory-app/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    stamp = str(payload.get("dateTime") or "")
    # Seconds precision is plenty; fractional digits vary by endpoint.
    moment = datetime.strptime(stamp.split(".")[0], "%Y-%m-%dT%H:%M:%S")
    return moment - TEHRAN_OFFSET

def fetch_internet_utc(timeout: int = TIME_FETCH_TIMEOUT, prefer: Optional[str] = None):
    """Current UTC plus the provider name that answered.

    Tries the preferred provider first, then the other one, each with a
    short timeout so an offline machine fails fast instead of hanging.
    Raises the last error when every source fails.
    """
    order = []
    if prefer in TIME_PROVIDERS:
        order.append(prefer)
    order += [p for p in TIME_PROVIDERS if p not in order]
    last_exc: Optional[Exception] = None
    for p in order:
        if p == "ntp.time.ir":
            try:
                return fetch_ntp_utc(NTP_HOSTS[0], NTP_FETCH_TIMEOUT), p
            except Exception as exc:
                last_exc = exc
        else:
            for url in TIME_HTTP_SOURCES:
                try:
                    return fetch_http_utc(url, timeout), p
                except Exception as exc:
                    last_exc = exc
    print(f"[time] all time sources failed (technical detail, server log only): {last_exc!r}")
    raise RuntimeError("دسترسی به سرویس ساعت ممکن نشد")

def _friendly_time_error(exc: Exception) -> str:
    """One readable Persian sentence for a failed internet time sync.

    The raw exception (urlopen error [SSL: ...], timeouts, DNS failures) is
    technical noise for the user; the settings tab must show a clear message
    instead. The technical detail is printed to the server log only.
    """
    msg = str(exc)
    if "نامعتبر" in msg:
        return msg  # already a clear Persian message (invalid provider reply)
    return "دسترسی به سرویس ساعت اینترنتی ممکن نشد؛ اتصال اینترنت را بررسی کنید و دوباره تلاش کنید"


def sync_time_from_internet(db: Session, timeout: int = TIME_FETCH_TIMEOUT,
                            prefer: Optional[str] = None, mark_unconfirmed: bool = False):
    """Sync the server offset from the internet; never raises.

    Returns (ok, message). On failure the previous offset stays in effect and
    the reason is stored so the settings tab can display it. When
    mark_unconfirmed is true (server startup), the failure also closes the
    write gate: no data-changing request is accepted until the admin sets the
    clock. A failed manual re-sync from the settings tab leaves a previously
    confirmed gate untouched.
    """
    try:
        internet_utc, provider = fetch_internet_utc(timeout, prefer)
        offset = (internet_utc - datetime.utcnow()).total_seconds()
        if abs(offset) > CLOCK_SYNC_MAX_OFFSET_SECONDS:
            raise RuntimeError("پاسخ سرویس ساعت نامعتبر بود")
        if abs(offset) > CLOCK_SYNC_WARN_OFFSET_SECONDS:
            print(f"[time] warning: accepted a large clock offset of "
                  f"{offset:.0f} seconds (>1 day) from {provider}")
        _save_time_state(db, offset, provider)
        return True, "ساعت سرور از اینترنت به‌روز شد"
    except Exception as exc:
        # Never store or return the raw exception text: the user sees one
        # readable sentence; the technical detail stays in the server log.
        print(f"[time] sync failed (technical detail, server log only): {exc!r}")
        msg = _friendly_time_error(exc)
        row = db.query(ServerTime).filter_by(id=1).first()
        if not row:
            row = ServerTime(id=1, offset_seconds=_TIME_OFFSET["seconds"], source="system")
            db.add(row)
        row.last_error = msg
        if mark_unconfirmed:
            row.clock_ok = False
        db.commit()
        return False, msg

def _get_saved_provider(db: Session) -> str:
    row = db.query(ServerTime).filter_by(id=1).first()
    if row and (row.provider or "") in TIME_PROVIDERS:
        return row.provider
    return TIME_PROVIDER_DEFAULT

def _save_provider(db: Session, provider: str):
    row = db.query(ServerTime).filter_by(id=1).first()
    if not row:
        row = ServerTime(id=1)
        db.add(row)
    row.provider = provider
    db.commit()

def set_manual_time(db: Session, tehran_local: str):
    """Set the server offset from a Tehran wall-clock string (admin action)."""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$", (tehran_local or "").strip())
    if not m:
        raise HTTPException(status_code=400, detail="قالب تاریخ معتبر نیست")
    y, mo, d, h, mi = map(int, m.groups())
    if not (2000 <= y <= 2100):
        raise HTTPException(status_code=400, detail="سال باید بین 2000 تا 2100 باشد")
    try:
        moment = datetime(y, mo, d, h, mi)
    except ValueError:
        raise HTTPException(status_code=400, detail="تاریخ معتبر نیست")
    offset = ((moment - TEHRAN_OFFSET) - datetime.utcnow()).total_seconds()
    _save_time_state(db, offset, "manual")
    return True, "ساعت سرور به صورت دستی تنظیم شد"

# ---- Periodic auto re-sync (every AUTO_SYNC_INTERVAL) ----
def _auto_sync_loop():
    """Background thread: re-sync the clock from the internet every 3 hours.

    Skips silently when the admin chose "use my PC clock" (clock_source ==
    "admin-pc") — the browser then owns the clock. A failed attempt keeps
    the previous offset and never closes the write gate.
    """
    while not _AUTO_SYNC_STOP.is_set():
        _AUTO_SYNC_STOP.wait(AUTO_SYNC_INTERVAL)
        if _AUTO_SYNC_STOP.is_set():
            break
        try:
            with SessionLocal() as db:
                row = db.query(ServerTime).filter_by(id=1).first()
                if row and (row.clock_source or "internet") == "admin-pc":
                    continue
                prefer = _get_saved_provider(db)
                sync_time_from_internet(db, prefer=prefer, mark_unconfirmed=False)
        except Exception:
            pass

# ---- Admin-PC clock (browser sends its own wall clock) ----
def _get_clock_source(db: Session) -> str:
    row = db.query(ServerTime).filter_by(id=1).first()
    return (row.clock_source or "internet") if row else "internet"

def _save_clock_source(db: Session, source: str):
    row = db.query(ServerTime).filter_by(id=1).first()
    if not row:
        row = ServerTime(id=1)
        db.add(row)
    row.clock_source = source
    db.commit()

def set_admin_pc_time(db: Session, iso_utc: str):
    """Set the server offset from the admin browser's wall clock (UTC ISO).

    The browser converts its local Gregorian time to UTC and sends it; the
    server only stores the difference, so every log keeps using server_now().
    """
    s = (iso_utc or "").strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(s)
    except ValueError:
        raise HTTPException(status_code=400, detail="قالب ساعت ارسالی معتبر نیست")
    if moment.tzinfo is not None:
        moment = (moment - moment.utcoffset()).replace(tzinfo=None)
    if not (2000 <= moment.year <= 2100):
        raise HTTPException(status_code=400, detail="سال ساعت ارسالی نامعتبر است")
    offset = (moment - datetime.utcnow()).total_seconds()
    if abs(offset) > CLOCK_SYNC_MAX_OFFSET_SECONDS:
        raise HTTPException(status_code=400, detail="اختلاف ساعت ارسالی نامعتبر است")
    if abs(offset) > CLOCK_SYNC_WARN_OFFSET_SECONDS:
        print(f"[time] warning: accepted a large admin-pc clock offset of "
              f"{offset:.0f} seconds (>1 day)")
    _save_time_state(db, offset, "admin-pc")
    _save_clock_source(db, "admin-pc")
    return True, "ساعت سرور از کامپیوتر شما خوانده و ثبت شد"

# ==== Routes ====
def _takeover_requested(value: Optional[str]) -> bool:
    """True when the X-Takeover header asks for a takeover.

    v88: case-insensitive ("TRUE", "True") and "1" count — the old check
    only accepted exactly "true".
    """
    return (value or "").strip().lower() in ("true", "1")


def _clean_client_id(value: Optional[str]) -> str:
    """Bounded opaque browser/tab id; never trust it as a credential."""
    value = (value or "").strip()
    if not value or len(value) > 128:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._~-]+", value):
        return ""
    return value


@app.post("/api/login")
def login(request: Request,
          credentials: HTTPBasicCredentials = Depends(basic_credentials),
          x_takeover: Optional[str] = Header(None),
          x_silent_relogin: Optional[str] = Header(None),
          x_device_id: Optional[str] = Header(None),
          x_tab_id: Optional[str] = Header(None)):
    # Overlong passwords are rejected before any verification, so a
    # bcrypt ValueError can never surface as a 500 here either.
    # There is no minimum length (v62): a wrong password of any length
    # is a plain 401 from authenticate().
    _pw = credentials.password or ""
    if len(_pw.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise HTTPException(status_code=400, detail="رمز عبور نمی‌تواند بیش از 72 بایت باشد")
    user = authenticate(credentials)
    db = SessionLocal()
    try:
        # Serialize check-and-create across concurrent requests on all workers.
        db.execute(text("BEGIN IMMEDIATE"))
        cutoff = datetime.utcnow() - timedelta(seconds=SESSION_TTL)
        sessions = db.query(UserSession).filter_by(username=user.username).all()
        active = [s for s in sessions if s.last_seen >= cutoff]
        took_over = False
        for stale in sessions:
            if stale.last_seen < cutoff:
                db.delete(stale)
        # v88: the stale cleanup is committed BEFORE the 409 below — the
        # old db.rollback() undid the deletes, so dead sessions piled up
        # forever on the refused-login path.
        db.commit()
        # Re-read under a fresh write lock: a concurrent login may have
        # landed between the cleanup and this transaction.
        db.execute(text("BEGIN IMMEDIATE"))
        sessions = db.query(UserSession).filter_by(username=user.username).all()
        active = [s for s in sessions if s.last_seen >= cutoff]
        device_id = _clean_client_id(x_device_id)
        tab_id = _clean_client_id(x_tab_id)
        # Same browser/device may open any number of tabs. A legacy client
        # without a device id keeps the old one-session rule, because the
        # server cannot prove it is the same device. Sessions created by a
        # legacy client likewise block a device-aware login until takeover
        # or TTL expiry; this is the safe migration direction.
        foreign = [s for s in active
                   if not device_id or not (s.device_id or "")
                   or s.device_id != device_id]
        if foreign:
            if not _takeover_requested(x_takeover):
                raise HTTPException(status_code=409,
                                    detail="این حساب هم‌اکنون روی دستگاه دیگری فعال است؛ ورود امکان‌پذیر نیست")
            # Explicit takeover: the caller proved ownership with the password.
            # End every other tab/device session (and any legacy edit lock).
            for s in sessions:
                db.delete(s)
            db.query(Lock).filter(Lock.user == user.username).delete(synchronize_session=False)
            took_over = True
            sessions = []
            active = []
        elif tab_id:
            # Reload/silent renewal of the same tab replaces only that tab's
            # row; sibling tabs on this device stay logged in.
            for s in list(active):
                if (s.tab_id or "") == tab_id:
                    db.delete(s)
        session_id = secrets.token_urlsafe(32)
        client_ip = request.client.host if request.client else ""
        db.add(UserSession(
            id=session_id, username=user.username,
            device_id=device_id, tab_id=tab_id,
            ip_address=str(client_ip or "")[:64],
            user_agent=str(request.headers.get("user-agent") or "")[:512]))
        # The audit tab answers "who signed in, and when": a silent renewal by
        # an open tab must not look like a fresh sign-in.
        if x_silent_relogin == "true":
            login_detail = "ورود خودکار — نشست باز تمدید شد"
        elif took_over:
            login_detail = "ورود به حساب — نشست دستگاه قبلی بسته شد"
        else:
            login_detail = "ورود به حساب کاربری"
        db.add(Log(user=user.username, action_type="login", details=login_detail))
        account = db.query(User).filter_by(username=user.username).first()
        db.commit()
        prune_history(db)
        perms = _user_permissions(account or user)
        return {"username": user.username, "is_admin": user.is_admin,
                "can_edit": bool(user.is_admin or not perms.get("read_only", True)),
                "permissions": perms,
                "approver": (account.approver or "") if account else "",
                "session_id": session_id,
                "device_id": device_id,
                "tab_id": tab_id,
                "created_at": account.created_at.isoformat() if account and account.created_at else None}
    finally:
        db.close()


def touch_session(session_id: Optional[str], username: str, db: Session,
                  device_id: Optional[str] = None,
                  tab_id: Optional[str] = None):
    session_id = _normalize_session_id(session_id)
    if not session_id:
        raise HTTPException(status_code=401, detail="نشست کاربر مشخص نیست")
    session = db.query(UserSession).filter_by(id=session_id, username=username).first()
    if not session or session.last_seen < datetime.utcnow() - timedelta(seconds=SESSION_TTL):
        # Session belongs to one device only; a replacement login invalidates it.
        if session: db.delete(session); db.commit()
        raise HTTPException(status_code=401, detail="نشست کاربر منقضی شده یا روی دستگاه دیگری جایگزین شده است")
    # When the browser presents its ids, they must match the row. Missing
    # headers remain accepted for API/test compatibility; the session id
    # itself is still an unguessable credential and Basic auth is required.
    want_device = _clean_client_id(device_id)
    want_tab = _clean_client_id(tab_id)
    if want_device and (session.device_id or "") and session.device_id != want_device:
        raise HTTPException(status_code=401, detail="نشست کاربر متعلق به دستگاه دیگری است")
    if want_tab and (session.tab_id or "") and session.tab_id != want_tab:
        raise HTTPException(status_code=401, detail="نشست کاربر متعلق به تب دیگری است")
    now = datetime.utcnow()
    if session.last_seen < now - timedelta(seconds=SESSION_TOUCH_INTERVAL):
        session.last_seen = now
        db.commit()
    return session

def require_session(db: Session = Depends(get_db), user: AuthUser = Depends(authenticate),
                    x_session_id: Optional[str] = Header(None),
                    x_device_id: Optional[str] = Header(None),
                    x_tab_id: Optional[str] = Header(None)) -> AuthUser:
    """Authenticate the request against the caller's active device session."""
    session = touch_session(x_session_id, user.username, db, x_device_id, x_tab_id)
    # v88: remember which session was validated, so a handler that needs
    # "the current session" (PUT /api/password) does not have to re-read
    # the header — and can never mistake "no header" for "every session".
    user.session_id = session.id
    user.device_id = session.device_id or ""
    user.tab_id = session.tab_id or ""
    user.ip_address = session.ip_address or ""
    return user

def require_admin(user: AuthUser = Depends(require_session)) -> AuthUser:
    """Admin-only dependency. Defined here (not with the user-management
    endpoints below) because the license endpoints need it as a default
    argument at definition time."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="فقط ادمین به این بخش دسترسی دارد")
    return user

@app.post("/api/session/heartbeat")
def session_heartbeat(response: Response, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
                     x_session_id: Optional[str] = Header(None)):
    response.headers["Cache-Control"] = "no-store"
    perms = _user_permissions(user)
    return {"ok": True, "session_id": _normalize_session_id(x_session_id),
            "device_id": getattr(user, "device_id", ""),
            "tab_id": getattr(user, "tab_id", ""),
            "is_admin": bool(user.is_admin),
            "can_edit": bool(user.is_admin or not perms.get("read_only", True)),
            "permissions": perms}


@app.get("/api/me")
def get_me(response: Response, db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    response.headers["Cache-Control"] = "no-store"
    row = db.query(User).filter(User.username == user.username).first()
    perms = _user_permissions(row or user)
    is_admin = bool(row.is_admin) if row else bool(user.is_admin)
    pending_approvals = (
        db.query(StockRequest.id)
        .filter(StockRequest.status == "awaiting_approval",
                StockRequest.current_approver == user.username)
        .count()
    )
    has_subordinates = bool(
        db.query(User.id).filter(User.approver == user.username).first()
        or pending_approvals > 0
    )
    return {
        "username": user.username,
        "is_admin": is_admin,
        "can_edit": bool(is_admin or not perms.get("read_only", True)),
        "permissions": perms,
        "approver": (row.approver or "") if row else "",
        "is_supervisor": has_subordinates,
        "pending_approvals": pending_approvals,
        "created_at": row.created_at.isoformat() if row and row.created_at else None,
    }

@app.delete("/api/session")
def session_logout(db: Session = Depends(get_db), user: AuthUser = Depends(authenticate),
                   x_session_id: Optional[str] = Header(None)):
    # A logout without this device's session ID must not silently leave its
    # active row behind. Treat logout as idempotent only when the ID is absent;
    # when supplied, delete exactly the authenticated user's matching session.
    x_session_id = _normalize_session_id(x_session_id)
    if x_session_id:
        db.query(UserSession).filter_by(id=x_session_id, username=user.username).delete(synchronize_session=False)
    else:
        db.query(UserSession).filter_by(username=user.username).delete(synchronize_session=False)
    # End the user's edit session on the server, even if the browser lost its
    # in-memory edit token. Other users' locks are unaffected.
    db.query(Lock).filter(Lock.user == user.username).delete(synchronize_session=False)
    db.commit()
    # The activity list must answer "who signed out, and when" just as it
    # answers for sign-ins.
    log_action(db, user.username, "logout", details="خروج از حساب کاربری")
    return {"ok": True}


# This endpoint is unauthenticated, so it must not write audit rows (anyone
# could forge a logout line for any session id) and it is rate-limited per
# client IP instead: 60 calls/minute is far above what one browser's
# pagehide beacons ever send, but stops a blind flood churning the table.
_BYE_RATE_LIMIT = {"window": 60, "max": 60}
_BYE_CALLS = {}
_BYE_CALLS_LOCK = threading.Lock()


def _bye_rate_limited(client_ip: str) -> bool:
    now = time.monotonic()
    with _BYE_CALLS_LOCK:
        calls = [t for t in _BYE_CALLS.get(client_ip, []) if now - t < _BYE_RATE_LIMIT["window"]]
        if len(calls) >= _BYE_RATE_LIMIT["max"]:
            _BYE_CALLS[client_ip] = calls
            return True
        calls.append(now)
        _BYE_CALLS[client_ip] = calls
        return False


@app.post("/api/session/bye")
async def session_bye(request: Request, db: Session = Depends(get_db)):
    # Unauthenticated unload beacon: navigator.sendBeacon cannot set custom
    # headers, so the session id travels in the JSON body instead. Deletes
    # exactly the named session row plus that user's edit lock, mirroring
    # logout cleanup. Idempotent: unknown ids still return ok. Session ids
    # are unguessable, so knowing one's own id only lets a client end its
    # own session — nothing else is reachable without the password.
    try:
        data = await request.json()
    except Exception:
        data = {}
    sid = _normalize_session_id((data or {}).get("session_id") if isinstance(data, dict) else None)
    if not sid:
        raise HTTPException(status_code=400, detail="session_id لازم است")
    client_ip = request.client.host if request.client else "unknown"
    if _bye_rate_limited(client_ip):
        raise HTTPException(status_code=429, detail="درخواست‌های زیادی ارسال شده است؛ کمی صبر کنید")
    sess = db.query(UserSession).filter_by(id=sid).first()
    if sess:
        username = sess.username
        tab_id = getattr(sess, "tab_id", "") or ""
        db.delete(sess)
        db.flush()
        # Closing one browser tab must not log out sibling tabs: drop
        # only that tab's edit capability; when the last tab goes,
        # clear the account's rows entirely.
        if tab_id:
            db.query(Lock).filter(Lock.user == username,
                                  Lock.tab_id == tab_id,
                                  Lock.resource == "edit").delete(
                                      synchronize_session=False)
        remaining = db.query(UserSession).filter_by(username=username).count()
        if not remaining:
            db.query(Lock).filter(Lock.user == username).delete(synchronize_session=False)
        db.commit()
    return {"ok": True}


@app.get("/api/health")
def health():
    """Liveness probe (v3.8.1).

    Deliberately cheap and dependency-free: no database, no licence,
    no clock gate. It answers only "is this process responsive", so a
    database slowdown or a licence lock can never trigger a restart
    loop. Open without auth; reveals nothing but liveness.
    """
    return {"ok": True}


# ==== License endpoints (v75) ====
# Defined here (after require_session/require_admin) because the activate
# endpoint needs them as default arguments at definition time.
@app.get("/api/license/status")
async def license_status(request: Request, db: Session = Depends(get_db)):
    """Public: the lock screen needs status + HWID before login."""
    client_ip = request.client.host if request.client else "unknown"
    if _license_rate_limited(_LICENSE_STATUS_CALLS, _LICENSE_STATUS_RATE, client_ip):
        raise HTTPException(status_code=429, detail="درخواست‌های زیادی ارسال شده است؛ کمی صبر کنید")
    return _license_status_payload(db)


@app.post("/api/license/activate")
async def license_activate(request: Request, body: dict,
                           db: Session = Depends(get_db),
                           user: AuthUser = Depends(require_admin)):
    """Activate a license code for this machine (admin only, v82).

    Stacking: a second time-limited code does not replace the first —
    it EXTENDS it. The new code's duration (exp − iat) is added to the
    current license's effective expiry and the result is stored in
    license_state.stacked_expires_at, so the stored code stays valid
    past its own exp. A perpetual code replaces any time-limited one
    (stacking cleared); a time-limited code can never replace an
    active perpetual one (HTTP 409, nothing changes).
    """
    client_ip = request.client.host if request.client else "unknown"
    if _license_rate_limited(_LICENSE_ACTIVATE_CALLS, _LICENSE_ACTIVATE_RATE, client_ip):
        raise HTTPException(status_code=429, detail="درخواست‌های زیادی ارسال شده است؛ کمی صبر کنید")
    raw = (body or {}).get("code") or ""
    # Strip WHITESPACE ONLY. base64url itself contains "-", so stripping
    # dashes would corrupt the payload/signature (design §2.1 as
    # corrected by worker A: verify_license ungroups the display form
    # positionally, and the grouped form starts with "LIC1-").
    code = re.sub(r"\s+", "", str(raw))
    if not code:
        return JSONResponse(status_code=400, content={
            "detail": "bad_format", "message": _LICENSE_REASON_FA["bad_format"]})
    now = _license_effective_now(db)
    fp = _license_fingerprint()
    # Full verification of the NEW code, expiry checked: an already
    # expired code cannot be activated.
    ok, lic_payload, reason = licensing.verify_license(code, fp, now)
    if not ok:
        return JSONResponse(status_code=400, content={
            "detail": reason,
            "message": _LICENSE_REASON_FA.get(reason, "کد مجوز معتبر نیست")})
    # Current effective license (stacking-aware; None when there is none,
    # or when the effective expiry already passed).
    _cur_code, cur_payload, cur_stacked = _license_db_license(db, fp, now)
    cur_eff_exp = (_license_effective_expiry(cur_payload, cur_stacked)
                   if cur_payload is not None else None)
    cur_perpetual = cur_payload is not None and cur_eff_exp is None
    new_exp = _license_as_dt(lic_payload.get("exp"))
    new_perpetual = new_exp is None
    # A time-limited code must never downgrade an active perpetual one.
    # NOTHING changes on this path: no row write, no file write, no
    # cache invalidation.
    if cur_perpetual and not new_perpetual:
        return JSONResponse(status_code=409, content={
            "detail": "downgrade_refused",
            "message": "مجوز دائمی فعال است؛ افزودن مجوز مدت‌دار ممکن نیست",
            "applied": "rejected"})
    new_iat = _license_as_dt(lic_payload.get("iat")) or now
    applied = None
    added_days = None
    previous_expires_at = cur_eff_exp.isoformat() + "Z" if cur_eff_exp else None
    new_expires_at = None
    if new_perpetual:
        stacked = None
        applied = "perpetual"
        if cur_payload is not None and not cur_perpetual:
            message = "مجوز دائمی فعال شد؛ مجوز مدت‌دار قبلی حذف شد"
        else:
            message = "مجوز دائمی فعال شد"
    elif cur_payload is not None:
        # Extend: the new code's duration is added to the OLD effective
        # expiry (not to now, and not to the new code's own exp).
        duration = new_exp - new_iat
        new_effective = cur_eff_exp + duration
        stacked = new_effective
        applied = "extended"
        added_days = round(duration.total_seconds() / 86400, 1)
        new_expires_at = new_effective.isoformat() + "Z"
        message = ("اعتبار %s روز افزایش یافت؛ اعتبار قبلی تا %s و اعتبار جدید تا %s"
                   % (_fa("%g" % added_days),
                      _fa(previous_expires_at[:10]),
                      _fa(new_expires_at[:10])))
    else:
        stacked = new_exp
        applied = "new"
        new_expires_at = new_exp.isoformat() + "Z"
        message = "مجوز جدید فعال شد؛ اعتبار تا %s" % _fa(new_expires_at[:10])
    try:
        row = db.query(LicenseState).filter_by(id=1).first()
        if row is None:
            row = LicenseState(id=1)
            db.add(row)
        row.license_code = code
        row.payload_json = json.dumps(lic_payload, ensure_ascii=False, sort_keys=True)
        row.activated_at = now
        row.activated_by = user.username
        row.hwid_hash = licensing.hwid_short(fp)
        row.stacked_expires_at = stacked
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="خطا در ذخیرهٔ مجوز")
    # Store in all three locations (DB + both license.dat files).
    _license_write_files(code)
    _license_invalidate_cache()
    try:
        log_action(db, user.username, "license_activate",
                   details="مجوز فعال شد (%s)" % (lic_payload.get("name") or ""))
    except Exception:
        pass
    status = _license_status_payload(db)
    status.update({
        "applied": applied,
        "previous_expires_at": previous_expires_at,
        "new_expires_at": new_expires_at,
        "added_days": added_days,
        "message": message,
    })
    return status


@app.post("/api/license/revoke")
async def license_revoke(request: Request,
                         db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_admin)):
    """Revoke the license on this machine (admin only, v83).

    The license is cleared EVERYWHERE the verdict reads it — the DB
    row AND every license.dat file copy — so it cannot be re-adopted
    on restart (the file fallback exists exactly for a DB restore).
    The trial is NOT touched: trial markers and the trial DB fields
    stay exactly as they were (a consumed trial stays consumed).
    No request body is needed.
    """
    client_ip = request.client.host if request.client else "unknown"
    if _license_rate_limited(_LICENSE_REVOKE_CALLS, _LICENSE_REVOKE_RATE, client_ip):
        raise HTTPException(status_code=429, detail="درخواست‌های زیادی ارسال شده است؛ کمی صبر کنید")
    row = db.query(LicenseState).filter_by(id=1).first()
    db_had_code = bool(row is not None and (row.license_code or "").strip())
    file_paths = _license_file_paths()
    # D-M5: also the SYSTEM-profile copy, which _license_file_paths()
    # (current process's %APPDATA%) never sees.
    system_paths = _license_system_profile_paths()
    for path in system_paths:
        if path not in file_paths:
            file_paths.append(path)
    files_present = [p for p in file_paths if os.path.exists(p)]
    revoked = db_had_code or bool(files_present)
    # 1. Clear the DB row (created if missing).
    try:
        if row is None:
            row = LicenseState(id=1)
            db.add(row)
        row.license_code = ""
        row.payload_json = ""
        row.activated_at = None
        row.activated_by = ""
        row.hwid_hash = ""
        row.stacked_expires_at = None
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="خطا در ابطال مجوز")
    # 2. Delete the license.dat file copies, best-effort per file:
    # a missing or undeletable file must never fail the request.
    files_deleted = 0
    for path in file_paths:
        try:
            os.remove(path)
            files_deleted += 1
        except OSError:
            pass
    # 3. Drop the cached verdict so the next status read is fresh.
    _license_invalidate_cache()
    # 4. Audit row (never fails the request).
    try:
        log_action(db, user.username, "license_revoke",
                   details="مجوز باطل شد")
    except Exception:
        pass
    status = _license_status_payload(db)
    status.update({
        "revoked": revoked,
        "files_deleted": files_deleted,
        "message": ("Licence از این دستگاه حذف شد" if revoked
                    else "Licence فعالی برای ابطال وجود ندارد"),
    })
    return status


def _reject_nonfinite_json_constant(name):
    """json.loads parse_constant: NaN/Infinity tokens are not valid data."""
    raise ValueError(f"non-finite JSON number: {name}")


def _contains_nonfinite(value) -> bool:
    """True when any float in the value is NaN or infinite (v88 A2).

    Iterative (no recursion limit): json.loads also turns 1e999 into inf
    without calling parse_constant, so the scan is needed on top of it.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, float):
            if not math.isfinite(item):
                return True
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


_STATE_CACHE = {"version": None, "data": None}
_STATE_CACHE_LOCK = threading.Lock()
_STATE_REV_LOCK = threading.Lock()
_STATE_REV_RING = []
_STATE_REV_CAP = 150

# ==== v3.8.21 live events (SSE) ====
# Every committed state change publishes ONE small event:
# {type:"state", version, by, scopes, full, changes:[...]} where
# changes is the row-level delta (collection, id, new row or null for
# delete, plus scalar values) capped in count and bytes. Clients
# patch their in-memory state + DOM from it; when changes is null
# (too large / restore / unknown) they fall back to the existing
# version-poll + full fetch. Polling stays as the safety net, so a
# dropped SSE connection can never leave a tab stale.
_SSE_SUBSCRIBERS = set()
_SSE_LOCK = threading.Lock()
_SSE_MAX_SUBSCRIBERS = 200
_CHANGES_MAX_ROWS = 300
_CHANGES_MAX_BYTES = 262144
_pending_changes = threading.local()


def _publish_event(event: dict):
    with _SSE_LOCK:
        subscribers = list(_SSE_SUBSCRIBERS)
    if not subscribers:
        return
    payload = "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
    for loop, queue in subscribers:
        def _put(q=queue, p=payload):
            try:
                if q.full():
                    q.get_nowait()  # drop oldest; client detects gap
                q.put_nowait(p)
            except Exception:
                pass
        try:
            loop.call_soon_threadsafe(_put)
        except Exception:
            pass


def _publish_aux(kind, part_id=""):
    """Broadcast a non-state change (part image / substitute pair).

    These live in their own tables and never bump the state version,
    so without this other clients kept showing the old image /
    substitute list until a full reload (audit A1)."""
    _publish_event({"type": "aux", "kind": kind,
                    "partId": str(part_id or "")})


def _compute_state_changes(old_payload, new_payload):
    """Row-level delta old->new, or None when too large to stream."""
    if not isinstance(old_payload, dict) or not isinstance(new_payload, dict):
        return None
    changes = []
    total_bytes = 0
    for key in _STATE_LIST_KEYS:
        if key == "logs":
            continue
        old_rows = {str(r["id"]): r for r in (old_payload.get(key) or [])
                    if isinstance(r, dict) and r.get("id") is not None}
        new_rows = {str(r["id"]): r for r in (new_payload.get(key) or [])
                    if isinstance(r, dict) and r.get("id") is not None}
        # Rows without ids cannot be patched by id: give up streaming.
        for rows in (old_payload.get(key) or [], new_payload.get(key) or []):
            if any(not isinstance(r, dict) or r.get("id") is None
                   for r in rows):
                return None
        for ident, row in new_rows.items():
            if old_rows.get(ident) != row:
                changes.append({"c": key, "id": ident, "row": row})
        for ident in old_rows:
            if ident not in new_rows:
                changes.append({"c": key, "id": ident, "row": None})
        # Duplicate ids cannot be patched by id unambiguously.
        for rows in (old_payload.get(key) or [], new_payload.get(key) or []):
            ids = [str(r["id"]) for r in rows
                   if isinstance(r, dict) and r.get("id") is not None]
            if len(ids) != len(set(ids)):
                return None
        # A pure reorder changes no row, but other clients must still
        # see it: carry the new order of the surviving rows.
        old_order = [str(r["id"]) for r in (old_payload.get(key) or [])
                     if isinstance(r, dict) and r.get("id") is not None
                     and str(r["id"]) in new_rows]
        new_order = [str(r["id"]) for r in (new_payload.get(key) or [])
                     if isinstance(r, dict) and r.get("id") is not None
                     and str(r["id"]) in old_rows]
        if old_order != new_order:
            changes.append({"c": "_order", "collection": key,
                            "order": [str(r["id"]) for r in
                                      (new_payload.get(key) or [])
                                      if isinstance(r, dict)
                                      and r.get("id") is not None]})
        if len(changes) > _CHANGES_MAX_ROWS:
            return None
    skip = set(_STATE_LIST_KEYS) | {"logsAppend", "logsReplace"}
    values = {}
    for key in set(old_payload) | set(new_payload):
        if key in skip or key.endswith("Vis"):
            continue
        if old_payload.get(key) != new_payload.get(key):
            values[key] = new_payload.get(key)
    if values:
        changes.append({"c": "_values", "values": values})
    if not changes:
        return []
    try:
        total_bytes = len(json.dumps(changes, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return None
    if total_bytes > _CHANGES_MAX_BYTES:
        return None
    return changes


def _stash_pending_changes(db, data):
    """Compute the delta for a writer about to replace stored state.

    Called from _state_raw while the OLD blob + collections are still
    in the database; _record_state_rev (after commit) picks it up by
    version. Best-effort: any failure means clients fetch instead."""
    try:
        state = db.query(AppState).filter(AppState.id == 1).first()
        if not state or not state.data or len(state.data) > 16 * 1024 * 1024:
            return
        old_payload = json.loads(state.data)
        if not isinstance(old_payload, dict):
            return
        _merge_state_collections(db, old_payload)
        changes = _compute_state_changes(old_payload, data)
        _pending_changes.version = int(state.version) + 1
        _pending_changes.changes = changes
    except Exception:
        pass


def _record_state_rev(version: int, actor: str = "", scopes=None,
                      full: bool = False, changes=None):
    entry = {
        "version": int(version),
        "by": str(actor or ""),
        "scopes": tuple(sorted(set(scopes or ()))),
        "full": bool(full),
    }
    with _STATE_REV_LOCK:
        if _STATE_REV_RING and _STATE_REV_RING[-1]["version"] >= entry["version"]:
            _STATE_REV_RING[:] = [entry]
        else:
            _STATE_REV_RING.append(entry)
            if len(_STATE_REV_RING) > _STATE_REV_CAP:
                del _STATE_REV_RING[:-_STATE_REV_CAP]
    if changes is None and getattr(_pending_changes, "version", None) == int(version):
        changes = getattr(_pending_changes, "changes", None)
    _pending_changes.version = None
    _pending_changes.changes = None
    _publish_event({
        "type": "state", "version": int(version),
        "by": str(actor or ""), "scopes": sorted(set(scopes or ())),
        "full": bool(full), "changes": changes,
    })


def _state_rev_summary(since: int, current: int):
    with _STATE_REV_LOCK:
        ring = list(_STATE_REV_RING)
    if not ring or ring[-1]["version"] != current:
        return [], "", True
    covered = (ring[0]["version"] <= since + 1) or any(e["version"] == since for e in ring)
    if not covered:
        return [], ring[-1]["by"], True
    scopes = set()
    by = ""
    full = False
    prev_v = since
    for e in ring:
        v = e["version"]
        if v <= since:
            continue
        if v > current:
            break
        if v != prev_v + 1:
            full = True
        prev_v = v
        scopes.update(e["scopes"])
        if e["by"]:
            by = e["by"]
        if e["full"]:
            full = True
    return sorted(scopes), by, full


def _state_changed_scopes(old_payload: dict, new_payload: dict, is_restore: bool = False, log_changed: bool = False):
    if is_restore:
        return ["inv", "pal", "prj", "pur", "log"]
    scopes = set()
    if ((old_payload.get("tree") or []) != (new_payload.get("tree") or [])
            or (old_payload.get("parts") or []) != (new_payload.get("parts") or [])):
        scopes.add("inv")
    if ((old_payload.get("pallets") or []) != (new_payload.get("pallets") or [])
            or (old_payload.get("palGroups") or []) != (new_payload.get("palGroups") or [])):
        scopes.add("pal")
    if (
        (old_payload.get("projects") or []) != (new_payload.get("projects") or [])
        or (old_payload.get("prjGroups") or []) != (new_payload.get("prjGroups") or [])
        or (old_payload.get("prjItems") or []) != (new_payload.get("prjItems") or [])
        or (old_payload.get("batches") or []) != (new_payload.get("batches") or [])
        or (old_payload.get("reservations") or []) != (new_payload.get("reservations") or [])
        or (old_payload.get("aggOrders") or []) != (new_payload.get("aggOrders") or [])
    ):
        scopes.add("prj")
    if log_changed:
        scopes.add("log")
    if scopes & {"inv", "prj"}:
        scopes.add("pur")
    return sorted(scopes)


@app.get("/api/state/version")
def get_state_version(response: Response, since: Optional[int] = None,
                      db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    """Lightweight version & scope probe for scope-aware live sync (avoids downloading full state JSON when unchanged)."""
    response.headers["Cache-Control"] = "no-store"
    row = db.query(AppState.version).filter(AppState.id == 1).first()
    if not row:
        raise HTTPException(status_code=404, detail="State not found")
    ver = int(row[0] or 0)
    response.headers["X-State-Version"] = str(ver)
    if since is None or since >= ver:
        return {"version": ver, "changed": False}
    scopes, by, full = _state_rev_summary(since, ver)
    return {"version": ver, "changed": True, "by": by, "scopes": scopes, "full": full}


@app.get("/api/events")
async def live_events(request: Request,
                      db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_session)):
    """Server-Sent Events stream of committed state changes.

    Auth is the normal Basic + session headers (the client uses
    fetch streaming, since EventSource cannot set headers). Each
    event is small; a heartbeat comment every 15 s keeps proxies and
    the browser from treating the stream as dead. Clients keep the
    version poll as fallback and reconnect with backoff."""
    row = db.query(AppState.version).filter(AppState.id == 1).first()
    current = int(row[0] or 0) if row else 0
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=100)
    with _SSE_LOCK:
        if len(_SSE_SUBSCRIBERS) >= _SSE_MAX_SUBSCRIBERS:
            raise HTTPException(status_code=429,
                                detail="تعداد اتصال‌های زنده بیش از حد است")
        _SSE_SUBSCRIBERS.add((loop, queue))

    async def _stream():
        try:
            yield ("data: " + json.dumps(
                {"type": "hello", "version": current},
                ensure_ascii=False) + "\n\n")
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15)
                    yield payload
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            with _SSE_LOCK:
                _SSE_SUBSCRIBERS.discard((loop, queue))

    return StreamingResponse(
        _stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store",
                 "X-Accel-Buffering": "no"})


@app.get("/api/state")
def get_state(response: Response, db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    global _STATE_CACHE
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    response.headers["X-State-Version"] = str(state.version)
    response.headers["Cache-Control"] = "no-store"
    # Every client polls this endpoint; decoding the whole blob (which also
    # carries the warehouse log) on each poll was pure waste. The decoded
    # payload changes only when the version does.
    with _STATE_CACHE_LOCK:
        cached = _STATE_CACHE
    if cached["version"] == state.version:
        return cached["data"]
    try:
        data = json.loads(state.data, parse_constant=_reject_nonfinite_json_constant)
    except (TypeError, ValueError):
        data = None
    if isinstance(data, dict):
        _merge_state_collections(db, data)
    if not isinstance(data, dict) or _contains_nonfinite(data):
        # Poisoned stored state (a NaN/Infinity saved before validation
        # existed): never cache it — a DB repair must take effect on the
        # next read instead of the poisoned dict being served forever.
        with _STATE_CACHE_LOCK:
            _STATE_CACHE = {"version": None, "data": None}
        raise HTTPException(
            status_code=500,
            detail="داده‌های انبار خراب است (مقدار عددی نامعتبر)؛ پشتیبان را بازیابی کنید")
    # The warehouse log is the biggest part of the payload and the UI paginates
    # it, so it travels through /api/logs instead of every 15s poll.
    data.pop("logs", None)
    with _STATE_CACHE_LOCK:
        _STATE_CACHE = {"version": state.version, "data": data}
    return data


# ==== Part images (تصویر قطعه) — v71 ====
# Images are stored as bytes in the `part_images` table, NEVER inside
# app_state: the state JSON is downloaded on every poll and uploaded on every
# save, so image bytes there would make every poll carry megabytes.
# `hasImage` is derived from the table (a row exists), never duplicated.

def _detect_image_mime(data: bytes) -> Optional[str]:
    """Image MIME from magic bytes, or None when the bytes are not an image."""
    if not data:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _compress_part_image(data: bytes, mime: str):
    """Smart high-quality compression for user-uploaded part images.

    Preserves animated GIFs/WebPs, respects EXIF orientation, caps dimensions at
    2000px (LANCZOS), keeps transparency clean (lossless optimized PNG or WebP),
    and compresses opaque photos/screenshots to progressive JPEG (quality 84) or
    optimized PNG only when doing so actually reduces byte size (so small
    optimized PNGs like 1x1 fixtures stay untouched).
    """
    if _PILImage is None or not data:
        return data, mime
    try:
        import io
        with _PILImage.open(io.BytesIO(data)) as raw_img:
            if getattr(raw_img, "is_animated", False) or getattr(raw_img, "n_frames", 1) > 1:
                return data, mime
            img = _PILImageOps.exif_transpose(raw_img) if _PILImageOps is not None else raw_img
            has_alpha = False
            if img.mode in ("RGBA", "LA", "PA"):
                alpha = img.getchannel("A")
                extrema = alpha.getextrema()
                has_alpha = bool(extrema and extrema[0] < 255)
            elif img.mode == "P" and "transparency" in (img.info or {}):
                rgba = img.convert("RGBA")
                extrema = rgba.getchannel("A").getextrema()
                has_alpha = bool(extrema and extrema[0] < 255)
                if has_alpha:
                    img = rgba
            max_side = 2000
            resized = False
            if max(img.size) > max_side:
                img = img.copy()
                img.thumbnail((max_side, max_side), _PILImage.LANCZOS)
                resized = True
            candidates = []
            if has_alpha:
                if mime == "image/webp":
                    bw = io.BytesIO()
                    img.save(bw, "WEBP", quality=86, method=5)
                    candidates.append((bw.getvalue(), "image/webp"))
                bp = io.BytesIO()
                img.save(bp, "PNG", optimize=True, compress_level=9)
                candidates.append((bp.getvalue(), "image/png"))
            else:
                rgb = img if img.mode in ("RGB", "L") else img.convert("RGB")
                bj = io.BytesIO()
                rgb.save(bj, "JPEG", quality=84, optimize=True, progressive=True)
                candidates.append((bj.getvalue(), "image/jpeg"))
                if mime == "image/webp":
                    bw = io.BytesIO()
                    rgb.save(bw, "WEBP", quality=84, method=5)
                    candidates.append((bw.getvalue(), "image/webp"))
                elif mime == "image/png" and len(data) <= 4096:
                    bp = io.BytesIO()
                    img.save(bp, "PNG", optimize=True, compress_level=9)
                    candidates.append((bp.getvalue(), "image/png"))
            best_bytes, best_mime = min(candidates, key=lambda x: len(x[0]))
            if resized or len(best_bytes) < len(data):
                return best_bytes, best_mime
            return data, mime
    except Exception:
        return data, mime


def _make_part_image_thumb(data: bytes, mime: str):
    """(thumb_bytes, thumb_mime) or (None, None).

    Long side <= 200 px, LANCZOS. PNG when the source has transparency,
    otherwise JPEG quality 82. Pillow missing, or an image Pillow cannot
    decode despite valid magic bytes -> (None, None): the full image is
    still stored and served.
    """
    if _PILImage is None:
        return None, None
    try:
        import io
        with _PILImage.open(io.BytesIO(data)) as img:
            has_alpha = img.mode in ("RGBA", "LA", "PA") or (
                img.mode == "P" and "transparency" in (img.info or {}))
            img.thumbnail((PART_IMAGE_THUMB_MAX, PART_IMAGE_THUMB_MAX),
                          _PILImage.LANCZOS)
            buf = io.BytesIO()
            if has_alpha:
                img.save(buf, "PNG")
                return buf.getvalue(), "image/png"
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.save(buf, "JPEG", quality=PART_IMAGE_THUMB_JPEG_QUALITY)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return None, None


# ==== Part-image files (v3.7.0): full image on disk, thumb in SQLite ====
# Content-addressed names (<sha256>.<ext>) give free dedup when several
# parts share one photo and make ETag trivial. No path component ever
# comes from client input — only the server-computed hex hash and a
# whitelisted extension.
_MEDIA_EXT_BY_MIME = {"image/jpeg": ".jpg", "image/png": ".png",
                      "image/gif": ".gif", "image/webp": ".webp"}
_MEDIA_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _media_path(file_name: str):
    """Absolute path for a stored media file name, or None if unsafe."""
    name = str(file_name or "")
    if not re.fullmatch(r"[0-9a-f]{64}\.(?:jpg|png|gif|webp)", name):
        return None
    root = os.path.realpath(MEDIA_DIR)
    path = os.path.realpath(os.path.join(root, name))
    if os.path.commonpath([root, path]) != root:
        return None
    return path


def _media_write(data: bytes, mime: str):
    """Store image bytes as a hashed file; returns (file_name, sha256).

    Atomic same-directory replace; an existing identical file is kept.
    """
    sha = hashlib.sha256(data).hexdigest()
    file_name = sha + _MEDIA_EXT_BY_MIME.get(mime, ".jpg")
    path = _media_path(file_name)
    os.makedirs(MEDIA_DIR, exist_ok=True)
    if path and os.path.isfile(path) and os.path.getsize(path) == len(data):
        return file_name, sha
    tmp = os.path.join(MEDIA_DIR, ".tmp-%s-%s" % (sha[:12], secrets.token_hex(6)))
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return file_name, sha


def _media_read(row):
    """Full image bytes for a PartImage row: file first, legacy blob next."""
    path = _media_path(getattr(row, "file_name", "") or "")
    if path and os.path.isfile(path):
        with open(path, "rb") as fh:
            return fh.read()
    if getattr(row, "image", None):
        return bytes(row.image)
    return None


def _media_gc(db: Session, shas):
    """Delete media files no row references any more (post-commit only)."""
    for sha in {str(x or "") for x in (shas or [])}:
        if not _MEDIA_SHA_RE.fullmatch(sha):
            continue
        refs = (db.query(func.count(PartImage.part_id))
                .filter(PartImage.sha256 == sha).scalar() or 0)
        if refs:
            continue
        for ext in _MEDIA_EXT_BY_MIME.values():
            path = _media_path(sha + ext)
            if path and os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass


def _prune_orphan_part_images(db: Session, live_part_ids):
    """Delete part_images rows whose part no longer exists in app_state.

    Returns the sha256 list of removed rows so the caller can GC media
    files after its commit.
    """
    query = db.query(PartImage.sha256)
    if live_part_ids:
        query = query.filter(~PartImage.part_id.in_(live_part_ids))
    shas = [sha for (sha,) in query.all() if sha]
    if live_part_ids:
        db.query(PartImage).filter(
            ~PartImage.part_id.in_(live_part_ids)).delete(synchronize_session=False)
    else:
        db.query(PartImage).delete(synchronize_session=False)
    return shas


def _canonicalise_part_image_url(raw_url: str) -> str:
    """Strip tracking query params and fragments (LCSC ?s_z=...&spm=...&lcsc_vid=...)."""
    parts = urllib.parse.urlparse((raw_url or "").strip())
    return urllib.parse.urlunparse((parts.scheme, parts.netloc, parts.path, "", "", ""))


def _blocked_part_image_host(host: Optional[str]) -> Optional[str]:
    """Persian rejection reason when the host cannot be fetched, else None.

    Matches the brand as a full dot-separated label (not the TLD itself),
    so country domains are covered too: www.digikey.co.uk, eu.mouser.com,
    digikey.de, ... A lookalike such as notdigikey.com does NOT match.
    """
    host = (host or "").lower()
    labels = host.split(".")
    for blocked, reason in PART_IMAGE_BLOCKED_HOSTS.items():
        name = blocked.split(".")[0]  # "mouser" / "digikey"
        if name in labels[:-1]:
            return reason
    return None


# Hosts the part-image fetch may talk to (v88, SSRF allow-list). The fetch
# button in the UI downloads from LCSC only («دانلود تصویر از LCSC»), so
# the allow-list is LCSC's domains; any other shop keeps the manual
# upload path (download the image by hand, like Mouser/DigiKey).
_PART_IMAGE_ALLOWED_HOST_SUFFIXES = ("lcsc.com", "szlcsc.com")

# IP ranges a fetched host must never resolve to (v88 SSRF guard): the
# server must not be turned into a probe for itself, the LAN, or the cloud
# metadata service. Deliberately an explicit list of the dangerous ranges
# (loopback / RFC1918 / link-local / reserved / multicast / unspecified)
# rather than `not addr.is_global`: the benchmarking range 198.18.0.0/15
# counts as non-global, and the sandbox DNS answers every name with
# 198.18.7.x, so is_global would refuse even the real LCSC host there.
_PART_IMAGE_BLOCKED_IP_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),    # IPv4 loopback
    ipaddress.ip_network("10.0.0.0/8"),     # RFC1918
    ipaddress.ip_network("172.16.0.0/12"),  # RFC1918
    ipaddress.ip_network("192.168.0.0/16"),  # RFC1918
    ipaddress.ip_network("169.254.0.0/16"),  # link-local (incl. cloud metadata)
    ipaddress.ip_network("0.0.0.0/8"),      # "this network"
    ipaddress.ip_network("240.0.0.0/4"),    # reserved
    ipaddress.ip_network("255.255.255.255/32"),  # broadcast
    ipaddress.ip_network("224.0.0.0/4"),    # IPv4 multicast
    ipaddress.ip_network("::1/128"),        # IPv6 loopback
    ipaddress.ip_network("::/128"),         # IPv6 unspecified
    ipaddress.ip_network("fe80::/10"),      # IPv6 link-local
    ipaddress.ip_network("fc00::/7"),       # IPv6 unique-local
    ipaddress.ip_network("ff00::/8"),       # IPv6 multicast
)


def _part_image_host_allowed(host: Optional[str]) -> bool:
    """True when the host is an LCSC host (the only shop the fetch supports)."""
    host = (host or "").lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix)
               for suffix in _PART_IMAGE_ALLOWED_HOST_SUFFIXES)


def _part_image_url_allowed(url: str) -> Optional[str]:
    """Persian rejection reason when a fetch URL may not be fetched, else None.

    The product-page URL and the og:image URL both pass through here, so a
    crafted page cannot bounce the server at an internal address: only
    LCSC hosts are fetched (Mouser/DigiKey keep their specific
    explanation). Anything else — an internal address, another shop, a
    non-http(s) scheme — is refused before any HTTP attempt.
    """
    parts = urllib.parse.urlparse(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "آدرس اینترنتی معتبر نیست"
    blocked = _blocked_part_image_host(parts.hostname)
    if blocked:
        return blocked
    if not _part_image_host_allowed(parts.hostname):
        return ("دریافت تصویر فقط از سایت LCSC ممکن است؛ برای فروشگاه‌های دیگر "
                "لطفاً تصویر را دستی دانلود و از طریق بارگذاری فایل اضافه کنید.")
    return None


def _part_image_host_ip_blocked(host: Optional[str]) -> Optional[str]:
    """Persian reason when the host resolves to a blocked IP, else None.

    Even an allow-listed name is refused when its DNS answers with an
    internal address (poisoned resolver / /etc/hosts entry / DNS
    rebinding), and an unresolvable host is refused rather than retried.
    """
    host = (host or "").lower()
    if not host:
        return "آدرس اینترنتی معتبر نیست"
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except Exception:
        return "دریافت تصویر ممکن نشد؛ میزبان قابل دسترسی نیست"
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        mapped = getattr(addr, "ipv4_mapped", None)
        if mapped is not None:
            addr = mapped  # ::ffff:127.0.0.1 is 127.0.0.1
        if any(addr in net for net in _PART_IMAGE_BLOCKED_IP_NETWORKS):
            return "دریافت تصویر از این میزبان ممکن نیست"
    return None


class _PartImageRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to fetchable (allow-listed, public-IP) URLs.

    urllib follows redirects silently, so a harmless LCSC page that 302s
    to an internal address would otherwise be fetched server-side. Every
    redirect target is checked exactly like the original URL; a bad target
    raises instead of being fetched.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        reason = _part_image_url_allowed(newurl)
        if reason is None:
            reason = _part_image_host_ip_blocked(
                urllib.parse.urlparse(newurl).hostname)
        if reason is not None:
            raise HTTPException(status_code=400, detail=reason)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Serialises part-image fetches: the redirect handler lives on an opener
# installed globally for one call only (see _part_image_http_get), so two
# concurrent fetches must not swap it mid-flight.
_PART_IMAGE_FETCH_LOCK = threading.Lock()


def _part_image_http_get(url: str, timeout: int = PART_IMAGE_FETCH_TIMEOUT):
    """GET a URL as (bytes, content_type, final_url); capped at the image max.

    Single seam for the network so tests can monkeypatch it. Raises
    URLError/HTTPError on failure; raises HTTPException 413 past the cap.
    The host must resolve to a non-blocked IP (SSRF guard), and redirects
    are followed only to allow-listed hosts (see
    _PartImageRedirectHandler). The opener is installed only for this one
    call, under a lock, and the previous opener is restored afterwards, so
    other urllib users keep the default opener.
    """
    reason = _part_image_host_ip_blocked(urllib.parse.urlparse(url).hostname)
    if reason is not None:
        raise HTTPException(status_code=400, detail=reason)
    req = urllib.request.Request(url, headers={"User-Agent": PART_IMAGE_UA})
    opener = urllib.request.build_opener(_PartImageRedirectHandler())
    prev = urllib.request._opener
    with _PART_IMAGE_FETCH_LOCK:
        urllib.request.install_opener(opener)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                try:
                    ctype = resp.headers.get("Content-Type") or ""
                except Exception:
                    ctype = ""
                data = resp.read(PART_IMAGE_MAX_BYTES + 1)
                if len(data) > PART_IMAGE_MAX_BYTES:
                    raise HTTPException(status_code=413,
                                        detail="حجم فایل دریافتی بیش از 5 مگابایت است")
                final = resp.geturl() if hasattr(resp, "geturl") else url
                return data, ctype, final
        finally:
            urllib.request.install_opener(prev)


def _extract_product_image_url(html: str, page_url: str) -> Optional[str]:
    """First product image URL from a product page.

    1. og:image (first one — LCSC emits front, back, blank in that order;
       verified live on the 1N4001 page, C145305: og:image is the front
       photo on assets.lcsc.com).
    2. Fallback: first gallery <img> hosted on the page's own CDN
       (assets.lcsc.com for LCSC) that looks like a product photo:
       image extension, no logo/icon/sprite/banner pattern in the URL.
    Returns an absolute URL or None.
    """
    og = re.findall(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                    html, re.IGNORECASE)
    if not og:
        og = re.findall(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                        html, re.IGNORECASE)
    for cand in og:
        url = urllib.parse.urljoin(page_url, cand.strip())
        if url.lower().startswith(("http://", "https://")):
            return url
    page_host = (urllib.parse.urlparse(page_url).hostname or "").lower()
    cdn_hosts = {page_host}
    if "lcsc.com" in page_host:
        cdn_hosts.add("assets.lcsc.com")
    for m in re.finditer(
            r'<img[^>]+(?:src|data-src|data-original|data-lazy-src)=["\']([^"\']+)["\']',
            html, re.IGNORECASE):
        cand = m.group(1).strip()
        if not cand or cand.startswith("data:"):
            continue
        url = urllib.parse.urljoin(page_url, cand)
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host not in cdn_hosts:
            continue
        low = url.lower()
        if any(p in low for p in _PART_IMAGE_LOGO_PATTERNS):
            continue
        if not _PART_IMAGE_EXT_RE.search(low.split("?")[0]):
            continue
        return url
    return None


def _download_part_image(image_url: str):
    """Download + validate an image URL -> (data, mime). Persian HTTPExceptions."""
    reason = _part_image_url_allowed(image_url)
    if reason is not None:
        raise HTTPException(status_code=400, detail=reason)
    try:
        data, ctype, _final = _part_image_http_get(image_url)
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=502,
                            detail=f"دریافت تصویر ممکن نشد (خطای {exc.code} از سایت)")
    except Exception as exc:
        raise HTTPException(status_code=502,
                            detail="دریافت تصویر ممکن نشد: " + str(exc)[:150])
    if ctype and not ctype.split(";")[0].strip().lower().startswith("image/"):
        raise HTTPException(status_code=415, detail="فایل دریافتی تصویر نیست")
    mime = _detect_image_mime(data)
    if mime is None:
        raise HTTPException(status_code=415, detail="فایل دریافتی تصویر نیست")
    return data, mime


def _fetch_part_image_from_url(raw_url: str):
    """(data, mime, canonical_url) for a product-page URL. Persian errors."""
    if not raw_url or not str(raw_url).strip():
        raise HTTPException(status_code=400, detail="آدرس اینترنتی لازم است")
    url = _canonicalise_part_image_url(str(raw_url))
    parts = urllib.parse.urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HTTPException(status_code=400, detail="آدرس اینترنتی معتبر نیست")
    reason = _part_image_url_allowed(url)  # blocked hosts + LCSC allow-list
    if reason is not None:
        raise HTTPException(status_code=400, detail=reason)
    try:
        html_bytes, _ctype, _final = _part_image_http_get(url)
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=502,
                            detail=f"دریافت صفحه ممکن نشد (خطای {exc.code} از سایت)")
    except Exception as exc:
        raise HTTPException(status_code=502,
                            detail="دریافت صفحه ممکن نشد: " + str(exc)[:150])
    html = html_bytes.decode("utf-8", errors="replace")
    image_url = _extract_product_image_url(html, url)
    if not image_url:
        raise HTTPException(status_code=404,
                            detail="در این صفحه تصویری از قطعه پیدا نشد")
    data, mime = _download_part_image(image_url)
    raw_size = len(data)
    data, mime = _compress_part_image(data, mime)
    return data, mime, url, raw_size


def _part_snapshot(db: Session, part_id: str) -> dict:
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        return {}
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        return {}
    for part in data.get("parts", []) or []:
        if isinstance(part, dict) and str(part.get("id")) == str(part_id):
            return part
    return {}


def _store_part_image(db: Session, part_id: str, data: bytes, mime: str, source_url: str,
                      original_size: Optional[int] = None, actor: str = "",
                      source_label: str = "", record_event: bool = True,
                      edit_token: str = ""):
    """Upsert one image (fetching over an existing image replaces it).

    v3.7.0: the full image is written to MEDIA_DIR as a hashed file and
    only the thumbnail stays in SQLite, so inventory.db and its backups
    stay small with thousands of imaged parts. If the media folder is
    unwritable the bytes fall back to the legacy blob column rather
    than losing the image.
    """
    thumb, _thumb_mime = _make_part_image_thumb(data, mime)
    now = server_now().isoformat()
    try:
        file_name, sha = _media_write(data, mime)
        blob = b""
    except OSError:
        file_name, sha, blob = "", hashlib.sha256(data).hexdigest(), data
    # Existence + maintenance rechecked inside the write transaction:
    # a part deleted while the image was downloading must not leave
    # an orphan image row (audit A17).
    db.execute(text("BEGIN IMMEDIATE"))
    _check_no_maintenance(db, actor, edit_token)
    if not _part_exists_in_state(db, part_id):
        db.rollback()
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    row = db.query(PartImage).filter(PartImage.part_id == part_id).first()
    old_sha = row.sha256 if row is not None else ""
    had_image = row is not None
    if row is None:
        row = PartImage(part_id=part_id, image=blob, mime=mime, source_url=source_url,
                        thumb=thumb, file_name=file_name, sha256=sha,
                        size=len(data), created_at=now, updated_at=now)
        db.add(row)
    else:
        row.image = blob
        row.mime = mime
        row.source_url = source_url
        row.thumb = thumb
        row.file_name = file_name
        row.sha256 = sha
        row.size = len(data)
        row.updated_at = now
    if record_event and actor and old_sha != sha:
        part = _part_snapshot(db, part_id)
        verb = "جایگزین شد" if had_image else "اضافه شد"
        _insert_warehouse_logs(db, [_warehouse_event(
            actor, "edit", "part_image_edit" if had_image else "part_image_add",
            str(part.get("name") or part_id),
            f"تصویر قطعه {verb}"
            + ((" — منبع: " + source_label) if source_label else "")
            + ((" — کد انبار: " + str(part.get("stockCode")))
               if part.get("stockCode") else ""),
            entity_type="parts", entity_id=part_id, part_id=part_id,
            stock_code=str(part.get("stockCode") or ""))])
    db.commit()
    _publish_aux("image", part_id)
    if old_sha and old_sha != sha:
        _media_gc(db, [old_sha])
    orig = len(data) if original_size is None else int(original_size)
    return {"partId": part_id, "mime": mime, "size": len(data),
            "originalSize": orig, "compressed": orig > len(data),
            "sourceUrl": source_url, "hasThumb": thumb is not None,
            "thumbSize": len(thumb) if thumb else 0}


@app.get("/api/part-image/ids")
def list_part_image_ids(db: Session = Depends(get_db),
                        user: AuthUser = Depends(require_session)):
    """Ids of parts that have an image — the list view checks this set
    instead of firing one 404 thumb request per imageless part."""
    return {"ids": [pid for (pid,) in
                    db.query(PartImage.part_id).all()]}


@app.get("/api/part-image/{part_id}")
def get_part_image(part_id: str, request: Request, thumb: int = 0,
                   db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    row = db.query(PartImage).filter(PartImage.part_id == part_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="برای این قطعه تصویری ذخیره نشده است")
    mime = row.mime or "image/jpeg"
    if thumb and row.thumb:
        data = bytes(row.thumb)
        mime = _detect_image_mime(data) or mime
        etag = '"' + hashlib.sha256(data).hexdigest() + '"'
    else:
        data = _media_read(row)
        if not data:
            raise HTTPException(status_code=404, detail="برای این قطعه تصویری ذخیره نشده است")
        etag = '"' + (row.sha256 or hashlib.sha256(data).hexdigest()) + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304,
                        headers={"ETag": etag, "Cache-Control": "private, max-age=86400",
                                 "X-Content-Type-Options": "nosniff"})
    return Response(content=data, media_type=mime,
                    headers={"Cache-Control": "private, max-age=86400", "ETag": etag,
                             "X-Content-Type-Options": "nosniff"})


def _part_exists_in_state(db: Session, part_id: str) -> bool:
    """True when the part id is in the warehouse state (no orphan images)."""
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        return False
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        return False
    return any(isinstance(p, dict) and str(p.get("id")) == str(part_id)
               for p in data.get("parts", []))


# NB: /fetch must be registered BEFORE /{part_id}, or "fetch" would match the
# upload route's {part_id} and a JSON fetch would fail multipart validation.
@app.post("/api/part-image/fetch")
def fetch_part_image(payload: dict, db: Session = Depends(get_db),
                     user: AuthUser = Depends(require_session),
                     x_edit_token: Optional[str] = Header(None)):
    # v88: writing an image needs edit permission and a confirmed clock,
    # like every other write; and the part must exist first, so a fetch
    # never reaches the network for a part that is not in the warehouse.
    require_clock_ok(db)
    check_permission(db, user.username, "warehouse_full")
    part_id = str((payload or {}).get("partId") or "").strip()
    url = str((payload or {}).get("url") or "").strip()
    if not part_id:
        raise HTTPException(status_code=400, detail="شناسه قطعه لازم است")
    if not _part_exists_in_state(db, part_id):
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    data, mime, canonical, raw_size = _fetch_part_image_from_url(url)
    return _store_part_image(db, part_id, data, mime, canonical,
                             original_size=raw_size, actor=user.username,
                             source_label="لینک اینترنتی",
                             edit_token=x_edit_token or "")


@app.post("/api/part-image/{part_id}")
async def upload_part_image(part_id: str, file: UploadFile = File(...),
                            db: Session = Depends(get_db),
                            user: AuthUser = Depends(require_session),
                            x_edit_token: Optional[str] = Header(None)):
    # v88: writing an image needs edit permission and a confirmed clock,
    # like every other write; unknown parts are refused, never stored.
    require_clock_ok(db)
    check_permission(db, user.username, "warehouse_full")
    if not part_id:
        raise HTTPException(status_code=400, detail="شناسه قطعه لازم است")
    if not _part_exists_in_state(db, part_id):
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    data = await file.read(PART_IMAGE_MAX_BYTES + 1)
    if len(data) > PART_IMAGE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="حجم تصویر بیش از 5 مگابایت است")
    if not data:
        raise HTTPException(status_code=400, detail="فایل خالی است")
    ctype = (file.content_type or "").split(";")[0].strip().lower()
    if ctype and not ctype.startswith("image/"):
        raise HTTPException(status_code=415, detail="فقط فایل تصویری قابل بارگذاری است")
    mime = _detect_image_mime(data)
    if mime is None:
        raise HTTPException(status_code=415, detail="فقط فایل تصویری قابل بارگذاری است")
    raw_size = len(data)
    data, mime = _compress_part_image(data, mime)
    return _store_part_image(db, part_id, data, mime, "", original_size=raw_size,
                             actor=user.username, source_label="بارگذاری دستی",
                             edit_token=x_edit_token or "")


@app.delete("/api/part-image/{part_id}")
def delete_part_image(part_id: str, db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_session),
                      x_edit_token: Optional[str] = Header(None)):
    # v88: deleting an image is a write — edit permission + confirmed clock.
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_permission(db, user.username, "warehouse_full")
    _check_no_maintenance(db, user.username, x_edit_token)
    # Idempotent 200: deleting a missing image is not an error for the UI
    # (e.g. double-click, or an image already removed by another tab).
    row = db.query(PartImage).filter(PartImage.part_id == part_id).first()
    if row is None:
        return {"ok": True, "deleted": False}
    sha = row.sha256
    part = _part_snapshot(db, part_id)
    _insert_warehouse_logs(db, [_warehouse_event(
        user.username, "delete", "part_image_delete",
        str(part.get("name") or part_id),
        "تصویر قطعه حذف شد"
        + ((" — کد انبار: " + str(part.get("stockCode")))
           if part.get("stockCode") else ""),
        entity_type="parts", entity_id=part_id, part_id=part_id,
        stock_code=str(part.get("stockCode") or ""))])
    db.delete(row)
    db.commit()
    _publish_aux("image", part_id)
    _media_gc(db, [sha])
    return {"ok": True, "deleted": True}


def _prune_orphan_part_substitutes(db: Session, live_part_ids):
    """Delete substitute rows naming a part no longer in app_state."""
    if live_part_ids:
        db.query(PartSubstitute).filter(
            ~PartSubstitute.part_id.in_(live_part_ids)
            | ~PartSubstitute.substitute_id.in_(live_part_ids)
        ).delete(synchronize_session=False)
    else:
        db.query(PartSubstitute).delete(synchronize_session=False)


# ==== Substitute parts (v3.5.0 Stage A) ====
# One canonical row per unordered pair (PartSubstitute): the relation is
# symmetric, so a read for part X returns every row where X is in either
# column. Writes follow the part-image pattern — edit permission plus a
# confirmed clock, no edit lock (substitutes live in their own table, not
# in app_state, so they never touch the state version or the lock).
def _canonical_substitute_pair(a: str, b: str):
    """(low, high) for two different part ids, else None (self-pair)."""
    a, b = str(a), str(b)
    if a == b:
        return None
    return (a, b) if a < b else (b, a)


def _substitute_ids_for(db: Session, part_id: str):
    """Ids of every substitute of part_id, via either column of the pair."""
    rows = (db.query(PartSubstitute)
            .filter((PartSubstitute.part_id == part_id)
                    | (PartSubstitute.substitute_id == part_id)).all())
    out = []
    for r in rows:
        other = r.substitute_id if r.part_id == part_id else r.part_id
        if other not in out:
            out.append(other)
    return sorted(out)


def _substitute_details(db: Session, part_id: str):
    """Substitute parts of part_id with their identifying specs, or None
    when the part itself is not in the warehouse state."""
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        return None
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        return None
    parts = {str(p.get("id")): p for p in data.get("parts", [])
             if isinstance(p, dict) and p.get("id") is not None}
    if str(part_id) not in parts:
        return None
    ids = _substitute_ids_for(db, str(part_id))
    out = []
    for sid in ids:
        p = parts.get(sid)
        if p is None:
            continue  # orphan row (part deleted); pruned on the next save
        out.append({"id": str(p.get("id")), "stockCode": p.get("stockCode") or "",
                    "name": p.get("name") or "", "value": p.get("value") or "",
                    "unit": p.get("unit") or "",
                    # v3.5.0 Stage B: raw warehouse qty, so shortage surfaces
                    # can show each substitute's AVAILABLE stock next to the
                    # suggestion (frontend: availableOf() on the live part).
                    "qty": p.get("qty") or 0,
                    "attrs": p.get("attrs") or {}})
    out.sort(key=lambda d: (d["name"], d["stockCode"]))
    return out


def _substitute_map(db: Session):
    """Whole substitutes map in one call (v3.5.0 Stage B): part id ->
    substitute details, for every part that has >= 1 substitute. Shortage
    lists (feasibility, BOM, low-stock, aggregate orders) render from this
    single fetch instead of one request per row. Orphan rows (a part since
    deleted from the warehouse) are skipped, like _substitute_details."""
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        return {}
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        return {}
    parts = {str(p.get("id")): p for p in data.get("parts", [])
             if isinstance(p, dict) and p.get("id") is not None}
    neighbours = {}
    for r in db.query(PartSubstitute).all():
        a, b = str(r.part_id), str(r.substitute_id)
        neighbours.setdefault(a, []).append(b)
        neighbours.setdefault(b, []).append(a)
    out = {}
    for pid, ids in neighbours.items():
        if pid not in parts:
            continue
        details = []
        for sid in sorted(set(ids)):
            p = parts.get(sid)
            if p is None:
                continue
            details.append({"id": str(p.get("id")),
                            "stockCode": p.get("stockCode") or "",
                            "name": p.get("name") or "",
                            "value": p.get("value") or "",
                            "unit": p.get("unit") or "",
                            "qty": p.get("qty") or 0,
                            "attrs": p.get("attrs") or {}})
        if details:
            details.sort(key=lambda d: (d["name"], d["stockCode"]))
            out[pid] = details
    return out


@app.get("/api/parts/substitutes/map")
def list_all_part_substitutes(db: Session = Depends(get_db),
                              user: AuthUser = Depends(require_session)):
    return {"map": _substitute_map(db)}


@app.get("/api/parts/{part_id}/substitutes")
def list_part_substitutes(part_id: str, db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session)):
    details = _substitute_details(db, part_id)
    if details is None:
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    return {"partId": str(part_id), "substitutes": details,
            "count": len(details), "max": MAX_SUBSTITUTES_PER_PART}


@app.post("/api/parts/{part_id}/substitutes")
def add_part_substitute(part_id: str, payload: dict, db: Session = Depends(get_db),
                        user: AuthUser = Depends(require_session),
                        x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_permission(db, user.username, "warehouse_full")
    _check_no_maintenance(db, user.username, x_edit_token)
    sub_id = str(((payload or {}).get("substituteId") or "")).strip()
    if not sub_id:
        raise HTTPException(status_code=400, detail="شناسهٔ قطعهٔ جایگزین لازم است")
    pair = _canonical_substitute_pair(part_id, sub_id)
    if pair is None:
        raise HTTPException(status_code=400,
                            detail="یک قطعه نمی‌تواند جایگزین خودش باشد")
    if not _part_exists_in_state(db, part_id):
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    if not _part_exists_in_state(db, sub_id):
        raise HTTPException(status_code=404, detail="قطعهٔ جایگزین پیدا نشد")
    existing = (db.query(PartSubstitute)
                .filter(PartSubstitute.part_id == pair[0],
                        PartSubstitute.substitute_id == pair[1]).first())
    if existing is not None:
        raise HTTPException(status_code=400,
                            detail="این قطعه قبلاً به‌عنوان جایگزین اضافه شده است")
    if len(_substitute_ids_for(db, str(part_id))) >= MAX_SUBSTITUTES_PER_PART:
        raise HTTPException(
            status_code=400,
            detail="حداکثر 10 قطعهٔ جایگزین برای هر قطعه مجاز است")
    if len(_substitute_ids_for(db, sub_id)) >= MAX_SUBSTITUTES_PER_PART:
        raise HTTPException(
            status_code=400,
            detail="قطعهٔ جایگزین در حال حاضر 10 جایگزین دارد")
    db.add(PartSubstitute(part_id=pair[0], substitute_id=pair[1]))
    _pa, _pb = _part_snapshot(db, part_id), _part_snapshot(db, sub_id)
    _insert_warehouse_logs(db, [_warehouse_event(
        user.username, "add", "part_substitute_add",
        str(_pa.get("name") or part_id),
        "قطعهٔ جایگزین اضافه شد: «" + str(_pb.get("name") or sub_id) + "»"
        + ((" (" + str(_pb.get("stockCode")) + ")") if _pb.get("stockCode") else "")
        + " برای «" + str(_pa.get("name") or part_id) + "»",
        entity_type="parts", entity_id=str(part_id), part_id=str(part_id),
        stock_code=str(_pa.get("stockCode") or ""))])
    db.commit()
    _publish_aux("substitutes", part_id)
    return {"ok": True, "partId": str(part_id),
            "substitutes": _substitute_details(db, part_id)}


@app.delete("/api/parts/{part_id}/substitutes/{substitute_id}")
def remove_part_substitute(part_id: str, substitute_id: str,
                           db: Session = Depends(get_db),
                           user: AuthUser = Depends(require_session),
                           x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_permission(db, user.username, "warehouse_full")
    _check_no_maintenance(db, user.username, x_edit_token)
    pair = _canonical_substitute_pair(part_id, substitute_id)
    if pair is None:
        raise HTTPException(status_code=400,
                            detail="یک قطعه نمی‌تواند جایگزین خودش باشد")
    if not _part_exists_in_state(db, part_id):
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    row = (db.query(PartSubstitute)
           .filter(PartSubstitute.part_id == pair[0],
                   PartSubstitute.substitute_id == pair[1]).first())
    if row is None:
        raise HTTPException(status_code=404,
                            detail="این جایگزین برای این قطعه ثبت نشده است")
    _pa, _pb = _part_snapshot(db, part_id), _part_snapshot(db, substitute_id)
    _insert_warehouse_logs(db, [_warehouse_event(
        user.username, "delete", "part_substitute_delete",
        str(_pa.get("name") or part_id),
        "قطعهٔ جایگزین حذف شد: «" + str(_pb.get("name") or substitute_id) + "»"
        + " از «" + str(_pa.get("name") or part_id) + "»",
        entity_type="parts", entity_id=str(part_id), part_id=str(part_id),
        stock_code=str(_pa.get("stockCode") or ""))])
    db.delete(row)
    db.commit()
    _publish_aux("substitutes", part_id)
    return {"ok": True, "partId": str(part_id),
            "substitutes": _substitute_details(db, part_id)}


# ==== Excel export of parts lists (v87) ====
# POST /api/parts/export builds a real .xlsx server-side with openpyxl:
# SheetJS Community Edition (vendored in the frontend) cannot embed images,
# so the client-side exporters can only make CSV. The client POSTs the
# filtered part ids in display order plus the two pop-up options; the server
# re-reads fresh part data from the DB by id, so the file never depends on
# what the browser happened to hold — and pagination never matters, because
# the client sends the whole filtered set, not the visible page.
# Auth: any logged-in user who can see the list (require_session, NO admin
# gate). The license middleware still applies (402 when locked), like every
# other /api/* route.

_PARTS_EXPORT_MAX_IDS = 5000
_PARTS_EXPORT_MISSING_OPENPYXL = (
    "خروجی اکسل در دسترس نیست؛ کتابخانهٔ openpyxl نصب نشده است. "
    "لطفاً در server.bat گزینهٔ [6] (نصب وابستگی‌ها) را یک‌بار اجرا کنید "
    "و سرور را دوباره راه‌اندازی کنید.")
_PARTS_EXPORT_MISSING_PILLOW = (
    "درج تصویر در فایل اکسل در دسترس نیست؛ کتابخانهٔ Pillow نصب نشده است. "
    "لطفاً در server.bat گزینهٔ [6] (نصب وابستگی‌ها) را یک‌بار اجرا کنید "
    "و سرور را دوباره راه‌اندازی کنید.")
_PARTS_EXPORT_IMG_MAX_PX = 60  # embedded thumbnails are shown at most 60 px tall
_PARTS_EXPORT_IMG_MAX_W_PX = 120
_PARTS_EXPORT_IMG_ROW_PT = 45  # 60 px at 96 dpi ≈ 45 pt row height


# ---- Jalali calendar (port of the frontend's jalaali-js, MIT) ----
# The UI already carries this algorithm (index.html, toJalaali); the port
# below is a line-for-line translation so server-side dates (file name,
# «تاریخ خرید», «آخرین فعالیت») match the UI exactly. Verified against the
# frontend in node: 2026-03-21 -> 1405-01-01, 2026-12-04 -> 1405-09-13,
# 2025-03-21 -> 1404-01-01, 2024-03-20 -> 1403-01-01.
def _jal_div(a, b):
    # JS ~~(a/b): truncate toward zero (Python // floors instead).
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def _jal_mod(a, b):
    return a - _jal_div(a, b) * b


_JAL_BREAKS = [-61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635,
               2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178]


def _jal_cal(jy):
    bl = len(_JAL_BREAKS)
    gy = jy + 621
    leap_j = -14
    jp = _JAL_BREAKS[0]
    jump = 0
    for i in range(1, bl):
        jm = _JAL_BREAKS[i]
        jump = jm - jp
        if jy < jm:
            break
        leap_j += _jal_div(jump, 33) * 8 + _jal_div(_jal_mod(jump, 33), 4)
        jp = jm
    n = jy - jp
    leap_j += _jal_div(n, 33) * 8 + _jal_div(_jal_mod(n, 33) + 3, 4)
    if _jal_mod(jump, 33) == 4 and jump - n == 4:
        leap_j += 1
    leap_g = _jal_div(gy, 4) - _jal_div((_jal_div(gy, 100) + 1) * 3, 4) - 150
    march = 20 + leap_j - leap_g
    if jump - n < 6:
        n = n - jump + _jal_div(jump + 4, 33) * 33
    leap = _jal_mod(_jal_mod(n + 1, 33) - 1, 4)
    if leap == -1:
        leap = 4
    return {"leap": leap, "gy": gy, "march": march}


def _g2d(gy, gm, gd):
    d = (_jal_div((gy + _jal_div(gm - 8, 6) + 100100) * 1461, 4)
         + _jal_div(153 * _jal_mod(gm + 9, 12) + 2, 5) + gd - 34840408)
    d = d - _jal_div(_jal_div(gy + 100100 + _jal_div(gm - 8, 6), 100) * 3, 4) + 752
    return d


def _d2g(jdn):
    j = 4 * jdn + 139361631
    j = j + _jal_div(_jal_div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908
    i = _jal_div(_jal_mod(j, 1461), 4) * 5 + 308
    gd = _jal_div(_jal_mod(i, 153), 5) + 1
    gm = _jal_mod(_jal_div(i, 153), 12) + 1
    gy = _jal_div(j, 1461) - 100100 + _jal_div(8 - gm, 6)
    return {"gy": gy, "gm": gm, "gd": gd}


def _j2d(jy, jm, jd):
    r = _jal_cal(jy)
    return _g2d(r["gy"], 3, r["march"]) + (jm - 1) * 31 - _jal_div(jm, 7) * (jm - 7) + jd - 1


def _d2j(jdn):
    gy = _d2g(jdn)["gy"]
    jy = gy - 621
    r = _jal_cal(jy)
    jdn1f = _g2d(gy, 3, r["march"])
    k = jdn - jdn1f
    if k >= 0:
        if k <= 185:
            return {"jy": jy, "jm": 1 + _jal_div(k, 31), "jd": _jal_mod(k, 31) + 1}
        k -= 186
    else:
        jy -= 1
        k += 179
        if r["leap"] == 1:
            k += 1
    return {"jy": jy, "jm": 7 + _jal_div(k, 30), "jd": _jal_mod(k, 30) + 1}


def _to_jalali(gy, gm, gd):
    return _d2j(_g2d(gy, gm, gd))


def _jalali_month_length(jy, jm):
    if jm <= 6:
        return 31
    if jm <= 11:
        return 30
    return 30 if _jal_cal(jy)["leap"] == 0 else 29


def _parts_export_fa_num(value):
    """Identity since 3.6.0: Excel/CSV exports use Latin digits."""
    return str(value)


def _parts_export_jalali(gy, gm, gd):
    j = _to_jalali(gy, gm, gd)
    return _parts_export_fa_num(f"{j['jy']}/{j['jm']:02d}/{j['jd']:02d}")


def _parts_export_jalali_dash(dt):
    j = _to_jalali(dt.year, dt.month, dt.day)
    return _parts_export_fa_num(f"{j['jy']:04d}-{j['jm']:02d}-{j['jd']:02d}")


def _parts_export_normalize_date(raw):
    """Gregorian ISO (yyyy-mm-dd) from a stored buyDate, or ''.

    Legacy rows may hold a Jalali slash date (with Persian digits); those
    are converted, like the frontend's toISODateLoose.
    """
    if not raw:
        return ""
    s = str(raw).strip()
    for fa, en in zip("۰۱۲۳۴۵۶۷۸۹", "0123456789"):
        s = s.replace(fa, en)
    for ar, en in zip("٠١٢٣٤٥٦٧٨٩", "0123456789"):
        s = s.replace(ar, en)
    m = re.match(r"^(\d{4})[/\-.\s](\d{1,2})[/\-.\s](\d{1,2})$", s)
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if mo < 1 or mo > 12 or d < 1:
        return ""
    if y >= 1500:
        try:
            datetime(y, mo, d)
        except ValueError:
            return ""
        return f"{y:04d}-{mo:02d}-{d:02d}"
    if y < 1200 or d > _jalali_month_length(y, mo):
        return ""
    g = _d2g(_j2d(y, mo, d))
    return f"{g['gy']:04d}-{g['gm']:02d}-{g['gd']:02d}"


def _parts_export_sheet_title(list_name):
    title = re.sub(r"[\[\]:*?/\\]", "", str(list_name or "قطعات")).strip() or "قطعات"
    return title[:31]


def _parts_export_file_name(list_name, now):
    safe = re.sub(r'[\\/:*?"<>|]', "", str(list_name or "قطعات")).strip()
    safe = re.sub(r"\s+", " ", safe) or "قطعات"
    return f"{safe[:40]}-{_parts_export_jalali_dash(now)}.xlsx"


# ---- part data helpers (mirror the frontend's display values) ----
def _parts_export_tree_path(tree, location_id):
    if not location_id:
        return ""
    by_id = {str(n.get("id")): n for n in (tree or []) if isinstance(n, dict)}
    names = []
    seen = set()
    cur = by_id.get(str(location_id))
    while cur is not None and str(cur.get("id")) not in seen:
        seen.add(str(cur.get("id")))
        names.append(str(cur.get("name") or ""))
        parent = cur.get("parentId")
        cur = by_id.get(str(parent)) if parent else None
    return " / ".join(reversed([n for n in names if n]))


def _parts_export_project_label(payload, ref):
    if not ref:
        return ""
    ref = str(ref)
    if ref.startswith("prj:"):
        pr = next((p for p in payload.get("projects", [])
                   if isinstance(p, dict) and str(p.get("id")) == ref[4:]), None)
        return ("🚀 " + str(pr.get("name"))) if pr else ""
    if ref.startswith("grp:"):
        groups = payload.get("prjGroups", []) or []
        by_id = {str(g.get("id")): g for g in groups if isinstance(g, dict)}
        node = by_id.get(ref[4:])
        if node is None:
            return ""
        names = []
        seen = set()
        while node is not None and str(node.get("id")) not in seen:
            seen.add(str(node.get("id")))
            names.append(str(node.get("name") or ""))
            parent = node.get("parentId")
            node = by_id.get(str(parent)) if parent else None
        return "📁 " + " / ".join(reversed([n for n in names if n]))
    return ""


def _parts_export_reserved(payload, part_id):
    total = 0
    for row in payload.get("reservations", []) or []:
        if (isinstance(row, dict) and str(row.get("partId")) == str(part_id)
                and row.get("status") != "pending"):
            try:
                total += float(row.get("qty") or 0)
            except (TypeError, ValueError):
                pass
    return total


def _parts_export_num(value):
    """int/float for a numeric cell, or '' when the field is absent."""
    if value is None or value == "":
        return ""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    return int(num) if num == int(num) else num


def _parts_export_idle_activity(logs):
    """partId -> latest usage datetime, mirroring the frontend's idleIsUsage
    + idleActivityMap: in/out/add count; delete never; edit counts only when
    the details are empty or mention a quantity change ('تعداد:')."""
    activity = {}
    for row in logs or []:
        if not isinstance(row, dict):
            continue
        part_id = row.get("partId")
        if not part_id:
            continue
        action = row.get("action")
        if action in ("in", "out", "add"):
            usage = True
        elif action == "delete":
            usage = False
        elif action == "edit":
            details = str(row.get("details") or "")
            usage = (not details) or ("تعداد:" in details)
        else:
            usage = True
        if not usage:
            continue
        ts = row.get("ts")
        if not ts:
            continue
        try:
            moment = _parse_history_ts(ts)
        except Exception:
            continue
        if part_id not in activity or moment > activity[part_id]:
            activity[part_id] = moment
    return activity


def _idle_activity_map(db: Session) -> dict:
    """partId -> latest usage datetime, one indexed GROUP BY (v3.7.0).

    Same predicate as _parts_export_idle_activity: in/out/add count;
    delete never; edit counts only when details are empty or mention a
    quantity change; anything else counts.
    """
    rows = (db.query(WarehouseLog.part_id, func.max(WarehouseLog.ts_utc))
            .filter(WarehouseLog.part_id != "",
                    WarehouseLog.action != "delete",
                    or_(WarehouseLog.action != "edit",
                        WarehouseLog.payload.like('%"details": ""%'),
                        WarehouseLog.payload.like("%تعداد:%")))
            .group_by(WarehouseLog.part_id).all())
    activity = {}
    for part_id, epoch in rows:
        if not part_id or epoch is None:
            continue
        activity[str(part_id)] = datetime.fromtimestamp(
            float(epoch), tz=timezone.utc).replace(tzinfo=None)
    return activity


def _parts_export_idle_base(part, activity):
    """Newest of «تاریخ خرید» and the last warehouse record (idleBaseMs)."""
    base = None
    iso = _parts_export_normalize_date(part.get("buyDate"))
    if iso:
        try:
            base = datetime.strptime(iso, "%Y-%m-%d")
        except ValueError:
            base = None
    last = activity.get(str(part.get("id")))
    if last is not None and (base is None or last > base):
        base = last
    return base


def _parts_export_age_text(base, now):
    days = max(0, (now - base).days)
    if days < 31:
        return _parts_export_fa_num(days) + " روز"
    months = int(days / 30.44)
    years, mo = divmod(months, 12)
    if not years:
        return _parts_export_fa_num(mo) + " ماه"
    text = _parts_export_fa_num(years) + " سال"
    if mo:
        text += " و " + _parts_export_fa_num(mo) + " ماه"
    return text


# Canonical "all attributes" columns: the COLS list the UI shows, plus every
# other field a part record can carry (price, lowMin, note, links), plus the
# computed stock columns the UI derives. `qty` here is the on-hand quantity;
# in visible mode the same key means what the list shows (available, except
# the low-stock list, where it means on-hand — see _parts_export_cell).
_PARTS_EXPORT_ALL_COLUMNS = [
    ("name", "نام"),
    ("image", "تصویر"),
    ("stockCode", "کد انبار"),
    ("value", "مقدار"),
    ("qty", "تعداد"),
    ("available", "موجودی قابل دسترس"),
    ("reserved", "رزرو شده"),
    ("unit", "واحد"),
    ("category", "گروه"),
    ("pallet", "پالت"),
    ("project", "پروژه مرتبط"),
    ("source", "فروشگاه"),
    ("buyDate", "تاریخ خرید"),
    ("price", "قیمت"),
    ("lowMin", "حد هشدار"),
    ("note", "یادداشت"),
    ("imgLink", "لینک LCSC"),
    ("imgLink2", "لینک دوم"),
    ("mouserPrice", "قیمت Mouser"),
    ("mouserStock", "موجودی در Mouser"),
]
_PARTS_EXPORT_KNOWN_KEYS = ({k for k, _ in _PARTS_EXPORT_ALL_COLUMNS}
                            | {"avail", "lastUse", "idle"})
_PARTS_EXPORT_COL_WIDTHS = {
    "name": 32, "image": 14, "stockCode": 16, "value": 18, "qty": 10,
    "available": 14, "reserved": 10, "unit": 10, "category": 24, "pallet": 16,
    "project": 20, "source": 16, "buyDate": 14, "price": 12, "lowMin": 10,
    "note": 30, "imgLink": 30, "imgLink2": 30, "lastUse": 18, "idle": 12,
    "avail": 14, "mouserPrice": 16, "mouserStock": 16,
}


def _mouser_export_info(ctx, part):
    """Today's (Tehran) Mouser info for a part: daily-cache row first,
    then the part's own stored cache when it is still fresh today.
    Yesterday's values never export as current."""
    cache = ctx.get("mouser_cache") or {}
    stored = part.get("mouser") if isinstance(part.get("mouser"), dict) \
        else {}
    mpn = (stored.get("manufacturerPartNumber")
           or part.get("partNumber") or "")
    mfr = stored.get("manufacturer") or ""
    for key in (_mouser_cache_key(part.get("imgLink2") or "", mpn, mfr),
                _mouser_cache_key("", mpn, mfr)):
        if key in cache:
            return cache[key]
    fetched = str(stored.get("fetchedAt") or "")
    try:
        when = datetime.fromisoformat(fetched.replace("Z", ""))
    except ValueError:
        return None
    if (when + TEHRAN_OFFSET).date().isoformat() != _mouser_tehran_date():
        return None
    return stored


def _parts_export_cell(ctx, key, part):
    pid = str(part.get("id"))
    if key == "image":
        return ""  # the image goes in as a drawing; the cell stays blank
    if key.startswith("attr:"):
        value = (part.get("attrs") or {}).get(key[5:], "")
        if value is None:
            return ""
        return value if isinstance(value, (str, int, float, bool)) else str(value)
    if key == "name":
        return part.get("name") or ""
    if key == "stockCode":
        return part.get("stockCode") or ""
    if key == "value":
        return part.get("value") or ""
    if key == "qty":
        # Visible mode mirrors the list: the main / unassigned / idle /
        # pallet lists show the available quantity, the low-stock list the
        # on-hand one. All-attributes mode always uses on-hand here, with
        # «موجودی قابل دسترس» as its own column.
        return ctx["available"][pid] if ctx["qty_means_available"] else ctx["onhand"][pid]
    if key in ("avail", "available"):
        return ctx["available"][pid]
    if key == "reserved":
        return ctx["reserved"][pid]
    if key == "unit":
        return part.get("unit") or ""
    if key == "category":
        return _parts_export_tree_path(ctx["tree"], part.get("locationId"))
    if key == "pallet":
        return ctx["pallets"].get(str(part.get("palletId") or ""), "")
    if key == "project":
        return _parts_export_project_label(ctx["payload"], part.get("projectRef"))
    if key == "source":
        return part.get("source") or ""
    if key == "buyDate":
        iso = _parts_export_normalize_date(part.get("buyDate"))
        if not iso:
            return ""
        y, m, d = (int(x) for x in iso.split("-"))
        return _parts_export_jalali(y, m, d)
    if key == "price":
        return _parts_export_num(part.get("price"))
    if key == "lowMin":
        return _parts_export_num(part.get("lowMin"))
    if key == "note":
        return part.get("note") or ""
    if key == "imgLink":
        return part.get("imgLink") or ""
    if key == "imgLink2":
        return part.get("imgLink2") or ""
    if key in ("mouserPrice", "mouserStock"):
        info = _mouser_export_info(ctx, part)
        if not info:
            return ""
        if key == "mouserStock":
            stock = info.get("stock")
            return stock if isinstance(stock, (int, float)) else ""
        price = info.get("price")
        if not isinstance(price, (int, float)):
            return ""
        symbols = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}
        cur = str(info.get("currency") or "")
        return "%s%s" % (symbols.get(cur, (cur + " ") if cur else ""),
                         ("%.4f" % price).rstrip("0").rstrip("."))
    if key == "lastUse":
        base = ctx["idle_base"].get(pid)
        if base is None:
            return ""
        # Server time is UTC; the UI shows the same instant in browser-local
        # time, so the clock time can differ by the user's timezone offset.
        return (_parts_export_jalali(base.year, base.month, base.day)
                + " - " + _parts_export_fa_num(f"{base.hour:02d}:{base.minute:02d}"))
    if key == "idle":
        base = ctx["idle_base"].get(pid)
        if base is None:
            return ""
        return _parts_export_age_text(base, ctx["now"])
    return ""


def _parts_export_xl_image(data):
    """openpyxl Image scaled to fit 60 px tall (thumb bytes are ≤200 px),
    or None when the bytes cannot be decoded."""
    if _XLImage is None or _PILImage is None:
        return None
    import io
    try:
        with _PILImage.open(io.BytesIO(data)) as im:
            w, h = im.size
    except Exception:
        return None
    if not w or not h:
        return None
    scale = min(1.0, _PARTS_EXPORT_IMG_MAX_PX / h,
                _PARTS_EXPORT_IMG_MAX_W_PX / w)
    try:
        img = _XLImage(io.BytesIO(data))
    except Exception:
        return None
    img.width = max(1, int(w * scale))
    img.height = max(1, int(h * scale))
    return img


def _parts_export_build(columns, rows, images, list_name, image_col_idx):
    """(xlsx bytes, embedded image count). v3.8.26: same structure as
    every other export — title row, export date + record count,
    styled header row, freeze panes, auto-filter, RTL."""
    import io
    from openpyxl.styles import Alignment as _XLAlign
    from openpyxl.styles import Font as _XLFont2
    from openpyxl.styles import PatternFill as _XLFill
    wb = _openpyxl.Workbook()
    ws = wb.active
    ws.title = _parts_export_sheet_title(list_name)
    ws.sheet_view.rightToLeft = True
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_setup.orientation = "landscape"
    now = server_now()
    ws.append([list_name])
    ws["A1"].font = _XLFont2(name="Calibri", size=14, bold=True)
    ws.append(["تاریخ خروجی: " + _parts_export_jalali(
        now.year, now.month, now.day) + f" - {now.hour:02d}:{now.minute:02d}",
        "تعداد رکورد: " + str(len(rows))])
    ws.append(["ردیف"] + [label for _, label in columns])
    head_font = _XLFont2(name="Calibri", size=11, bold=True, color="FFFFFF")
    head_fill = _XLFill("solid", fgColor="2F5597")
    center = _XLAlign(horizontal="center", vertical="center", wrap_text=True)
    for cell in ws[3]:
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = center
    ws.column_dimensions[_xl_col_letter(1)].width = 7
    for i, (key, _label) in enumerate(columns):
        ws.column_dimensions[_xl_col_letter(i + 2)].width = \
            _PARTS_EXPORT_COL_WIDTHS.get(key, 18)
    for ri, row in enumerate(rows):
        ws.append([ri + 1] + list(row))
    embedded = 0
    if image_col_idx is not None:
        col_letter = _xl_col_letter(image_col_idx + 2)  # +1 for the «ردیف» column
        for row_idx, (data, _mime) in images.items():
            img = _parts_export_xl_image(data)
            if img is None:
                continue
            excel_row = row_idx + 4  # title + date/count + header rows
            ws.add_image(img, f"{col_letter}{excel_row}")
            ws.row_dimensions[excel_row].height = _PARTS_EXPORT_IMG_ROW_PT
            embedded += 1
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = "A3:%s3" % _xl_col_letter(len(columns) + 1)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), embedded


@app.post("/api/parts/export")
def export_parts_xlsx(payload: dict, db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_session)):
    """Export a parts list as a real .xlsx file.

    Request JSON: {"partIds": [...ids in display order...],
    "listName": "قطعات", "view": "parts"|"low"|"unas"|"idle"|"pallet",
    "columns": "visible"|"all",
    "visibleColumns": [{"key": ..., "label": ...}] (visible mode only),
    "includeImages": false}. The server re-reads fresh part data from the
    DB by id; unknown ids are rejected (400). Response: the .xlsx bytes with
    Content-Disposition attachment and a Persian filename
    «<list>-<Jalali date>.xlsx», plus X-Parts-Exported / X-Images-Embedded.
    """
    if _openpyxl is None:
        raise HTTPException(status_code=503,
                            detail=_PARTS_EXPORT_MISSING_OPENPYXL)
    body = payload or {}
    part_ids = body.get("partIds")
    if not isinstance(part_ids, list) or not part_ids:
        raise HTTPException(
            status_code=400,
            detail="فهرست قطعه‌ها خالی است؛ قطعه‌ای برای خروجی نیست")
    if len(part_ids) > _PARTS_EXPORT_MAX_IDS:
        raise HTTPException(
            status_code=400,
            detail="تعداد قطعه‌ها برای یک خروجی بیش از حد مجاز است (حداکثر "
                   f"{_parts_export_fa_num(_PARTS_EXPORT_MAX_IDS)} قطعه)")
    # v88: one row per requested id occurrence — the client sends the whole
    # filtered list, and a warehouse can hold several rows sharing one id
    # (duplicate test parts). Collapsing them here silently dropped rows.
    ids = []
    for pid in part_ids:
        if not isinstance(pid, str) or not pid.strip():
            raise HTTPException(status_code=400,
                                detail="شناسهٔ قطعه نامعتبر است")
        ids.append(pid)
    view = str(body.get("view") or "parts")
    if view not in ("parts", "low", "unas", "idle", "pallet"):
        raise HTTPException(status_code=400, detail="نوع فهرست نامعتبر است")
    mode = str(body.get("columns") or "visible")
    if mode not in ("visible", "all"):
        raise HTTPException(status_code=400, detail="نوع ستون‌ها نامعتبر است")
    include_images = bool(body.get("includeImages"))
    if include_images and (_XLImage is None or _PILImage is None):
        raise HTTPException(status_code=503,
                            detail=_PARTS_EXPORT_MISSING_PILLOW)
    list_name = str(body.get("listName") or "قطعات")
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        data = {}
    by_id = {str(p.get("id")): p for p in data.get("parts", [])
             if isinstance(p, dict)}
    missing = list(dict.fromkeys(pid for pid in ids if pid not in by_id))
    if missing:
        shown = "، ".join(missing[:5])
        raise HTTPException(
            status_code=400,
            detail=f"شناسهٔ قطعه در انبار پیدا نشد: {shown}")
    parts = [by_id[pid] for pid in ids]
    if mode == "visible":
        raw_cols = body.get("visibleColumns")
        if not isinstance(raw_cols, list) or not raw_cols:
            raise HTTPException(status_code=400,
                                detail="ستون‌های نمایشی مشخص نشده‌اند")
        columns = []
        for col in raw_cols:
            if not isinstance(col, dict):
                raise HTTPException(status_code=400, detail="ستون نامعتبر است")
            key = str(col.get("key") or "")
            label = str(col.get("label") or "").strip()
            if key not in _PARTS_EXPORT_KNOWN_KEYS and not key.startswith("attr:"):
                raise HTTPException(status_code=400,
                                    detail=f"ستون نامعتبر: {key}")
            if not label or len(label) > 80:
                raise HTTPException(status_code=400,
                                    detail="برچسب ستون نامعتبر است")
            if key == "image" and not include_images:
                continue  # the image column only exists when images embed
            columns.append((key, label))
        # v88: the same column twice exports twice — keep the first
        # occurrence, preserve order.
        seen_keys = set()
        deduped = []
        for key, label in columns:
            if key in seen_keys:
                continue
            seen_keys.add(key)
            deduped.append((key, label))
        columns = deduped
        if not columns:
            raise HTTPException(status_code=400,
                                detail="ستونی برای خروجی انتخاب نشده است")
        # v88: asking for images without an image column (the low-stock
        # list has none) used to export zero images — append the column
        # instead of failing or silently dropping the pictures.
        if include_images and not any(k == "image" for k, _ in columns):
            columns.append(("image", "تصویر"))
    else:
        columns = [(k, lbl) for k, lbl in _PARTS_EXPORT_ALL_COLUMNS
                   if include_images or k != "image"]
        if view == "idle":
            columns += [("lastUse", "آخرین فعالیت"), ("idle", "مدت رکود")]
        attr_keys = set()
        for part in parts:
            attrs = part.get("attrs")
            if isinstance(attrs, dict):
                attr_keys.update(k for k in attrs if k)
        columns += [("attr:" + k, k) for k in sorted(attr_keys)]
    now = server_now()
    tree = data.get("tree", []) or []
    pallets = {str(p.get("id")): str(p.get("name") or "")
               for p in data.get("pallets", []) if isinstance(p, dict)}
    reserved, available, onhand = {}, {}, {}
    for part in parts:
        pid = str(part.get("id"))
        res = _parts_export_reserved(data, pid)
        reserved[pid] = res
        try:
            qty = float(part.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0
        onhand[pid] = qty
        available[pid] = max(0, qty - res)
    idle_base = {}
    if ((mode == "visible"
         and any(k in ("lastUse", "idle") for k, _ in columns))
            or (mode == "all" and view == "idle")):
        activity = _idle_activity_map(db)
        idle_base = {str(p.get("id")): _parts_export_idle_base(p, activity)
                     for p in parts}
    mouser_cache = {}
    if any(k in ("mouserPrice", "mouserStock") for k, _ in columns):
        mouser_cache = _mouser_cache_get(
            db, [row[0] for row in db.query(
                MouserDailyCache.cache_key).filter(
                    MouserDailyCache.tehran_date
                    == _mouser_tehran_date()).all()])
    ctx = {"payload": data, "tree": tree, "pallets": pallets,
           "reserved": reserved, "available": available, "onhand": onhand,
           "idle_base": idle_base, "now": now,
           "mouser_cache": mouser_cache,
           "qty_means_available": mode == "visible" and view != "low"}
    rows = [[_parts_export_cell(ctx, key, part) for key, _ in columns]
            for part in parts]
    images = {}
    image_col_idx = None
    if include_images:
        image_col_idx = next((i for i, (k, _) in enumerate(columns)
                              if k == "image"), None)
        if image_col_idx is not None:
            # A part id may occur on several rows (duplicate ids): the
            # image belongs on every row with that id.
            pos = {}
            for i, pid in enumerate(ids):
                pos.setdefault(pid, []).append(i)
            wanted = [pid for pid in ids]
            # Thumbnails only: loading every full image into RAM to embed
            # thumbs was the export memory bomb at thousands of parts.
            for row in db.query(PartImage.part_id, PartImage.thumb,
                                PartImage.mime, PartImage.file_name,
                                PartImage.image).filter(
                    PartImage.part_id.in_(wanted)).all():
                blob = row.thumb or _media_read(row)
                if blob:
                    for i in pos.get(row.part_id, []):
                        images[i] = (blob, row.mime or "image/jpeg")
    content, embedded = _parts_export_build(columns, rows, images, list_name,
                                            image_col_idx)
    filename = _parts_export_file_name(list_name, now)
    disposition = ("attachment; filename=\"parts.xlsx\"; filename*=UTF-8''"
                   + urllib.parse.quote(filename))
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disposition,
                 "X-Parts-Exported": str(len(parts)),
                 "X-Images-Embedded": str(embedded)})



# ==== Stock deduction requests (درخواست کسر قطعه) ====
def _stock_request_stock(payload, part_id):
    """(on-hand qty, available qty) read from the live state, like availableOf().

    Float-safe (v88): part quantities and request quantities are floats.
    """
    part = next((p for p in (payload or {}).get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == str(part_id)), None)
    if not part:
        return None, None
    try:
        qty = float(part.get("qty") or 0)
    except (TypeError, ValueError):
        qty = 0.0
    reserved = 0.0
    for row in (payload or {}).get("reservations", []):
        if isinstance(row, dict) and str(row.get("partId")) == str(part_id) \
                and row.get("status") != "pending":
            try:
                reserved += float(row.get("qty") or 0)
            except (TypeError, ValueError):
                pass
    return qty, max(0.0, qty - reserved)


def _fmt_qty(value):
    """Quantity for Persian messages: 2 not 2.0, 2.5 stays 2.5 (v88)."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if f == int(f):
        return str(int(f))
    return str(f)


def _warehouse_event(actor, action, action_type, part_name, details,
                     entity_type=None, entity_id=None, part_id=None,
                     stock_code="", qty=None, qty_before=None, qty_after=None,
                     delta=None, source="", supplier="", project="",
                     note="", purchase_order_code="", buy_date="",
                     exit_date="", event_status="", changes=None,
                     price=None, purchase_link=""):
    """One structured warehouse event row (v3.8.14 shape)."""
    return {"id": secrets.token_urlsafe(18),
            "ts": server_now().isoformat() + "Z", "user": actor,
            "action": action, "actionType": action_type,
            "entityType": entity_type, "entityId": entity_id,
            "partId": part_id, "partName": part_name,
            "stockCode": stock_code or "", "qty": qty,
            "qtyBefore": qty_before, "qtyAfter": qty_after, "delta": delta,
            "source": source or "", "supplier": supplier or "",
            "project": project or "", "note": note or "",
            "purchaseOrderCode": purchase_order_code or "",
            "buyDate": buy_date or "", "exitDate": exit_date or "",
            "eventStatus": event_status or "", "price": price,
            "purchaseLink": purchase_link or "",
            "changes": changes or [], "details": details}


def _append_request_event(data, row, actor, details, action=None,
                          action_type=None, event_status="", changes=None,
                          qty_before=None, qty_after=None, delta=None):
    """Write one warehouse event for a request lifecycle action.

    v3.8.14: deduct and supply requests are distinct kinds (supply rows
    used to badge as «درخواست کسر»), and cancel/reject carry an explicit
    eventStatus so only they render struck through.
    """
    kind = "supply_request" if getattr(row, "kind", None) == "supply" else "part_request"
    logs = data.setdefault("logs", [])
    _unreg = bool(getattr(row, "is_unregistered", 0)) or not row.part_id
    logs.append(_warehouse_event(
        actor, action or kind, action_type or kind, row.part_name, details,
        entity_type="stock_requests" if _unreg else "parts",
        entity_id=str(row.id) if _unreg else row.part_id,
        part_id=row.part_id or None,
        stock_code=getattr(row, "part_code", ""), qty=row.qty,
        qty_before=qty_before, qty_after=qty_after, delta=delta,
        project=row.project_name, note=row.note,
        event_status=event_status, changes=changes))
    trim_state_payload(data)


# v3.8.1: batches/reservations/aggOrders live in state_collections.
_STATE_COLLECTIONS = ("batches", "reservations", "aggOrders")


def _collection_hash(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _store_state_collections(db, data):
    """Move the three collections out of `data` into their table.

    Only changed rows are written (hash multiset diff), so a normal
    save that touches one batch writes one row, not thousands.
    """
    if not isinstance(data, dict):
        return
    for name in _STATE_COLLECTIONS:
        items = data.get(name)
        if not isinstance(items, list):
            continue
        new_payloads = [json.dumps(it) if isinstance(it, dict)
                        else json.dumps(it) for it in items]
        existing = (db.query(StateCollectionItem.id,
                             StateCollectionItem.payload_hash,
                             StateCollectionItem.seq)
                    .filter(StateCollectionItem.collection == name).all())
        by_hash = {}
        for row_id, row_hash, row_seq in existing:
            by_hash.setdefault(row_hash, []).append((row_id, row_seq))
        kept = set()
        seq_updates = []
        for seq, payload in enumerate(new_payloads):
            h = _collection_hash(payload)
            bucket = by_hash.get(h)
            if bucket:
                row_id, row_seq = bucket.pop()
                kept.add(row_id)
                if row_seq != seq:
                    seq_updates.append({"id": row_id, "seq": seq})
            else:
                item = items[seq]
                db.add(StateCollectionItem(
                    collection=name, seq=seq,
                    item_id=str(item.get("id") or "")
                    if isinstance(item, dict) else "",
                    payload_hash=h, payload=payload))
        if seq_updates:
            db.bulk_update_mappings(StateCollectionItem, seq_updates)
        stale = [row_id for row_id, _h, _s in existing
                 if row_id not in kept]
        if stale:
            (db.query(StateCollectionItem)
             .filter(StateCollectionItem.id.in_(stale))
             .delete(synchronize_session=False))
        data[name] = []
    db.flush()


def _merge_state_collections(db, data):
    """Merge table collections back into a state dict (load path).

    A non-empty list still inside the blob (pre-3.8.1 DB, restored old
    backup) wins and is migrated on the next save.
    """
    if not isinstance(data, dict):
        return data
    for name in _STATE_COLLECTIONS:
        if isinstance(data.get(name), list) and data[name]:
            continue
        rows = (db.query(StateCollectionItem.payload)
                .filter(StateCollectionItem.collection == name)
                .order_by(StateCollectionItem.seq,
                          StateCollectionItem.id).all())
        data[name] = [json.loads(r[0]) for r in rows]
    return data


def _state_raw(db, data) -> str:
    """Serialize state for app_state.data, moving pending log rows into
    warehouse_logs (v3.7.0). Every endpoint that writes state.data must
    go through here or its appended events would sit in the blob."""
    pending = data.get("logs") if isinstance(data, dict) else None
    if isinstance(pending, list) and pending:
        _insert_warehouse_logs(db, [r for r in pending
                                    if isinstance(r, dict)], dedupe=True)
    if isinstance(data, dict):
        data["logs"] = []
        trim_state_payload(data)
        # v3.8.21: delta for the SSE event, computed while the old
        # blob/collections are still stored (see _stash_pending_changes).
        _stash_pending_changes(db, data)
        _store_state_collections(db, data)
    return json.dumps(data)


def _load_state_payload(db):
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="داده‌های انبار نامعتبر است")
    if isinstance(data, dict) and not isinstance(data.get("logs"), list):
        # v3.7.0: logs live in warehouse_logs; data["logs"] is only the
        # pending buffer server endpoints append to before saving.
        data["logs"] = []
    if isinstance(data, dict):
        _merge_state_collections(db, data)
    return state, data


def _request_kind_label(row):
    """«درخواست تامین» for a supply request, «درخواست کسر» otherwise —
    audit/event text must name the kind that was actually filed."""
    return "درخواست تامین" if getattr(row, "kind", None) == "supply" else "درخواست کسر"


def _parse_approval_history(raw) -> list:
    try:
        arr = json.loads(raw or "[]")
        return arr if isinstance(arr, list) else []
    except (TypeError, ValueError):
        return []


def _build_po_map_for_requests(db: Session, rids: list, is_admin=False) -> dict:
    """Latest PurchaseOrder mapped by supply_request_id for user tracking views."""
    clean_ids = [int(x) for x in rids if x is not None]
    if not clean_ids:
        return {}
    pos = (db.query(PurchaseOrder)
           .filter(PurchaseOrder.supply_request_id.in_(clean_ids))
           .order_by(PurchaseOrder.id.desc())
           .all())
    out = {}
    for po in pos:
        if po.supply_request_id and po.supply_request_id not in out:
            row = _purchase_order_row(po)
            if not is_admin:
                # v3.8.42: amount/purchase link are admin-only (same
                # rule as part history); requesters/supervisors track
                # status/code/qty/dates, never the money or link.
                row["price"] = None
                row["link"] = ""
                row["chosenLink"] = ""
            out[po.supply_request_id] = row
    return out


def _stock_figures_map(payload):
    """{part_id: (on-hand, available)} for every part, in ONE pass.

    _stock_request_stock rescans all parts + all reservations for each
    request row, so a list endpoint cost O(rows x (parts+reservations))
    — with thousands of parts that dominated the tracking/desk feeds
    (3.8.24 stage B). List endpoints build this map once instead; the
    per-row helper stays for single-row responses."""
    reserved = {}
    for row in (payload or {}).get("reservations", []):
        if isinstance(row, dict) and row.get("status") != "pending":
            try:
                qty = float(row.get("qty") or 0)
            except (TypeError, ValueError):
                continue
            key = str(row.get("partId"))
            reserved[key] = reserved.get(key, 0.0) + qty
    out = {}
    for part in (payload or {}).get("parts", []):
        if not isinstance(part, dict):
            continue
        try:
            qty = float(part.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0.0
        out[str(part.get("id"))] = (qty, max(0.0, qty - reserved.get(str(part.get("id")), 0.0)))
    return out


def _stock_request_rows(rows, payload=None, po_map=None, is_admin=True):
    """List form of _stock_request_row with the stock map built once."""
    stock_map = _stock_figures_map(payload) if payload else None
    return [_stock_request_row(r, payload, po_map=po_map, stock_map=stock_map, is_admin=is_admin)
            for r in rows]


def _stock_request_row(r, payload=None, po_map=None, stock_map=None, is_admin=True):
    """JSON view for the requests window; timestamps are server-time ISO UTC.

    Stock figures come from the *current* state, not from the request snapshot,
    so the approver always sees what is actually on hand and available now.
    """
    def stamp(value):
        return value.isoformat() + "Z" if value else ""
    if stock_map is not None:
        stock, available = stock_map.get(str(r.part_id), (None, None))
    elif payload:
        stock, available = _stock_request_stock(payload, r.part_id)
    else:
        stock, available = None, None
    hist = _parse_approval_history(getattr(r, "approval_history", "[]"))
    po_info = po_map.get(r.id) if (po_map and r.id in po_map) else None
    return {"id": r.id, "partId": r.part_id, "partCode": r.part_code,
            "partName": r.part_name, "unit": r.unit, "qty": r.qty,
            "projectId": r.project_id, "projectName": r.project_name,
            "note": r.note, "requester": r.requester,
            "kind": getattr(r, "kind", None) or "deduct",
            "stockQty": stock, "availableQty": available,
            "createdAt": stamp(r.created_at), "status": r.status,
            "currentApprover": getattr(r, "current_approver", None) or "",
            "approvalHistory": hist,
            "purchaseOrder": po_info,
            "approvedBy": r.approved_by or "", "approvedAt": stamp(r.approved_at),
            "rejectedBy": r.rejected_by or "", "rejectedAt": stamp(r.rejected_at),
            "canceledBy": getattr(r, "canceled_by", None) or "",
            "canceledAt": stamp(r.canceled_at),
            "completedBy": getattr(r, "completed_by", None) or "",
            "completedAt": stamp(getattr(r, "completed_at", None)),
            "isUnregistered": bool(getattr(r, "is_unregistered", 0)),
            "itemMpn": getattr(r, "item_mpn", "") or "",
            "itemManufacturer": getattr(r, "item_manufacturer", "") or "",
            "itemValue": getattr(r, "item_value", "") or "",
            "itemLink": getattr(r, "item_link", "") or "",
            "similarAck": getattr(r, "similar_ack", "") or "",
            "orderSource": getattr(r, "order_source", "") or "",
            "suggestedSupplier": getattr(r, "suggested_supplier", "") or "",
            "suggestedVendorId": getattr(r, "suggested_vendor_id", None),
            "suggestedLink": getattr(r, "suggested_link", "") or "",
            "chosenSupplier": getattr(r, "chosen_supplier", "") or "",
            "chosenVendorId": getattr(r, "chosen_vendor_id", None),
            "chosenLink": (getattr(r, "chosen_link", "") or "") if is_admin else "",
            "chosenSource": getattr(r, "chosen_source", "") or "",
            "chosenBy": getattr(r, "chosen_by", "") or "",
            "chosenAt": stamp(getattr(r, "chosen_at", None))}


def _is_reviewer(user):
    """A reviewer (admin or stock_io permission) sees every pending deduction request;
    other users see only their own (v89 desk-list visibility)."""
    return bool(user.is_admin or _user_permissions(user).get("stock_io"))


def _effective_approver(db, name, requester=""):
    """Next chain approver, or "" when the chain reaches the admin desk.

    An admin named as approver IS the warehouse desk: parking the row in
    awaiting_approval for them stranded it, because the admin bell/desk
    only holds pending rows and the supervisor feed is non-admin only.
    """
    name = (name or "").strip()
    if not name or name == requester:
        return ""
    target = db.query(User).filter(User.username == name).first()
    if not target or target.is_admin:
        return ""
    return name


def _supply_visible_to(user):
    """Stage C notification line: a supply request is notified ONLY to the
    admin. Editors (can_edit, non-admin) and other preview users never see
    anyone else's supply request in the desk or the bell feed, and the
    requester themself is not notified either — they follow their own
    supply request through GET /api/stock-requests/mine instead."""
    return bool(user.is_admin)


def _filter_request_visibility(query, user):
    """Apply the desk/feed visibility rules to a pending-requests query.

    Deduction requests keep the v89 rules (reviewers see all, preview
    users see only their own). Supply requests are admin-only in BOTH
    the desk list and the live feed — an editor's query is restricted to
    kind='deduct', and a preview user's query is restricted to their own
    deduction rows; their own supply rows live in /mine, not here.
    """
    if user.is_admin:
        return query
    if _is_reviewer(user):
        return query.filter(StockRequest.kind == "deduct")
    return query.filter(StockRequest.requester == user.username,
                        StockRequest.kind == "deduct")


# The review desk only holds requests that still need a decision. Once a
# request is approved it leaves this list for good — its permanent record is
# a warehouse event under «رویدادهای انبار → قطعات → درخواست کسر».
@app.get("/api/stock-requests")
def list_stock_requests(db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    query = db.query(StockRequest).filter(StockRequest.status == "pending")
    query = _filter_request_visibility(query, user)
    rows = (query.order_by(StockRequest.created_at.desc(), StockRequest.id.desc())
            .limit(500).all())
    payload = None
    try:
        _current, payload = _load_state_payload(db)
    except HTTPException:
        payload = None
    return {"rows": _stock_request_rows(rows, payload),
            "visible": len(rows), "scanned": len(rows)}


@app.get("/api/stock-requests/new")
def new_stock_requests(after: int = 0, db: Session = Depends(get_db),
                       user: AuthUser = Depends(require_session)):
    """Live-notification feed: only *pending* ids newer than `after`.

    Approved requests are history, not news — including them made the admin
    get a «new request» alert for old, already fulfilled rows at login.
    """
    query = db.query(StockRequest).filter(
        StockRequest.id > after, StockRequest.status == "pending")
    query = _filter_request_visibility(query, user)
    rows = (query.order_by(StockRequest.id.asc()).limit(50).all())
    all_pending_q = _filter_request_visibility(
        db.query(StockRequest).filter(StockRequest.status == "pending"), user)
    pending_ids = [r.id for r in all_pending_q.order_by(StockRequest.id.asc()).limit(500).all()]
    return {"rows": [_stock_request_row(r) for r in rows],
            "maxId": max([r.id for r in rows], default=after),
            "pendingIds": pending_ids}


@app.post("/api/stock-requests")
def create_stock_request(payload: dict, db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_session),
x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    # Checks and insert in ONE write transaction: a concurrent
    # project/part delete or maintenance restore cannot slip between
    # the premise check and the insert (audit A12/A14).
    db.execute(text("BEGIN IMMEDIATE"))
    _check_no_maintenance(db, user.username, x_edit_token)
    _fresh = db.query(User).filter(User.username == user.username).first()
    if not _fresh:
        raise HTTPException(status_code=403, detail="حساب کاربری یافت نشد")
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username, "stock_request_create",
                     payload=_op_payload)
    if _seen is not None:
        return _seen
    # v72: deduction requests are filed by users without edit permission;
    # the admin deducts stock directly, so filing (and self-approving)
    # a request of their own is refused here, not just hidden in the UI.
    if _fresh.is_admin:
        raise HTTPException(status_code=403,
                            detail="ادمین مستقیم کسر می‌کند — ثبت درخواست کسر فقط برای کاربران بدون دسترسی ادمین است")
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="داده‌های انبار نامعتبر است")
    part_id = str((payload or {}).get("partId") or "")
    part = next((p for p in data.get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == part_id), None)
    if not part:
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    qty = _finite_number((payload or {}).get("qty"),
                         "تعداد باید بیشتر از صفر و حداکثر 1000000 باشد",
                         lo=0, hi=1000000)
    if qty <= 0:
        raise HTTPException(status_code=400, detail="تعداد باید بیشتر از صفر باشد")
    project_id = str((payload or {}).get("projectId") or "")
    # Empty target is a valid choice: the part may be needed outside any
    # registered project. The review desk shows it as «بدون پروژه هدف».
    project_name = "بدون پروژه هدف"
    if project_id:
        project = next((p for p in data.get("projects", []) if isinstance(p, dict)
                        and str(p.get("id")) == project_id), None)
        if not project:
            raise HTTPException(status_code=404, detail="پروژه هدف پیدا نشد")
        project_name = str(project.get("name") or project_name)
    note = str((payload or {}).get("note") or "").strip()[:1000]
    row = StockRequest(part_id=part_id, part_code=str(part.get("stockCode") or ""),
                       part_name=str(part.get("name") or ""), unit=str(part.get("unit") or ""),
                       qty=qty, project_id=project_id, project_name=project_name,
                       note=note, requester=user.username, created_at=server_now(),
                       status="pending")
    db.add(row)
    db.flush()
    _insert_warehouse_logs(db, [_warehouse_event(
        user.username, "part_request", "part_request", row.part_name,
        "درخواست کسر ثبت شد — درخواست‌دهنده: " + user.username
        + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
        + " — تعداد: " + _fmt_qty(row.qty)
        + " — پروژه: " + (row.project_name or "بدون پروژه هدف")
        + (((" — یادداشت: " + row.note)) if row.note else ""),
        entity_type="parts", entity_id=row.part_id, part_id=row.part_id,
        stock_code=row.part_code, qty=row.qty, project=row.project_name,
        note=row.note)])
    result = {"ok": True, "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username, "stock_request_create",
               result, payload=_op_payload)
    db.commit()
    return result


# ==== Supply requests (درخواست تامین, v3.5.0 Stage C) ====
# A preview-only user files one from a part page whose available stock is
# exactly 0. It extends stock_requests with kind='supply' (see StockRequest):
# same part/qty/project/requester/audit shape as a deduction request, but
# it is never fulfilled (no stock to deduct) — the admin either moves it
# to the purchase list (status 'added_to_purchase') or cancels it.
@app.post("/api/supply-requests")
def create_supply_request(payload: dict, db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session),
x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _check_no_maintenance(db, user.username, x_edit_token)
    _fresh = db.query(User).filter(User.username == user.username).first()
    if not _fresh:
        raise HTTPException(status_code=403, detail="حساب کاربری یافت نشد")
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username, "supply_request_create",
                     payload=_op_payload)
    if _seen is not None:
        return _seen
    # Supply requests are allowed for users without admin or stock_io access
    # (read-only users, and project/order users who cannot stock-in themselves).
    if _fresh.is_admin or _user_permissions(_fresh).get("stock_io"):
        raise HTTPException(
            status_code=403,
            detail="ثبت درخواست تامین فقط برای کاربرانی است که دسترسی ورود و خروجی قطعه ندارند")
    state, data = _load_state_payload(db)
    part_id = str((payload or {}).get("partId") or "")
    part = next((p for p in data.get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == part_id), None)
    if not part:
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    qty = _finite_number((payload or {}).get("qty"),
                         "تعداد باید بیشتر از صفر و حداکثر 1000000 باشد",
                         lo=0, hi=1000000)
    if qty <= 0:
        raise HTTPException(status_code=400, detail="تعداد باید بیشتر از صفر باشد")
    # The whole point of a supply request is that the part is OUT: the
    # same availability computation as availableOf() (on-hand minus
    # non-pending reservations). A part with any available stock is
    # refused here even if the button was never shown for it.
    _on_hand, available = _stock_request_stock(data, part_id)
    if available is None:
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    if available > 0:
        raise HTTPException(
            status_code=400,
            detail="این قطعه موجود است (موجودی قابل دسترس: %s) — درخواست تامین فقط برای قطعه‌های تمام‌شده است"
                   % _fmt_qty(available))
    project_id = str((payload or {}).get("projectId") or "")
    project_name = "بدون پروژه هدف"
    if project_id:
        project = next((p for p in data.get("projects", []) if isinstance(p, dict)
                        and str(p.get("id")) == project_id), None)
        if not project:
            raise HTTPException(status_code=404, detail="پروژه هدف پیدا نشد")
        project_name = str(project.get("name") or project_name)
    note = str((payload or {}).get("note") or "").strip()[:1000]
    requester_row = db.query(User).filter(User.username == user.username).first()
    first_app = _effective_approver(
        db, getattr(requester_row, "approver", None) if requester_row else "",
        user.username)
    init_status = "awaiting_approval" if first_app else "pending"
    _sug_sup, _sug_vid, _sug_link = _parse_supplier_suggestion(
        db, payload or {})
    row = StockRequest(part_id=part_id, part_code=str(part.get("stockCode") or ""),
                       part_name=str(part.get("name") or ""), unit=str(part.get("unit") or ""),
                       qty=qty, project_id=project_id, project_name=project_name,
                       note=note, requester=user.username, created_at=server_now(),
                       status=init_status, kind="supply",
                       current_approver=(first_app or None), approval_history="[]",
                       suggested_supplier=_sug_sup,
                       suggested_vendor_id=_sug_vid,
                       suggested_link=_sug_link)
    db.add(row)
    db.flush()
    _insert_warehouse_logs(db, [_warehouse_event(
        user.username, "supply_request", "supply_request", row.part_name,
        "درخواست تامین ثبت شد — درخواست‌دهنده: " + user.username
        + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
        + " — تعداد: " + _fmt_qty(row.qty)
        + " — پروژه: " + (row.project_name or "بدون پروژه هدف")
        + (((" — سرپرست تایید: " + first_app)) if first_app else "")
        + (((" — یادداشت: " + row.note)) if row.note else ""),
        entity_type="parts", entity_id=row.part_id, part_id=row.part_id,
        stock_code=row.part_code, qty=row.qty, project=row.project_name,
        note=row.note)])
    result = {"ok": True, "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username, "supply_request_create",
               result, payload=_op_payload)
    db.commit()
    return result


# ==== «سفارشات من» — new order popup backend (v3.8.37) ====
# Guided buying (SAP Ariba non-catalog pattern): search the warehouse
# catalog first; an explicit non-catalog (unregistered) path exists and
# the buyer (admin) completes identity at receive time. Similar-item
# suggestions in the UI are advisory only (Mouser BOM pattern) — the
# server never auto-substitutes; it only records the user's explicit
# similar_ack. ERPNext Material Request pattern: stock figures are
# returned with the created rows and the staged approval/purchase/
# partial-receive lifecycle is reused unchanged.

def _clean_item_text(value, label, max_len=200, required=False):
    text = str(value or "").strip()
    if required and not text:
        raise HTTPException(status_code=400, detail=label + " الزامی است")
    if len(text) > max_len:
        raise HTTPException(
            status_code=400,
            detail="%s نمی‌تواند بیشتر از %d نویسه باشد" % (label, max_len))
    return text


def _clean_item_link(value):
    link = str(value or "").strip()
    if link and (len(link) > 2000 or not (
            link.startswith("http://") or link.startswith("https://"))):
        raise HTTPException(
            status_code=400,
            detail="لینک خرید باید با http:// یا https:// شروع شود")
    return link


# ==== v3.8.39 — supplier suggestion + admin review ====
# Per order item the requester may suggest a supplier (picked from the
# vendors registry or free text) and a purchase link. When the admin
# moves a supply request to the purchase list they first review a
# proposal: the requester's suggestion when present, otherwise the
# last recorded supplier/link for that part (purchase orders first,
# then stock-in events, then the part's own source). Alternatives are
# the other distinct supplier/link pairs from that same history,
# newest first with a deterministic tie-break (date, then id).
SUPPLIER_SOURCE_LABELS = {
    "user": "پیشنهاد کاربر",
    "auto_last": "آخرین خرید قبلی (خودکار)",
    "alternative": "خرید قبلی دیگر (انتخاب ادمین)",
    "manual": "ورود دستی ادمین",
}


def _valid_http_link(link):
    link = str(link or "").strip()
    return bool(link) and len(link) <= 2000 and (
        link.startswith("http://") or link.startswith("https://"))


def _resolve_suggested_vendor(db, name, vendor_id):
    """Validate a suggested/chosen supplier against the registry.

    A picked vendor id must still exist (deleted -> Persian 400 so the
    user re-picks); a free-text name that matches a registered vendor
    (spaceless norm key, like everywhere else) snaps to that vendor.
    Returns (display_name, vendor_id_or_None)."""
    disp = _clean_vendor_display(name)[:200]
    if vendor_id not in (None, ""):
        try:
            vid = int(vendor_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400,
                                detail="فروشنده انتخاب‌شده معتبر نیست")
        vendor = db.query(Vendor).filter(Vendor.id == vid).first()
        if not vendor:
            raise HTTPException(
                status_code=400,
                detail="فروشنده انتخاب‌شده دیگر در فهرست فروشندگان نیست — آن را دوباره انتخاب کنید یا نام را دستی بنویسید")
        return vendor.name, vendor.id
    if disp:
        nk = _norm_vendor_key(disp)
        if nk:
            vendor = db.query(Vendor).filter(
                Vendor.norm_key == nk).first()
            if vendor:
                return vendor.name, vendor.id
    return disp, None


def _parse_supplier_suggestion(db, item):
    """(supplier, vendor_id, link) from one order item payload."""
    supplier, vendor_id = _resolve_suggested_vendor(
        db,
        item.get("supplier") or item.get("suggestedSupplier")
        or item.get("vendor") or "",
        item.get("vendorId") if item.get("vendorId") is not None
        else item.get("suggestedVendorId"))
    link = _clean_item_link(
        item.get("suggestedLink") or item.get("supplierLink") or "")
    return supplier, vendor_id, link


def _history_option(db, supplier, vendor_id, link, date, price=None,
                    order_code="", qty=None, status="", kind="po",
                    ref_id=None):
    """One past-purchase supplier/link option for the review card."""
    disp = _clean_vendor_display(supplier)[:200]
    raw_link = str(link or "").strip()
    vendor = None
    vendor_deleted = False
    if vendor_id:
        vendor = db.query(Vendor).filter(Vendor.id == vendor_id).first()
        if vendor:
            disp = vendor.name
        else:
            # The registry row is gone (deleted, or merged before
            # v3.8.39 rewrote references): keep the name snapshot and
            # flag it so the admin sees it is no longer registered.
            vendor_deleted = True
    if vendor is None and disp and not vendor_deleted:
        nk = _norm_vendor_key(disp)
        if nk:
            vendor = db.query(Vendor).filter(
                Vendor.norm_key == nk).first()
            if vendor:
                disp = vendor.name
    return {
        "supplier": disp,
        "vendorId": vendor.id if vendor else None,
        "vendorExists": bool(vendor),
        "vendorDeleted": vendor_deleted,
        "link": raw_link if _valid_http_link(raw_link) else "",
        "rawLink": raw_link,
        "linkValid": _valid_http_link(raw_link) if raw_link else True,
        "date": str(date or "")[:16],
        "price": price,
        "orderCode": order_code or "",
        "qty": qty,
        "status": status or "",
        "kind": kind,
        "refId": ref_id,
    }


def _part_supplier_history(db, part_id, data=None):
    """Distinct past supplier/link options for a part, newest first.

    Sources: purchase orders (completed or still ordered; canceled and
    closed-short-zero never bought anything), stock-in warehouse
    events carrying a source/purchase link, and finally the part's own
    recorded source as a dateless fallback. Ordering is deterministic:
    purchase date desc, then record id desc — so two purchases on the
    same day always propose the later-recorded one."""
    if not part_id:
        return []
    options = []
    pos = (db.query(PurchaseOrder)
           .filter(PurchaseOrder.part_id == str(part_id),
                   PurchaseOrder.status.in_(("completed", "ordered")))
           .order_by(PurchaseOrder.id.desc()).limit(500).all())
    for po in pos:
        if getattr(po, "closed_short_zero", False):
            continue
        # v3.8.41: the supplier text can be empty while the choice is
        # recorded in chosen_supplier / suggested_supplier / vendor_id
        # (admin review stamps those); history must not skip such POs.
        po_supplier = (str(po.supplier or "").strip()
                       or str(getattr(po, "chosen_supplier", "")
                              or "").strip()
                       or str(getattr(po, "suggested_supplier", "")
                              or "").strip())
        if not (po_supplier or po.vendor_id
                or str(po.link or "").strip()):
            continue
        date = (po.order_date or ""
                or (po.ordered_at.isoformat() if po.ordered_at else "")
                or (po.created_at.isoformat() if po.created_at else ""))
        options.append(_history_option(
            db, po_supplier, po.vendor_id, po.link, date,
            price=po.price, order_code=po.order_code,
            qty=po.qty_ordered, status=po.status, kind="po",
            ref_id=po.id))
    try:
        # v3.8.41: part history shows 'add' (creation) events beside
        # stock-ins; a supplier recorded only there is real history.
        logs = (db.query(WarehouseLog)
                .filter(WarehouseLog.part_id == str(part_id),
                        WarehouseLog.action.in_(("in", "add")))
                .order_by(WarehouseLog.ts.desc(), WarehouseLog.id.desc())
                .limit(200).all())
    except Exception:
        logs = []
    for log in logs:
        try:
            payload = json.loads(log.payload or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        supplier = (payload.get("supplier") or payload.get("source")
                    or getattr(log, "source", "") or "")
        link = payload.get("purchaseLink") or ""
        if not (str(supplier).strip() or str(link).strip()):
            continue
        # A purchase receive also writes an "in" event for the same
        # order; its PO option above already covers it.
        if payload.get("purchaseOrderCode") and any(
                o["orderCode"] == payload.get("purchaseOrderCode")
                for o in options):
            continue
        options.append(_history_option(
            db, supplier, None, link,
            payload.get("buyDate") or log.ts or "",
            price=payload.get("price"),
            order_code=payload.get("purchaseOrderCode") or "",
            qty=log.qty, status="stock_in", kind="stock_in",
            ref_id=log.id))
    options.sort(key=lambda o: (o["date"] or "", o["refId"] or 0),
                 reverse=True)
    seen = set()
    distinct = []
    for opt in options:
        key = (_norm_vendor_key(opt["supplier"]),
               opt["rawLink"].strip().lower())
        if key in seen:
            continue
        seen.add(key)
        distinct.append(opt)
    if not distinct and data:
        part = next((x for x in data.get("parts", [])
                     if isinstance(x, dict)
                     and str(x.get("id")) == str(part_id)), None)
        if part and str(part.get("source") or "").strip():
            distinct.append(_history_option(
                db, part.get("source"), None, "",
                part.get("buyDate") or "", status="part_source",
                kind="part_source", ref_id=None))
    return distinct


def _supplier_proposal(db, row, data=None):
    """What the admin reviews before the row enters the purchase list.

    The requester's own suggestion wins; otherwise the newest history
    option is proposed automatically. Alternatives are the remaining
    distinct history options (all of them when the proposal came from
    the user). Unregistered items have no part history, so only their
    own suggestion/manual entry applies."""
    history = []
    if row.part_id and not getattr(row, "is_unregistered", 0):
        history = _part_supplier_history(db, row.part_id, data)
    suggested = str(getattr(row, "suggested_supplier", "") or "").strip()
    suggested_link = str(
        getattr(row, "suggested_link", "") or "").strip() or str(
        getattr(row, "item_link", "") or "").strip()
    if suggested or suggested_link:
        proposal = _history_option(
            db, suggested, getattr(row, "suggested_vendor_id", None),
            suggested_link, "", status="user", kind="user")
        proposal["source"] = "user"
        alternatives = history
    elif history:
        proposal = dict(history[0])
        proposal["source"] = "auto_last"
        alternatives = history[1:]
    else:
        proposal = _history_option(db, "", None, "", "",
                                   status="none", kind="none")
        proposal["source"] = ""
        alternatives = []
    return {"proposal": proposal, "alternatives": alternatives,
            "historyCount": len(history)}


def _validate_supplier_choice(db, row, choice, data=None):
    """Clean an admin-confirmed supplier choice, verifying its source.

    The claimed source is only honoured when the values really match
    the user suggestion / auto proposal / a history alternative;
    anything else is recorded as manual, so the audit trail cannot be
    dressed up. Returns the chosen_* field dict."""
    if not isinstance(choice, dict):
        choice = {}
    supplier, vendor_id = _resolve_suggested_vendor(
        db, choice.get("supplier") or "", choice.get("vendorId"))
    link = _clean_item_link(choice.get("link") or "")
    claimed = str(choice.get("source") or "").strip()
    source = "manual" if (supplier or link) else ""
    if claimed in ("user", "auto_last", "alternative") and (supplier or link):
        info = _supplier_proposal(db, row, data)
        candidates = []
        if claimed == "user" and info["proposal"]["source"] == "user":
            candidates = [info["proposal"]]
        elif claimed == "auto_last" and info["proposal"]["source"] == "auto_last":
            candidates = [info["proposal"]]
        elif claimed == "alternative":
            candidates = info["alternatives"]
        for cand in candidates:
            if (_norm_vendor_key(cand["supplier"])
                    == _norm_vendor_key(supplier)
                    and cand["link"] == link):
                source = claimed
                if cand.get("vendorId"):
                    vendor_id = cand["vendorId"]
                    supplier = cand["supplier"]
                break
    return {"chosen_supplier": supplier, "chosen_vendor_id": vendor_id,
            "chosen_link": link, "chosen_source": source}


@app.get("/api/vendors/names")
def vendor_names(db: Session = Depends(get_db),
                 user: AuthUser = Depends(require_session)):
    """Supplier names for the order-popup / review supplier picker.

    Names only (no contact details): any signed-in user may suggest a
    supplier, while the full vendor registry stays admin-only.

    v3.8.40: the registry table alone is NOT the whole list. It is only
    populated when an admin opens the vendors page (explicit sync) or a
    flow creates a vendor at write time, so on a database whose
    suppliers live on parts (``source``) and past purchase orders —
    exactly where every other vendor picker in the app finds them
    (``vndDatalistHTML`` merges registry + part sources) — this picker
    showed nobody. The read-only union below mirrors that: registered
    vendors (with id) plus distinct supplier names from part sources
    and purchase-order history (id null, ``registered`` false), deduped
    by the same norm key, ordered by how often each was actually used
    (purchase orders first, then parts) so browsing shows the real
    suppliers first. Nothing is written here: a history name picked by
    the user stays a name suggestion and is registered by the normal
    purchase flow, exactly like free text that matches history."""
    by_key = {}
    for vid, name in (db.query(Vendor.id, Vendor.name)
                      .order_by(Vendor.name.asc()).limit(2000).all()):
        nk = _norm_vendor_key(name)
        if nk and nk not in by_key:
            by_key[nk] = {"id": vid, "name": name, "registered": True,
                          "orders": 0, "parts": 0}
    # Purchase history: distinct supplier names with their order count
    # (aggregated in SQL — never load the whole PO history).
    for sup, cnt in (db.query(PurchaseOrder.supplier,
                              func.count(PurchaseOrder.id))
                     .filter(PurchaseOrder.supplier != "")
                     .group_by(PurchaseOrder.supplier).all()):
        disp = _clean_vendor_display(sup)[:200]
        nk = _norm_vendor_key(disp)
        if not disp or not nk:
            continue
        row = by_key.get(nk)
        if row is None:
            row = by_key[nk] = {"id": None, "name": disp,
                                "registered": False,
                                "orders": 0, "parts": 0}
        row["orders"] += int(cnt or 0)
    # v3.8.41: purchase history also lives in warehouse events. Part
    # history (تاریخچه‌ی قطعه) merges PO rows with stock-in/creation
    # events, so a DigiKey purchase recorded only as a ورود موجودی
    # event (part.source later cleared/changed, no PO, no registry
    # row) showed in history but brought NO vendor in this picker.
    # Union those event suppliers too, aggregated in SQL: the indexed
    # source column, plus payload.supplier for receive events written
    # before the column carried it. PO chosen/suggested supplier text
    # counts the same way when supplier itself is empty.
    def _add_history_name(sup, cnt):
        disp = _clean_vendor_display(sup)[:200]
        nk = _norm_vendor_key(disp)
        if not disp or not nk:
            return
        row = by_key.get(nk)
        if row is None:
            row = by_key[nk] = {"id": None, "name": disp,
                                "registered": False,
                                "orders": 0, "parts": 0}
        row["orders"] += int(cnt or 0)
    for _col in (PurchaseOrder.chosen_supplier,
                 PurchaseOrder.suggested_supplier):
        for sup, cnt in (db.query(_col, func.count(PurchaseOrder.id))
                         .filter(_col != "",
                                 PurchaseOrder.supplier == "")
                         .group_by(_col).all()):
            _add_history_name(sup, cnt)
    for sup, cnt in (db.query(WarehouseLog.source,
                              func.count(WarehouseLog.id))
                     .filter(WarehouseLog.action.in_(("in", "add")),
                             WarehouseLog.source != "")
                     .group_by(WarehouseLog.source).all()):
        _add_history_name(sup, cnt)
    try:
        _payload_supplier = func.json_extract(
            WarehouseLog.payload, "$.supplier")
        for sup, cnt in (db.query(_payload_supplier,
                                  func.count(WarehouseLog.id))
                         .filter(WarehouseLog.action.in_(("in", "add")),
                                 WarehouseLog.source == "",
                                 _payload_supplier != "")
                         .group_by(_payload_supplier).all()):
            _add_history_name(sup, cnt)
    except Exception:
        pass
    # Part sources: the supplier recorded on each part (same source the
    # other vendor pickers merge in).
    _state, data = _load_state_payload(db)
    for part in data.get("parts", []):
        if not isinstance(part, dict):
            continue
        disp = _clean_vendor_display(part.get("source") or "")[:200]
        nk = _norm_vendor_key(disp)
        if not disp or not nk:
            continue
        row = by_key.get(nk)
        if row is None:
            row = by_key[nk] = {"id": None, "name": disp,
                                "registered": False,
                                "orders": 0, "parts": 0}
        row["parts"] += 1
    rows = sorted(by_key.values(),
                  key=lambda r: (-r["orders"], -r["parts"],
                                 r["name"].lower()))
    return {"rows": rows[:2000]}


@app.get("/api/stock-requests/{rid}/supplier-proposal")
def supplier_proposal(rid: int, db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_admin)):
    """Admin review card data: proposal + alternatives for one row."""
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if getattr(row, "kind", None) != "supply":
        raise HTTPException(
            status_code=409,
            detail="بازبینی فروشنده فقط برای درخواست تامین است")
    _state, data = _load_state_payload(db)
    info = _supplier_proposal(db, row, data)
    return {"row": _stock_request_row(row, data),
            "proposal": info["proposal"],
            "alternatives": info["alternatives"],
            "historyCount": info["historyCount"],
            "sourceLabels": SUPPLIER_SOURCE_LABELS}


@app.post("/api/my-orders")
def create_my_orders(payload: dict, db: Session = Depends(get_db),
                     user: AuthUser = Depends(require_session),
                     x_edit_token: str = Header(default="")):
    """Batch-create supply requests from the «سفارش جدید» popup.

    One transaction, one StockRequest(kind='supply') per item. Existing
    parts need NOT be out of stock here (unlike the part-page supply
    request): the popup shows stock/projected figures and warns, the
    user may still order ahead. Unregistered items carry their typed
    identity in item_* with part_id='' until receive-time resolution.
    """
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _check_no_maintenance(db, user.username, x_edit_token)
    _fresh = db.query(User).filter(User.username == user.username).first()
    if not _fresh:
        raise HTTPException(status_code=403, detail="حساب کاربری یافت نشد")
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items() if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username, "my_orders_create",
                     payload=_op_payload)
    if _seen is not None:
        return _seen
    if _fresh.is_admin or _user_permissions(_fresh).get("stock_io"):
        raise HTTPException(
            status_code=403,
            detail="ثبت سفارش جدید فقط برای کاربرانی است که دسترسی ورود و خروجی قطعه ندارند")
    items = (payload or {}).get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400,
                            detail="حداقل یک قلم به سفارش اضافه کنید")
    if len(items) > 50:
        raise HTTPException(
            status_code=400,
            detail="در هر سفارش حداکثر 50 قلم مجاز است")
    state, data = _load_state_payload(db)
    parts_by_id = {str(p.get("id")): p for p in data.get("parts", [])
                   if isinstance(p, dict) and p.get("id") is not None}
    projects_by_id = {str(p.get("id")): p for p in data.get("projects", [])
                      if isinstance(p, dict) and p.get("id") is not None}
    # Validate EVERYTHING before inserting anything: a bad row must not
    # leave a half-created batch behind.
    prepared = []
    seen_existing = {}
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            raise HTTPException(status_code=400,
                                detail="ساختار قلم %d سفارش نامعتبر است" % (idx + 1))
        qty = _finite_number(
            it.get("qty"),
            "تعداد قلم %d باید بیشتر از صفر و حداکثر 1000000 باشد" % (idx + 1),
            lo=0, hi=1000000)
        if qty <= 0:
            raise HTTPException(
                status_code=400,
                detail="تعداد قلم %d باید بیشتر از صفر باشد" % (idx + 1))
        project_id = str(it.get("projectId") or "")
        project_name = "بدون پروژه هدف"
        if project_id:
            project = projects_by_id.get(project_id)
            if not project:
                raise HTTPException(status_code=404,
                                    detail="پروژه هدف پیدا نشد")
            project_name = str(project.get("name") or project_name)
        note = str(it.get("note") or "").strip()[:1000]
        kind = str(it.get("kind") or it.get("type") or "").strip().lower()
        unreg = bool(it.get("isUnregistered")) or kind in (
            "unregistered", "new", "non_catalog", "non-catalog")
        # v3.8.39: per-item suggested supplier + purchase link, for
        # in-warehouse and unregistered items alike (both optional).
        _sug_supplier, _sug_vendor_id, _sug_link = \
            _parse_supplier_suggestion(db, it)
        if unreg:
            name = _clean_item_text(
                it.get("name") or it.get("itemName"),
                "نام قلم ثبت‌نشده", 200, required=True)
            prepared.append({
                "unreg": True, "qty": qty, "project_id": project_id,
                "project_name": project_name, "note": note,
                "part_id": "", "part_code": "", "part_name": name,
                "unit": _clean_item_text(it.get("unit"), "واحد", 50) or "عدد",
                "item_mpn": _clean_item_text(
                    it.get("mpn") or it.get("itemMpn"), "پارت نامبر", 200),
                "item_manufacturer": _clean_item_text(
                    it.get("manufacturer") or it.get("itemManufacturer"),
                    "سازنده", 200),
                "item_value": _clean_item_text(
                    it.get("value") or it.get("itemValue")
                    or it.get("specs"), "مشخصات / مقدار", 200),
                "item_link": _clean_item_link(
                    it.get("link") or it.get("itemLink")) or _sug_link,
                "suggested_supplier": _sug_supplier,
                "suggested_vendor_id": _sug_vendor_id,
                "suggested_link": _sug_link or _clean_item_link(
                    it.get("link") or it.get("itemLink")),
                "similar_ack": ("1" if it.get("similarAck") in (
                    True, 1, "1", "true") else _clean_item_text(
                        it.get("similarAck"), "تأیید بررسی مشابه", 200)),
            })
        else:
            part_id = str(it.get("partId") or "")
            part = parts_by_id.get(part_id)
            if not part:
                raise HTTPException(
                    status_code=404,
                    detail="قطعه قلم %d پیدا نشد — شاید حذف شده است؛ آن را دوباره انتخاب کنید" % (idx + 1))
            key = (part_id, project_id)
            if key in seen_existing:
                # Duplicate existing part (same project): merge qty
                # server-side too, so a direct API batch cannot create
                # two competing rows for one need.
                prev = prepared[seen_existing[key]]
                prev["qty"] = _finite_number(
                    prev["qty"] + qty,
                    "تعداد باید بیشتر از صفر و حداکثر 1000000 باشد",
                    lo=0, hi=1000000)
                if note and note not in prev["note"]:
                    prev["note"] = (prev["note"] + "؛ " + note).strip("؛ ")[:1000]
                if not prev.get("suggested_supplier") and _sug_supplier:
                    prev["suggested_supplier"] = _sug_supplier
                    prev["suggested_vendor_id"] = _sug_vendor_id
                if not prev.get("suggested_link") and _sug_link:
                    prev["suggested_link"] = _sug_link
                continue
            seen_existing[key] = len(prepared)
            prepared.append({
                "unreg": False, "qty": qty, "project_id": project_id,
                "project_name": project_name, "note": note,
                "part_id": part_id,
                "part_code": str(part.get("stockCode") or ""),
                "part_name": str(part.get("name") or ""),
                "unit": str(part.get("unit") or "عدد"),
                "item_mpn": "", "item_manufacturer": "", "item_value": "",
                "item_link": "", "similar_ack": "",
                "suggested_supplier": _sug_supplier,
                "suggested_vendor_id": _sug_vendor_id,
                "suggested_link": _sug_link,
            })
    first_app = _effective_approver(
        db, getattr(_fresh, "approver", None), user.username)
    init_status = "awaiting_approval" if first_app else "pending"
    rows = []
    events = []
    for prep in prepared:
        row = StockRequest(
            part_id=prep["part_id"], part_code=prep["part_code"],
            part_name=prep["part_name"], unit=prep["unit"],
            qty=prep["qty"], project_id=prep["project_id"],
            project_name=prep["project_name"], note=prep["note"],
            requester=user.username, created_at=server_now(),
            status=init_status, kind="supply",
            current_approver=(first_app or None), approval_history="[]",
            is_unregistered=1 if prep["unreg"] else 0,
            item_mpn=prep["item_mpn"],
            item_manufacturer=prep["item_manufacturer"],
            item_value=prep["item_value"], item_link=prep["item_link"],
            similar_ack=prep["similar_ack"], order_source="my_orders",
            suggested_supplier=prep.get("suggested_supplier", ""),
            suggested_vendor_id=prep.get("suggested_vendor_id"),
            suggested_link=prep.get("suggested_link", ""))
        db.add(row)
        db.flush()
        rows.append(row)
        _extra = ""
        if prep.get("suggested_supplier"):
            _extra += " — فروشنده پیشنهادی: " + prep["suggested_supplier"]
        if prep.get("suggested_link") and not prep["unreg"]:
            _extra += " — لینک خرید پیشنهادی: " + prep["suggested_link"]
        if prep["unreg"]:
            _extra += " — قلم ثبت‌نشده در انبار"
            if prep["item_mpn"]:
                _extra += " — پارت نامبر: " + prep["item_mpn"]
            if prep["item_manufacturer"]:
                _extra += " — سازنده: " + prep["item_manufacturer"]
            if prep["item_value"]:
                _extra += " — مشخصات: " + prep["item_value"]
            if prep["item_link"]:
                _extra += " — لینک خرید: " + prep["item_link"]
            if prep["similar_ack"]:
                _extra += " — بررسی قطعه مشابه توسط کاربر تأیید شد"
        events.append(_warehouse_event(
            user.username, "supply_request", "supply_request",
            row.part_name,
            "سفارش جدید (سفارشات من) ثبت شد — درخواست‌دهنده: "
            + user.username + " — قطعه: " + row.part_name
            + ((" — کد انبار: " + row.part_code) if row.part_code else "")
            + _extra + " — تعداد: " + _fmt_qty(row.qty)
            + " — پروژه: " + (row.project_name or "بدون پروژه هدف")
            + (((" — سرپرست تایید: " + first_app)) if first_app else "")
            + (((" — یادداشت: " + row.note)) if row.note else ""),
            entity_type="stock_requests" if prep["unreg"] else "parts",
            entity_id=str(row.id) if prep["unreg"] else row.part_id,
            part_id=row.part_id or None, stock_code=row.part_code,
            qty=row.qty, project=row.project_name, note=row.note))
    _insert_warehouse_logs(db, events)
    result = {"ok": True, "count": len(rows),
              "ids": [r.id for r in rows],
              "rows": [_stock_request_row(r, data) for r in rows]}
    _op_record(db, _op_id, user.username, "my_orders_create", result,
               payload=_op_payload)
    db.commit()
    return result


@app.get("/api/supply-requests/queue")
def supply_purchase_queue(db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_admin)):
    """Stage D handoff — the purchase list's input.

    Returns every supply request the admin moved to the purchase list
    (kind='supply' AND status='added_to_purchase'), oldest first. Stage D
    reads this endpoint (or the same two-column filter on stock_requests)
    to build «سفارشات در حال تامین»; once Stage D moves a row on (e.g. to
    an ordered/completed status of its own) it leaves this queue by
    definition, so the queue never shows the same item twice.
    """
    rows = (db.query(StockRequest).filter(
                StockRequest.kind == "supply",
                StockRequest.status == "added_to_purchase")
            .order_by(StockRequest.created_at.asc(), StockRequest.id.asc())
            .limit(500).all())
    _state, payload = _load_state_payload(db)
    return {"rows": [_stock_request_row(r, payload) for r in rows],
            "visible": len(rows)}


@app.post("/api/stock-requests/{rid}/add-to-purchase")
def add_supply_request_to_purchase(rid: int, payload: dict = None, db: Session = Depends(get_db),
                                   user: AuthUser = Depends(require_session),
                                   x_edit_token: Optional[str] = Header(None)):
    """Admin-only: move a pending supply request to the purchase list.

    Mirrors the v89 reviewer-decision rule (admin + edit lock), because
    this changes shared state another admin may be looking at. No stock
    is touched — the purchase itself happens in Stage D. The admin who
    moved it is recorded in approved_by/approved_at (the row's
    decision stamp), and the move is logged as a warehouse event.
    """
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    # v89: a reviewer decision needs the edit lock (same owned_lock() 409
    # as PUT /api/state).
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id, _op_payload, _seen = _op_begin(
        db, payload, user.username, "add_to_purchase:%d" % rid)
    if _seen is not None:
        return _seen
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if getattr(row, "kind", None) != "supply":
        raise HTTPException(
            status_code=409,
            detail="این یک درخواست کسر است — فقط درخواست تامین به لیست خرید اضافه می‌شود")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="این درخواست قبلاً پردازش شده است")
    state, data = _load_state_payload(db)
    # v3.8.39 admin supplier review: the confirm that moves the row to
    # the purchase list also stamps the chosen supplier/link + source.
    # The UI always sends the reviewed choice; a bare legacy call is
    # the admin confirming the proposal itself, so it records the
    # proposal (user suggestion, else last purchase) as chosen.
    _choice = (payload or {}).get("supplierChoice")
    if _choice is None:
        _prop = _supplier_proposal(db, row, data)["proposal"]
        _choice = {"supplier": _prop["supplier"],
                   "vendorId": _prop["vendorId"],
                   "link": _prop["link"],
                   "source": _prop["source"]}
    _chosen = _validate_supplier_choice(db, row, _choice, data)
    row.chosen_supplier = _chosen["chosen_supplier"]
    row.chosen_vendor_id = _chosen["chosen_vendor_id"]
    row.chosen_link = _chosen["chosen_link"]
    row.chosen_source = _chosen["chosen_source"]
    row.chosen_by = user.username
    row.chosen_at = server_now()
    row.status = "added_to_purchase"
    row.approved_by = user.username
    row.approved_at = server_now()
    details = ("درخواست تامین: کاربر " + row.requester + " درخواست داد و ادمین "
               + user.username + " آن را به لیست خرید اضافه کرد — قطعه: " + row.part_name
               + " — کد انبار: " + row.part_code + " — تعداد: " + _fmt_qty(row.qty)
               + " — پروژه: " + (row.project_name or "بدون پروژه هدف")
               + ((" — فروشنده انتخاب‌شده: " + row.chosen_supplier)
                  if row.chosen_supplier else "")
               + ((" — لینک خرید انتخاب‌شده: " + row.chosen_link)
                  if row.chosen_link else "")
               + ((" — منبع انتخاب فروشنده: "
                   + SUPPLIER_SOURCE_LABELS.get(row.chosen_source,
                                                row.chosen_source))
                  if row.chosen_source else "")
               + ((" — یادداشت: " + row.note) if row.note else ""))
    _append_request_event(data, row, user.username, details)
    raw = _state_raw(db, data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    version = state.version
    result = {"ok": True, "version": version,
              "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username,
               "add_to_purchase:%d" % rid, result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result


@app.post("/api/stock-requests/{rid}/fulfill")
def fulfill_stock_request(rid: int, payload: dict = None, db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session),
                          x_edit_token: Optional[str] = Header(None)):
    """Approve a request: deduct stock, stamp both actors, bump state version."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_permission(db, user.username, "stock_io")
    # v89: approving deducts stock, so the approver must hold the edit lock
    # (be in edit mode) — same owned_lock() 409 as PUT /api/state.
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id, _op_payload, _seen = _op_begin(
        db, payload, user.username, "request_fulfill:%d" % rid)
    if _seen is not None:
        return _seen
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="این درخواست قبلاً تأیید شده است")
    # Stage C: a supply request has no stock to deduct — fulfilling it
    # would drive stock negative. It moves to the purchase list instead.
    if getattr(row, "kind", None) == "supply":
        raise HTTPException(
            status_code=409,
            detail="این یک درخواست تامین است — کسر موجودی برای آن معنا ندارد؛ ادمین آن را به لیست خرید اضافه می‌کند")
    # v72: self-approval would let a requester deduct stock on their own
    # authority (e.g. a preview user later granted edit permission).
    if row.requester == user.username:
        raise HTTPException(status_code=403, detail="درخواست‌دهنده نمی‌تواند درخواست خودش را تأیید کند")
    # v3.8.20 bugfix: reservations/batches/aggOrders live in
    # state_collections, not the blob. Loading the blob directly made
    # the available check ignore active reservations AND deleted all
    # three collections on save (_state_raw stores what it is given).
    state, data = _load_state_payload(db)
    part = next((p for p in data.get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == row.part_id), None)
    if not part:
        raise HTTPException(status_code=404, detail="قطعه ثبت‌شده در انبار پیدا نشد")
    try:
        on_hand = float(part.get("qty") or 0)
        reserved = sum(float(r.get("qty") or 0) for r in data.get("reservations", [])
                       if isinstance(r, dict) and str(r.get("partId")) == row.part_id
                       and r.get("status") != "pending")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="مقدار نامعتبر در انبار ثبت شده است")
    available = max(0.0, on_hand - reserved)
    if row.qty > available:
        raise HTTPException(status_code=409,
                            detail="موجودی قابل دسترس کافی نیست (موجودی = %s)" % _fmt_qty(available))
    part["qty"] = max(0.0, on_hand - row.qty)
    ts = server_now().isoformat() + "Z"
    details = (_request_kind_label(row) + ": کاربر " + row.requester + " درخواست داد و کاربر "
               + user.username + " تأیید کرد — قطعه: " + row.part_name
               + " — کد انبار: " + row.part_code + " — پروژه: " + (row.project_name or "بدون پروژه هدف")
               + ((" — یادداشت: " + row.note) if row.note else ""))
    logs = data.setdefault("logs", [])
    logs.append(_warehouse_event(
        user.username, "out", "part_request", row.part_name, details,
        entity_type="parts", entity_id=row.part_id, part_id=row.part_id,
        stock_code=row.part_code, qty=row.qty, qty_before=on_hand,
        qty_after=part["qty"], delta=-float(row.qty),
        project=row.project_name, note=row.note, event_status="completed"))
    trim_state_payload(data)
    raw = _state_raw(db, data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    row.status = "done"
    row.approved_by = user.username
    row.approved_at = server_now()
    version = state.version
    result = {"ok": True, "version": version,
              "part": {"id": row.part_id, "qty": part["qty"]},
              "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username,
               "request_fulfill:%d" % rid, result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["inv", "prj", "pur", "log"])
    return result


@app.get("/api/stock-requests/mine")
def my_stock_requests(limit: int = 50, db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_session)):
    """The requester's own active requests plus up to 50 past ones.

    Active means every not-yet-closed stage — awaiting_approval,
    pending, added_to_purchase AND ordered — and active rows are never
    capped or crowded out by newer history. (The old bucket counted
    only pending/awaiting as active and let added_to_purchase/ordered
    compete for the 50-row history cap, so a request that reached the
    purchase list or a PO silently vanished from «پیگیری سفارشات»
    once 50 newer closed requests existed; the 1000-row scan cap
    dropped older actives the same way.) Includes purchaseOrder
    details so «پیگیری سفارشات» can display exact stage info.
    """
    try:
        cap = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        cap = 50
    active_statuses = ("awaiting_approval", "pending",
                       "added_to_purchase", "ordered")
    order = (StockRequest.created_at.desc(), StockRequest.id.desc())
    active = (db.query(StockRequest)
              .filter(StockRequest.requester == user.username,
                      StockRequest.status.in_(active_statuses))
              .order_by(*order).all())
    past_q = (db.query(StockRequest)
              .filter(StockRequest.requester == user.username,
                      ~StockRequest.status.in_(active_statuses)))
    past_total = past_q.count()
    past = past_q.order_by(*order).limit(cap).all()
    shown = sorted(active + past,
                   key=lambda r: ((r.created_at or datetime.min), r.id), reverse=True)
    _state, payload = _load_state_payload(db)
    po_map = _build_po_map_for_requests(db, [r.id for r in shown if getattr(r, "kind", None) == "supply"], is_admin=user.is_admin)
    return {"rows": _stock_request_rows(shown, payload, po_map=po_map, is_admin=user.is_admin),
            "active": len(active), "shown": len(shown),
            "pastTotal": past_total}


@app.get("/api/approvals/pending")
def list_pending_approvals(db: Session = Depends(get_db),
                           user: AuthUser = Depends(require_session)):
    """Requests currently awaiting this supervisor's approval (strictly scoped)."""
    rows = (db.query(StockRequest)
            .filter(StockRequest.status == "awaiting_approval",
                    StockRequest.current_approver == user.username)
            .order_by(StockRequest.created_at.desc(), StockRequest.id.desc())
            .limit(500).all())
    _state, payload = _load_state_payload(db)
    return {"rows": _stock_request_rows(rows, payload, is_admin=user.is_admin),
            "visible": len(rows)}


@app.get("/api/approvals/history")
def list_approval_history(db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session)):
    """Requests that this user previously approved or rejected in a chain.

    The approver lives inside the approval_history JSON, so SQL can
    only prefilter: LIKE on the exact `"approver": <json username>`
    spellings this app writes (json.dumps, ASCII-escaped or raw, with
    or without the space), then verify in Python. The old code scanned
    only the newest 1000 history-bearing rows of ALL users, so a
    supervisor's own decisions vanished once 1000 newer chained
    requests existed — and it JSON-parsed every one of those rows on
    every call."""
    def _like_escape(text):
        return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    patterns = []
    for ensure_ascii in (True, False):
        quoted = json.dumps(user.username, ensure_ascii=ensure_ascii)
        for sep in (": ", ":"):
            patterns.append("%" + _like_escape('"approver"' + sep + quoted) + "%")
    candidates = (db.query(StockRequest)
                  .filter(StockRequest.approval_history.isnot(None),
                          or_(*[StockRequest.approval_history.like(p, escape="\\")
                                for p in patterns]))
                  .order_by(StockRequest.created_at.desc(), StockRequest.id.desc())
                  .limit(1000).all())
    matched = []
    for r in candidates:
        hist = _parse_approval_history(getattr(r, "approval_history", "[]"))
        if any(isinstance(h, dict) and h.get("approver") == user.username for h in hist):
            matched.append(r)
        if len(matched) >= 200:
            break
    _state, payload = _load_state_payload(db)
    po_map = _build_po_map_for_requests(db, [r.id for r in matched if getattr(r, "kind", None) == "supply"], is_admin=user.is_admin)
    return {"rows": _stock_request_rows(matched, payload, po_map=po_map, is_admin=user.is_admin),
            "visible": len(matched)}


@app.post("/api/approvals/{rid}/approve")
def approve_chained_request(rid: int, payload: dict = None, db: Session = Depends(get_db),
                            user: AuthUser = Depends(require_session),
x_edit_token: Optional[str] = Header(None)):
    """Supervisor approves a request and advances it to the next approver or admin.

    Approver permission decision (audit A12, documented): being the
    named current_approver is the authority — a supervisor needs no
    warehouse permission to approve/reject a request routed to them,
    and the requester can never approve their own. The approver
    account must still exist (fresh check inside the transaction)."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _check_no_maintenance(db, user.username, x_edit_token)
    if not db.query(User.id).filter(
            User.username == user.username).first():
        raise HTTPException(status_code=403, detail="حساب کاربری یافت نشد")
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username,
                     "approval_approve:%d" % rid, payload=_op_payload)
    if _seen is not None:
        return _seen
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.status != "awaiting_approval":
        raise HTTPException(status_code=409, detail="این درخواست در مرحلهٔ تایید سرپرست نیست")
    if (getattr(row, "current_approver", None) or "") != user.username:
        raise HTTPException(status_code=403, detail="این درخواست به شما ارجاع نشده است")
    if row.requester == user.username:
        raise HTTPException(status_code=403, detail="درخواست‌دهنده نمی‌تواند درخواست خودش را تایید کند")
    note = str((payload or {}).get("note") or "").strip()[:500]
    hist = _parse_approval_history(getattr(row, "approval_history", "[]"))
    now = server_now()
    hist.append({
        "approver": user.username,
        "action": "approved",
        "at": now.isoformat() + "Z",
        "note": note,
    })
    row.approval_history = json.dumps(hist)
    seen = {row.requester} | {str(h.get("approver") or "") for h in hist if isinstance(h, dict)}
    approver_user = db.query(User).filter(User.username == user.username).first()
    next_app = _effective_approver(
        db, getattr(approver_user, "approver", None) if approver_user else "",
        row.requester)
    if next_app in seen:
        next_app = ""
    state, data = _load_state_payload(db)
    if next_app:
        row.current_approver = next_app
        row.status = "awaiting_approval"
        details = ("تایید سرپرست (مرحله میانی): " + user.username + " درخواست تامین کاربر "
                   + row.requester + " را تایید و به سرپرست بعدی (" + next_app + ") ارجاع داد"
                   + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
                   + " — تعداد: " + _fmt_qty(row.qty)
                   + ((" — توضیح: " + note) if note else ""))
        scopes = ["log"]
    else:
        row.current_approver = None
        row.status = "pending"
        details = ("تایید نهایی سرپرست: " + user.username + " درخواست تامین کاربر "
                   + row.requester + " را تایید کرد و به کارتابل انباردار / ادمین ارسال شد"
                   + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
                   + " — تعداد: " + _fmt_qty(row.qty)
                   + ((" — توضیح: " + note) if note else ""))
        scopes = ["pur", "log"]
    _append_request_event(data, row, user.username, details)
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version, "forwardedTo": next_app,
              "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username, "approval_approve:%d" % rid,
               result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=scopes)
    return result


@app.post("/api/approvals/{rid}/reject")
def reject_chained_request(rid: int, payload: dict = None, db: Session = Depends(get_db),
                           user: AuthUser = Depends(require_session),
x_edit_token: Optional[str] = Header(None)):
    """Supervisor rejects a chained supply request before it reaches Admin."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _check_no_maintenance(db, user.username, x_edit_token)
    if not db.query(User.id).filter(
            User.username == user.username).first():
        raise HTTPException(status_code=403, detail="حساب کاربری یافت نشد")
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username,
                     "approval_reject:%d" % rid, payload=_op_payload)
    if _seen is not None:
        return _seen
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.status != "awaiting_approval":
        raise HTTPException(status_code=409, detail="این درخواست در مرحلهٔ تایید سرپرست نیست")
    if (getattr(row, "current_approver", None) or "") != user.username:
        raise HTTPException(status_code=403, detail="این درخواست به شما ارجاع نشده است")
    if row.requester == user.username:
        raise HTTPException(status_code=403, detail="درخواست‌دهنده نمی‌تواند درخواست خودش را رد کند")
    note = str((payload or {}).get("note") or "").strip()[:500]
    hist = _parse_approval_history(getattr(row, "approval_history", "[]"))
    now = server_now()
    hist.append({
        "approver": user.username,
        "action": "rejected",
        "at": now.isoformat() + "Z",
        "note": note,
    })
    row.approval_history = json.dumps(hist)
    row.current_approver = None
    row.status = "rejected"
    row.rejected_by = user.username
    row.rejected_at = now
    state, data = _load_state_payload(db)
    details = ("رد سرپرست: کاربر " + user.username + " درخواست تامین کاربر "
               + row.requester + " را رد کرد — قطعه: " + row.part_name
               + " — کد انبار: " + row.part_code + " — تعداد: " + _fmt_qty(row.qty)
               + ((" — علت: " + note) if note else ""))
    _append_request_event(data, row, user.username, details,
                          event_status="rejected")
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version,
              "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username, "approval_reject:%d" % rid,
               result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["log"])
    return result


@app.post("/api/stock-requests/{rid}/reject")
def reject_stock_request(rid: int, payload: dict = None, db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_session),
                         x_edit_token: Optional[str] = Header(None)):
    """Reject a pending request. No stock is touched; the decision is logged."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_permission(db, user.username, "stock_io")
    # v89: a reviewer decision needs the edit lock (same owned_lock() 409
    # as PUT /api/state).
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id, _op_payload, _seen = _op_begin(
        db, payload, user.username, "request_reject:%d" % rid)
    if _seen is not None:
        return _seen
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="این درخواست قبلاً پردازش شده است")
    # Stage C: rejecting is a deduction-request decision; a supply
    # request is cancelled or moved to the purchase list instead.
    if getattr(row, "kind", None) == "supply":
        raise HTTPException(
            status_code=409,
            detail="این یک درخواست تامین است و رد نمی‌شود — ادمین می‌تواند آن را لغو کند یا به لیست خرید اضافه کند")
    # v88: self-rejection, like self-approval, would let a requester decide
    # their own request (e.g. a preview user later granted edit permission).
    if row.requester == user.username:
        raise HTTPException(status_code=403, detail="درخواست‌دهنده نمی‌تواند درخواست خودش را رد کند")
    state, data = _load_state_payload(db)
    row.status = "rejected"
    row.rejected_by = user.username
    row.rejected_at = server_now()
    details = (_request_kind_label(row) + ": کاربر " + row.requester + " درخواست داد و کاربر "
               + user.username + " آن را رد کرد — قطعه: " + row.part_name
               + " — کد انبار: " + row.part_code + " — تعداد: " + _fmt_qty(row.qty)
               + " — پروژه: " + (row.project_name or "بدون پروژه هدف"))
    _append_request_event(data, row, user.username, details,
                          event_status="rejected")
    raw = _state_raw(db, data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    version = state.version
    result = {"ok": True, "version": version,
              "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username,
               "request_reject:%d" % rid, result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["log"])
    return result


@app.post("/api/stock-requests/{rid}/cancel")
def cancel_stock_request(rid: int, payload: dict = None, db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_session),
                         x_edit_token: Optional[str] = Header(None)):
    """The requester withdraws their own still-pending request.

    v88: an admin (or any reviewer with edit permission) may cancel any
    pending request — otherwise deleting a user orphaned their requests
    with nobody able to cancel them. Deleting a user still does NOT
    cascade-delete requests; the admin cancels them instead.
    """
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.requester != user.username:
        current = db.query(User).filter_by(username=user.username).first()
        if not current or not (current.is_admin or _user_permissions(current).get("stock_io")):
            raise HTTPException(status_code=403, detail="فقط صاحب درخواست یا کاربر مجاز انبار می‌تواند آن را لغو کند")
        # v89: a reviewer cancelling someone else's request acts with edit
        # access, so they must hold the edit lock (same owned_lock() 409 as
        # PUT /api/state). The requester cancelling their OWN request needs
        # no lock — a preview-only user cannot hold one.
        owned_lock(db, "edit", user.username, x_edit_token)
        _check_no_maintenance(db, user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id, _op_payload, _seen = _op_begin(
        db, payload, user.username, "request_cancel:%d" % rid)
    if _seen is not None:
        return _seen
    if row.status not in ("pending", "awaiting_approval"):
        raise HTTPException(status_code=409, detail="این درخواست قبلاً پردازش شده است")
    state, data = _load_state_payload(db)
    row.status = "canceled"
    row.current_approver = None
    row.canceled_by = user.username
    row.canceled_at = server_now()
    if row.requester == user.username:
        details = (_request_kind_label(row) + ": کاربر " + user.username + " درخواست خود را لغو کرد"
                   + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
                   + " — تعداد: " + _fmt_qty(row.qty)
                   + " — پروژه: " + (row.project_name or "بدون پروژه هدف"))
    else:
        details = (_request_kind_label(row) + ": کاربر " + user.username + " درخواست کاربر "
                   + row.requester + " را لغو کرد"
                   + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
                   + " — تعداد: " + _fmt_qty(row.qty)
                   + " — پروژه: " + (row.project_name or "بدون پروژه هدف"))
    _append_request_event(data, row, user.username, details,
                          event_status="cancelled")
    raw = _state_raw(db, data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    version = state.version
    result = {"ok": True, "version": version,
              "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username,
               "request_cancel:%d" % rid, result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["log"])
    return result


# ==== Purchase orders (سفارش خرید, v3.5.0 Stage D — «مدیریت خرید») ====
# Admin-only tab. State machine: requested (a queued supply row, or a
# computed shortage row in the tab) -> ordered (pending) -> completed /
# canceled. A row is created here the moment the admin confirms the
# order pop-up; completing it adds the received quantity to warehouse
# stock exactly like a manual stock-in (see openStockIn: part.qty += q
# plus one 'in' log entry), and moves the linked supply row to
# 'completed' so the requester sees the arrival in their own list.
# Arrival notification: the requester's «درخواست‌های من» poll
# (GET /api/stock-requests/mine, 5s) detects the transition to
# 'completed' and toasts them — the live /new feed cannot carry it,
# because its `after` id cursor has already passed the row by the time
# it completes. The toast fires only in that per-user poll, so no other
# user, editor or admin ever receives it as a user notification.
_IRAN_TZ_OFFSET = timedelta(hours=3, minutes=30)
_WORK_WEEKDAYS = {5, 6, 0, 1, 2}  # Saturday..Wednesday (excludes Thu=3, Fri=4)
_VENDOR_DIGIT_TRANS = str.maketrans(
    "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9"
    "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669",
    "01234567890123456789",
)
_VENDOR_CHAR_TRANS = str.maketrans({
    "\u064a": "\u06cc",  # Arabic yeh -> Persian yeh
    "\u0649": "\u06cc",
    "\u0643": "\u06a9",  # Arabic kaf -> Persian kaf
    "\u0629": "\u0647",  # teh marbuta -> heh
    "\u0623": "\u0627",  # alef forms -> alef
    "\u0625": "\u0627",
    "\u0622": "\u0627",
})


def _clean_vendor_display(raw):
    """Collapse repeated whitespace while keeping clean single spaces for display."""
    text = str(raw or "").replace("\u200c", " ").replace("\u200d", "").replace("\ufeff", "")
    return re.sub(r"\s+", " ", text).strip()


def _norm_vendor_key(raw):
    """Canonical spaceless normalization key so adding/removing spaces never creates a duplicate vendor."""
    s = _clean_vendor_display(raw).translate(_VENDOR_CHAR_TRANS).translate(_VENDOR_DIGIT_TRANS).lower()
    return re.sub(r"[\s\u200c\u200d_\-]+", "", s)


def _levenshtein_dist(a, b):
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    if abs(la - lb) > 3:
        return abs(la - lb)
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def _resolve_or_create_vendor(db, raw_name, actor="", created_out=None):
    """Return existing Vendor matching canonical spaceless key, or create one.

    created_out (list) receives the new vendor when one was created, so
    the caller can record the vendor_add warehouse event (v3.8.14).
    """
    disp = _clean_vendor_display(raw_name)[:200]
    nk = _norm_vendor_key(disp)
    if not disp or not nk:
        return None
    v = db.query(Vendor).filter(Vendor.norm_key == nk).first()
    if v:
        return v
    now = server_now()
    v = Vendor(name=disp, norm_key=nk, created_by=actor or "", created_at=now, updated_at=now)
    db.add(v)
    db.flush()
    if created_out is not None:
        created_out.append(v)
    return v


def _po_order_dt_iran(po):
    """Return order timestamp normalized to Iran local naive datetime."""
    raw = getattr(po, "order_date", "") or ""
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc).replace(tzinfo=None) + _IRAN_TZ_OFFSET
            return dt
        except ValueError:
            pass
    fallback = getattr(po, "ordered_at", None) or getattr(po, "created_at", None)
    return (fallback + _IRAN_TZ_OFFSET) if fallback else None


def _working_days_sat_wed(start_dt, end_dt):
    """Count exact working days (Sat..Wed, skipping Thu & Fri) between two local datetimes.

    Item 9 rule: an order placed or goods actually received on Thu/Fri
    counts that endpoint day fractionally (the company demonstrably
    worked/received that day), so a Thu->Fri delivery is ~1 working day,
    never 0.  Thu/Fri days strictly inside the interval are still the
    weekend and are skipped, so every historical Sat..Wed-endpoint value
    is unchanged.
    """
    if not start_dt or not end_dt or end_dt <= start_dt:
        return 0.0
    d0 = start_dt.date()
    d1 = end_dt.date()
    if (d1 - d0).days > 3650:
        return 0.0
    total = 0.0
    cur = d0
    while cur <= d1:
        if cur.weekday() in _WORK_WEEKDAYS or cur in (d0, d1):
            day_start = datetime.combine(cur, datetime.min.time())
            day_end = datetime.combine(cur + timedelta(days=1), datetime.min.time())
            a = start_dt if start_dt > day_start else day_start
            b = end_dt if end_dt < day_end else day_end
            if b > a:
                total += (b - a).total_seconds() / 86400.0
        cur += timedelta(days=1)
    return round(max(0.0, total), 2)


def _po_working_days(po):
    """Return working-day lead time for completed POs, or None while still open/canceled."""
    if getattr(po, "status", None) != "completed" or not getattr(po, "completed_at", None):
        return None
    start_ir = _po_order_dt_iran(po)
    if not start_ir:
        return None
    end_ir = po.completed_at + _IRAN_TZ_OFFSET
    return _working_days_sat_wed(start_ir, end_ir)


def _compute_vendor_lead_stats(durations, manual_lead_days=None):
    """IQR-trimmed + recency-weighted working-day lead-time statistics."""
    clean = [float(x) for x in durations if x is not None and x >= 0]
    n = len(clean)
    if n == 0:
        est = round(float(manual_lead_days), 1) if manual_lead_days is not None else None
        return {
            "sampleCount": 0,
            "estimatedWorkingDays": est,
            "estimateSource": "manual" if est is not None else "none",
            "simpleMean": None,
            "median": None,
            "minDays": None,
            "maxDays": None,
            "p80Days": None,
            "stdDev": None,
            "outlierCount": 0,
            "reliability": "بدون سابقه تحویل",
            "method": "ثبت دستی یا منتظر اولین تکمیل خرید",
        }
    s_sorted = sorted(clean)
    simple_mean = sum(clean) / n
    mid = n // 2
    median = s_sorted[mid] if (n % 2 == 1) else ((s_sorted[mid - 1] + s_sorted[mid]) / 2.0)
    min_d = s_sorted[0]
    max_d = s_sorted[-1]
    p80_idx = min(n - 1, int(math.floor(0.8 * (n - 1))))
    p80_d = s_sorted[p80_idx]
    var = sum((x - simple_mean) ** 2 for x in clean) / n
    std_dev = math.sqrt(var)

    # Outlier filtering (IQR fence) when >= 4 deliveries exist so one anomaly does not skew normal lead time
    outlier_cnt = 0
    used = clean
    if n >= 4:
        q1 = s_sorted[max(0, n // 4)]
        q3 = s_sorted[min(n - 1, (3 * n) // 4)]
        iqr = q3 - q1
        lo = q1 - 1.5 * iqr
        hi = q3 + 1.5 * iqr
        trimmed = [x for x in clean if lo <= x <= hi]
        if len(trimmed) >= max(2, n // 2):
            outlier_cnt = n - len(trimmed)
            used = trimmed

    # Recency-weighted mean over kept chronological observations (recent orders weigh more)
    w_sum = 0.0
    v_sum = 0.0
    m = len(used)
    for idx, val in enumerate(used):
        w = 1.0 + (idx / max(1, m))
        w_sum += w
        v_sum += w * val
    est = round(v_sum / w_sum, 1) if w_sum > 0 else round(simple_mean, 1)
    cv = (std_dev / simple_mean) if simple_mean > 0.25 else 0.0
    if n < 2:
        rel = "اولین داده ثبت‌شده"
    elif cv <= 0.25:
        rel = "پایدار و قابل پیش‌بینی"
    elif cv <= 0.55:
        rel = "نوسان متوسط"
    else:
        rel = "نوسان بالا"
    return {
        "sampleCount": n,
        "estimatedWorkingDays": est,
        "estimateSource": "calculated",
        "simpleMean": round(simple_mean, 1),
        "median": round(median, 1),
        "minDays": round(min_d, 1),
        "maxDays": round(max_d, 1),
        "p80Days": round(p80_d, 1),
        "stdDev": round(std_dev, 1),
        "outlierCount": outlier_cnt,
        "reliability": rel,
        "method": "میانگین وزن‌دار سفارش‌های اخیر با حذف داده‌های پرت (روزهای کاری شنبه تا چهارشنبه؛ ثبت یا تحویل پنجشنبه/جمعه همان روز شمرده می‌شود)",
    }


def _sync_vendors_from_data(db, data, commit=True):
    """Ensure every distinct supplier already on parts or POs exists in vendors table.

    Explicit write path only (POST /api/vendors/sync): the vendor GET
    endpoints used to call this, so merely opening the vendors page
    wrote rows with no audit trail. Returns (created, relinked) counts.
    """
    changed = False
    created = 0
    relinked = 0
    by_key = {v.norm_key: v for v in db.query(Vendor).all()}
    parts = [p for p in data.get("parts", []) if isinstance(p, dict)]
    now = server_now()
    for p in parts:
        raw = p.get("source") or ""
        disp = _clean_vendor_display(raw)[:200]
        nk = _norm_vendor_key(disp)
        if not disp or not nk:
            continue
        if nk not in by_key:
            v = Vendor(name=disp, norm_key=nk, created_by="system", created_at=now, updated_at=now)
            db.add(v)
            db.flush()
            by_key[nk] = v
            changed = True
            created += 1
    # Distinct supplier names only — never load the whole PO history.
    # v3.8.42: chosen/suggested-only and stock-in-event-only suppliers
    # are real history too (picker/proposal already see them); sync
    # must register them or the vendors page never shows them.
    _sync_names = set()
    for _col in (PurchaseOrder.supplier, PurchaseOrder.chosen_supplier,
                 PurchaseOrder.suggested_supplier):
        for (sup,) in (db.query(_col).filter(_col != "")
                       .distinct().all()):
            _sync_names.add(sup)
    for (sup,) in (db.query(WarehouseLog.source)
                   .filter(WarehouseLog.action.in_(("in", "add")),
                           WarehouseLog.source != "")
                   .distinct().all()):
        _sync_names.add(sup)
    for sup in sorted(_sync_names):
        disp = _clean_vendor_display(sup)[:200]
        nk = _norm_vendor_key(disp)
        if not disp or not nk:
            continue
        v = by_key.get(nk)
        if not v:
            v = Vendor(name=disp, norm_key=nk, created_by="system", created_at=now, updated_at=now)
            db.add(v)
            db.flush()
            by_key[nk] = v
            changed = True
            created += 1
        # Only relink unassigned rows: a valid differing vendor_id is
        # the attribution of record; sync must not silently move an
        # order's spend to another vendor (v3.8.42).
        updated = (db.query(PurchaseOrder)
                   .filter(PurchaseOrder.supplier == sup,
                           PurchaseOrder.vendor_id.is_(None))
                   .update({"vendor_id": v.id, "supplier": v.name},
                           synchronize_session=False))
        if updated:
            changed = True
            relinked += int(updated)
    if changed and commit:
        db.commit()
    return created, relinked


def _po_effective_vendor_key(po, parts_map):
    if getattr(po, "vendor_id", None):
        return ("id", po.vendor_id)
    sup = getattr(po, "supplier", "") or (parts_map.get(str(po.part_id), {}).get("source") if po.part_id else "") or ""
    nk = _norm_vendor_key(sup)
    return ("nk", nk) if nk else None


def _build_vendor_summary_map(db, data):
    """Aggregate parts, PO history, spend, first/last dates, and lead-time stats per vendor.

    v3.8.15: counts/spend/dates are aggregated in SQL. The previous
    implementation loaded every purchase order into Python on each
    vendors-page open (15.9 s at 274k orders in the 15-year capacity
    proof). Assignment semantics are unchanged: a PO belongs to its
    vendor_id when that vendor exists, otherwise to the vendor whose
    normalized key matches the PO supplier name, otherwise the part's
    source. Unassigned rows are aggregated per distinct supplier (or
    per part when the supplier is empty) and mapped in Python, so the
    fallback costs distinct names, not history size. Lead-time
    durations keep the newest 200 valid working-day values per vendor,
    streamed newest-first and stopped as soon as every vendor that has
    completed orders is full.
    """
    import types as _types
    vendors = db.query(Vendor).order_by(Vendor.name.asc()).all()
    parts = [p for p in data.get("parts", []) if isinstance(p, dict)]
    parts_map = {str(p.get("id")): p for p in parts if p.get("id")}
    by_id = {v.id: v for v in vendors}
    by_nk = {v.norm_key: v for v in vendors}
    agg = {
        v.id: {
            "parts": [],
            "pos": [],
            "durations": [],
            "totalOrders": 0,
            "completedOrders": 0,
            "pendingOrders": 0,
            "canceledOrders": 0,
            "totalSpend": 0.0,
            "dates": [],
        }
        for v in vendors
    }
    for p in parts:
        nk = _norm_vendor_key(p.get("source") or "")
        v = by_nk.get(nk) if nk else None
        if v:
            agg[v.id]["parts"].append(p)
    if not vendors:
        return vendors, agg

    # po.price is the row total for qty_ordered; an order closed short
    # after a partial receive only spent the received share of it.
    # qty_received == 0 on a completed row is a legacy/imported order
    # from before receive tracking: count it in full. Ordered rows
    # count their full price; canceled rows spend nothing.
    _adjusted = case(
        (and_(PurchaseOrder.qty_ordered > 0,
              PurchaseOrder.qty_received > 0,
              PurchaseOrder.qty_received < PurchaseOrder.qty_ordered),
         PurchaseOrder.price * PurchaseOrder.qty_received
         / PurchaseOrder.qty_ordered),
        else_=PurchaseOrder.price)
    _spend = case(
        (and_(PurchaseOrder.status == "completed",
              PurchaseOrder.closed_short_zero.is_(True)), 0),
        (PurchaseOrder.status == "completed", _adjusted),
        (PurchaseOrder.status == "ordered", PurchaseOrder.price),
        else_=0)
    _date_str = func.coalesce(
        func.nullif(func.substr(PurchaseOrder.order_date, 1, 10), ""),
        func.strftime("%Y-%m-%d", PurchaseOrder.created_at))
    _agg_cols = (
        func.count(PurchaseOrder.id),
        func.coalesce(func.sum(case(
            (PurchaseOrder.status == "completed", 1), else_=0)), 0),
        func.coalesce(func.sum(case(
            (PurchaseOrder.status == "ordered", 1), else_=0)), 0),
        func.coalesce(func.sum(case(
            (PurchaseOrder.status == "canceled", 1), else_=0)), 0),
        func.coalesce(func.sum(_spend), 0),
        func.min(_date_str), func.max(_date_str))

    def _merge(bucket, row):
        total, completed, pending, canceled, spend, first, last = row
        bucket["totalOrders"] += int(total or 0)
        bucket["completedOrders"] += int(completed or 0)
        bucket["pendingOrders"] += int(pending or 0)
        bucket["canceledOrders"] += int(canceled or 0)
        bucket["totalSpend"] += float(spend or 0.0)
        for d in (first, last):
            if d:
                bucket["dates"].append(str(d))

    vendor_ids = [v.id for v in vendors]
    assigned = PurchaseOrder.vendor_id.in_(vendor_ids)
    assigned_total = 0
    for row in (db.query(PurchaseOrder.vendor_id, *_agg_cols)
                .filter(assigned)
                .group_by(PurchaseOrder.vendor_id).all()):
        assigned_total += int(row[1] or 0)
        _merge(agg[row[0]], row[1:])
    # The fallback aggregates scan the PO table; skip them entirely
    # when every order already carries a known vendor_id (the normal
    # case once vendors are assigned — two full scans saved).
    if assigned_total >= (db.query(func.count(PurchaseOrder.id))
                          .scalar() or 0):
        unassigned = None
    else:
        unassigned = or_(PurchaseOrder.vendor_id.is_(None),
                         not_(assigned))
    # Fallback by supplier name: one aggregate row per distinct name.
    for row in (() if unassigned is None else
                db.query(PurchaseOrder.supplier, *_agg_cols)
                .filter(unassigned, PurchaseOrder.supplier.isnot(None),
                        PurchaseOrder.supplier != "")
                .group_by(PurchaseOrder.supplier).all()):
        nk = _norm_vendor_key(row[0] or "")
        v = by_nk.get(nk) if nk else None
        if v:
            _merge(agg[v.id], row[1:])
    # v3.8.42: fallback by chosen, then suggested supplier when the
    # PO supplier text is empty — same attribution the picker and
    # supplier-history already used, so vendor totals reconcile.
    for _col, _prior in ((PurchaseOrder.chosen_supplier, ()),
                         (PurchaseOrder.suggested_supplier,
                          (PurchaseOrder.chosen_supplier,))):
        _conds = [unassigned,
                  or_(PurchaseOrder.supplier.is_(None),
                      PurchaseOrder.supplier == ""),
                  _col.isnot(None), _col != ""]
        for _pc in _prior:
            _conds.append(or_(_pc.is_(None), _pc == ""))
        for row in (() if unassigned is None else
                    db.query(_col, *_agg_cols)
                    .filter(*_conds).group_by(_col).all()):
            nk = _norm_vendor_key(row[0] or "")
            v = by_nk.get(nk) if nk else None
            if v:
                _merge(agg[v.id], row[1:])
    # Fallback by the part's source when the PO carries no supplier.
    for row in (() if unassigned is None else
                db.query(PurchaseOrder.part_id, *_agg_cols)
                .filter(unassigned,
                        or_(PurchaseOrder.supplier.is_(None),
                            PurchaseOrder.supplier == ""),
                        or_(PurchaseOrder.chosen_supplier.is_(None),
                            PurchaseOrder.chosen_supplier == ""),
                        or_(PurchaseOrder.suggested_supplier.is_(None),
                            PurchaseOrder.suggested_supplier == ""))
                .group_by(PurchaseOrder.part_id).all()):
        sup = (parts_map.get(str(row[0]), {}).get("source")
               if row[0] else "") or ""
        nk = _norm_vendor_key(sup)
        v = by_nk.get(nk) if nk else None
        if v:
            _merge(agg[v.id], row[1:])

    # Lead-time durations: newest 200 valid values per vendor. Stream
    # completed orders newest-first (ix_po_status_orderdate serves the
    # order), compute working days only for vendors still collecting,
    # and stop once every vendor with completed orders is full.
    wanted = {vid for vid, b in agg.items() if b["completedOrders"] > 0}
    collected = {vid: [] for vid in wanted}
    if wanted:
        # supplier/part_id only feed the unassigned fallback; leaving
        # them out keeps the stream on the covering durations index.
        stream = (db.query(PurchaseOrder.vendor_id,
                           PurchaseOrder.supplier
                           if unassigned is not None else literal_column("''"),
                           PurchaseOrder.part_id
                           if unassigned is not None else literal_column("''"),
                           PurchaseOrder.order_date,
                           PurchaseOrder.ordered_at,
                           PurchaseOrder.created_at,
                           PurchaseOrder.completed_at,
                           PurchaseOrder.id)
                  .filter(PurchaseOrder.status == "completed",
                          PurchaseOrder.closed_short_zero.isnot(True))
                  .order_by(PurchaseOrder.order_date.desc(),
                            PurchaseOrder.id.desc())
                  .yield_per(1000))
        for (vendor_id, supplier, part_id, order_date, ordered_at,
             created_at, completed_at, po_id) in stream:
            if not wanted:
                break
            v = by_id.get(vendor_id) if vendor_id else None
            if v is None:
                sup = supplier or (parts_map.get(str(part_id), {})
                                   .get("source") if part_id else "") or ""
                nk = _norm_vendor_key(sup)
                v = by_nk.get(nk) if nk else None
            if v is None or v.id not in wanted:
                continue
            wd = _po_working_days(_types.SimpleNamespace(
                status="completed", order_date=order_date,
                ordered_at=ordered_at, created_at=created_at,
                completed_at=completed_at))
            if wd is None:
                continue
            collected[v.id].append(
                ((0 if order_date is None else 1, order_date or "", po_id),
                 wd))
            if len(collected[v.id]) >= 200:
                wanted.discard(v.id)
        for vid, rows in collected.items():
            rows.sort(key=lambda r: r[0])
            agg[vid]["durations"] = [wd for _key, wd in rows]
    return vendors, agg

def _vendor_row(v, bucket):
    dates = sorted(d for d in bucket["dates"] if d)
    stats = _compute_vendor_lead_stats(bucket["durations"], v.manual_lead_days)
    return {
        "id": v.id,
        "name": v.name,
        "normKey": v.norm_key,
        "website": v.website or "",
        "phone": v.phone or "",
        "mobile": v.mobile or "",
        "contactPerson": v.contact_person or "",
        "address": v.address or "",
        "categoryTags": v.category_tags or "",
        "notes": v.notes or "",
        "manualLeadDays": v.manual_lead_days,
        "partsCount": len(bucket["parts"]),
        "totalOrders": bucket["totalOrders"],
        "completedOrders": bucket["completedOrders"],
        "pendingOrders": bucket["pendingOrders"],
        "canceledOrders": bucket["canceledOrders"],
        "totalSpend": round(bucket["totalSpend"], 2),
        "firstOrderDate": dates[0] if dates else "",
        "lastOrderDate": dates[-1] if dates else "",
        "estimatedLeadDays": stats["estimatedWorkingDays"],
        "leadStats": stats,
        "createdAt": (v.created_at.isoformat() + "Z") if v.created_at else "",
    }


def _purchase_order_row(po):
    """JSON view for a purchase order; timestamps are server-time ISO UTC."""
    def stamp(value):
        return value.isoformat() + "Z" if value else ""
    try:
        source_ref = json.loads(po.source_ref or "[]")
    except (TypeError, ValueError):
        source_ref = []
    qty_ord = float(po.qty_ordered or 0.0)
    qty_rec = float(po.qty_received or 0.0)
    qty_rem = max(0.0, qty_ord - qty_rec)
    w_days = _po_working_days(po)
    return {"id": po.id, "sourceKind": po.source_kind,
            "supplyRequestId": po.supply_request_id,
            "partId": po.part_id, "partCode": po.part_code,
            "partName": po.part_name, "unit": po.unit,
            "qtyNeeded": po.qty_needed, "qtyOrdered": qty_ord,
            "qtyReceived": qty_rec, "qtyRemaining": qty_rem,
            "isPartial": bool(po.status == "ordered" and qty_rec > 1e-9),
            "status": po.status,
            "link": po.link, "price": po.price,
            "orderDate": po.order_date, "orderCode": po.order_code,
            "supplier": getattr(po, "supplier", "") or "",
            "vendorId": getattr(po, "vendor_id", None),
            "workingDays": w_days,
            "sourceRef": source_ref, "requester": po.requester,
            "projectName": po.project_name,
            "orderedBy": po.ordered_by or "",
            "orderedAt": stamp(po.ordered_at),
            "completedBy": po.completed_by or "",
            "completedAt": stamp(po.completed_at),
            "canceledBy": po.canceled_by or "",
            "canceledAt": stamp(po.canceled_at),
            "createdAt": stamp(po.created_at),
            "isUnregistered": bool(getattr(po, "is_unregistered", 0)),
            "closedShortZero": bool(getattr(po, "closed_short_zero", False)),
            "itemMpn": getattr(po, "item_mpn", "") or "",
            "itemManufacturer": getattr(po, "item_manufacturer", "") or "",
            "itemValue": getattr(po, "item_value", "") or "",
            "itemLink": getattr(po, "item_link", "") or "",
            "similarAck": getattr(po, "similar_ack", "") or "",
            "orderSource": getattr(po, "order_source", "") or "",
            "suggestedSupplier": getattr(po, "suggested_supplier", "") or "",
            "suggestedVendorId": getattr(po, "suggested_vendor_id", None),
            "suggestedLink": getattr(po, "suggested_link", "") or "",
            "chosenSupplier": getattr(po, "chosen_supplier", "") or "",
            "chosenVendorId": getattr(po, "chosen_vendor_id", None),
            "chosenLink": getattr(po, "chosen_link", "") or "",
            "chosenSource": getattr(po, "chosen_source", "") or "",
            "chosenBy": getattr(po, "chosen_by", "") or "",
            "chosenAt": stamp(getattr(po, "chosen_at", None))}


def _parse_po_datetime(value):
    """Parse the order pop-up's datetime-local value to a normalized
    'YYYY-MM-DDTHH:MM' string, or None when it is not a date+time."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    if dt.year < 2000 or dt.year > 2100:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M")


def _validate_po_fields(body, partial=False):
    """Validate order pop-up fields; Persian messages, like the rest of
    the API. Returns the cleaned values present in `body` (all of them
    for a create, only the supplied ones for a PATCH)."""
    body = body or {}
    out = {}

    def need_qty(key, label):
        value = _finite_number(body.get(key), label + " نامعتبر است",
                               lo=0, hi=1000000)
        if value <= 0:
            raise HTTPException(status_code=400, detail=label + " باید بیشتر از صفر باشد")
        return value

    if not partial or "qtyOrdered" in body:
        out["qty_ordered"] = need_qty("qtyOrdered", "تعداد سفارش")
    if "qtyNeeded" in body:
        out["qty_needed"] = _finite_number(
            body.get("qtyNeeded"),
            "تعداد موردنیاز نمی‌تواند منفی باشد", lo=0, hi=1000000)
    if not partial or "price" in body:
        if body.get("price") is None or str(body.get("price")).strip() == "":
            raise HTTPException(status_code=400, detail="قیمت خرید را وارد کنید")
        out["price"] = _finite_number(
            body.get("price"), "قیمت خرید نامعتبر است",
            lo=0, hi=1e15)
    if not partial or "orderDate" in body:
        parsed = _parse_po_datetime(body.get("orderDate"))
        if parsed is None:
            raise HTTPException(status_code=400, detail="تاریخ و ساعت خرید نامعتبر است")
        _today = (server_now() + TEHRAN_OFFSET).date().isoformat()
        if parsed[:10] > _today:
            raise HTTPException(
                status_code=400,
                detail="تاریخ سفارش خرید نمی‌تواند در آینده باشد")
        out["order_date"] = parsed
    if not partial or "orderCode" in body:
        code = str(body.get("orderCode") or "").strip()
        if not code:
            raise HTTPException(status_code=400, detail="کد سفارش را وارد کنید")
        if len(code) > 100:
            raise HTTPException(status_code=400, detail="کد سفارش نمی‌تواند بیشتر از 100 نویسه باشد")
        out["order_code"] = code
    if "link" in body:
        link = str(body.get("link") or "").strip()
        if link:
            if len(link) > 2000 or not (link.startswith("http://") or link.startswith("https://")):
                raise HTTPException(status_code=400, detail="لینک خرید باید با http:// یا https:// شروع شود")
        out["link"] = link
    if "sourceRef" in body:
        if not isinstance(body.get("sourceRef"), list):
            raise HTTPException(status_code=400,
                                detail="منبع نیاز سفارش نامعتبر است")
        _sr = json.dumps(body["sourceRef"], ensure_ascii=False)
        if len(_sr) > 8000:
            raise HTTPException(status_code=400,
                                detail="منبع نیاز سفارش بیش از حد طولانی است")
        out["source_ref"] = _sr
    if "supplier" in body:
        out["supplier"] = _clean_vendor_display(body.get("supplier"))[:200]
    return out


def _append_purchase_event(data, po, actor, details, action_type="purchase_create",
                           event_status="", changes=None, qty=None,
                           qty_before=None, qty_after=None, delta=None):
    """One warehouse event for a purchase-order lifecycle action.

    v3.8.14: purchases have their own kinds (they used to reuse
    part_request and badge as «درخواست کسر»), the order code/supplier
    travel as fields, and receives carry the stock balance.
    """
    logs = data.setdefault("logs", [])
    logs.append(_warehouse_event(
        actor, action_type, action_type, po.part_name, details,
        entity_type="purchase_orders", entity_id=str(po.id),
        part_id=po.part_id, stock_code=po.part_code,
        qty=po.qty_ordered if qty is None else qty,
        qty_before=qty_before, qty_after=qty_after, delta=delta,
        supplier=getattr(po, "supplier", "") or "",
        project=po.project_name, purchase_order_code=po.order_code,
        buy_date=(po.order_date or "")[:10], event_status=event_status,
        changes=changes))
    trim_state_payload(data)


def _append_vendor_event_to(data, vendor, actor, action_type, details,
                            event_status="", changes=None):
    data.setdefault("logs", []).append(_warehouse_event(
        actor, action_type, action_type, vendor.name, details,
        entity_type="vendors", entity_id=str(vendor.id),
        supplier=vendor.name, event_status=event_status, changes=changes))
    trim_state_payload(data)


def _fulfil_pending_reservations(data, part_id):
    """Server-side port of the frontend fulfilPending() (openStockIn):
    when stock arrives, pending reservations for the part become active
    (merged into an active twin for the same project/prodCode when one
    exists), oldest first. Returns how many units were fulfilled."""
    part = next((p for p in (data or {}).get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == str(part_id)), None)
    if not part:
        return 0
    _on_hand, available = _stock_request_stock(data, part_id)
    if available is None or available <= 0:
        return 0
    reservations = data.setdefault("reservations", [])
    pending = [r for r in reservations if isinstance(r, dict)
               and str(r.get("partId")) == str(part_id)
               and r.get("status") == "pending"]
    pending.sort(key=lambda r: str(r.get("createdAt") or ""))
    fulfilled = 0.0
    for r in pending:
        if available <= 0:
            break
        try:
            qty = float(r.get("qty") or 0)
        except (TypeError, ValueError):
            continue
        take = min(qty, available)
        if take <= 0:
            continue
        twin = next((x for x in reservations
                     if x is not r and isinstance(x, dict)
                     and str(x.get("prjId")) == str(r.get("prjId"))
                     and str(x.get("partId")) == str(part_id)
                     and x.get("status") == "active"
                     and str(x.get("prodCode") or "") == str(r.get("prodCode") or "")),
                    None)
        if take >= qty:
            r["status"] = "active"
            if twin:
                try:
                    twin["qty"] = float(twin.get("qty") or 0) + qty
                except (TypeError, ValueError):
                    pass
                reservations[:] = [x for x in reservations if x is not r]
        else:
            r["qty"] = qty - take
            if twin:
                try:
                    twin["qty"] = float(twin.get("qty") or 0) + take
                except (TypeError, ValueError):
                    pass
            else:
                reservations.append({"id": secrets.token_urlsafe(12),
                                     "prjId": r.get("prjId"),
                                     "partId": part_id, "qty": take,
                                     "purpose": r.get("purpose") or "",
                                     "prodCode": r.get("prodCode") or "",
                                     "createdAt": r.get("createdAt"),
                                     "status": "active"})
        fulfilled += take
        available -= take
    return fulfilled


def _save_state_with_version(db, state, data):
    # Pending warehouse-log rows appended by server endpoints go to the
    # indexed table in the caller's transaction; the blob never carries
    # history again.
    pending_logs = data.get("logs") if isinstance(data, dict) else None
    if isinstance(pending_logs, list) and pending_logs:
        _insert_warehouse_logs(db, pending_logs, dedupe=True)
    if isinstance(data, dict):
        data["logs"] = []
    trim_state_payload(data)
    raw = _state_raw(db, data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    return state.version


@app.get("/api/purchase-orders")
def list_purchase_orders(status: str = "", limit: int = 500, offset: int = 0,
                         q: str = "", supplier: str = "", vendor_id: int = 0,
                         part_id: str = "", order_code: str = "",
                         requester: str = "", project: str = "",
                         source_kind: str = "", date_from: str = "",
                         date_to: str = "", sort: str = "date_desc",
                         summary: int = 0, aggregate: str = "",
                         cursor: str = "",
                         db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_admin)):
    """Purchase orders, newest first — server-paginated (v3.7.0).

    No parameters keeps the old response shape (newest 500). With
    status/limit/offset/q/... the whole history stays reachable and
    searchable without loading it into the browser: `total` is the
    filtered count, `summary` (summary=1) carries unfiltered KPI
    aggregates, and aggregate=ordered_by_part returns remaining ordered
    quantity per part (shortage math must see every open order, however
    old — the old newest-500 window could hide one and double-buy).
    Admin-only (403 for everyone else).
    """
    if aggregate == "ordered_by_part":
        rows = (db.query(
            PurchaseOrder.part_id,
            func.sum(PurchaseOrder.qty_ordered - PurchaseOrder.qty_received))
            .filter(PurchaseOrder.status == "ordered")
            .group_by(PurchaseOrder.part_id).all())
        return {"orderedByPart": {str(pid): float(rem or 0)
                                  for pid, rem in rows if pid and rem}}
    query = db.query(PurchaseOrder)
    wanted = (status or "").strip()
    if wanted == "history":
        query = query.filter(PurchaseOrder.status.in_(("completed", "canceled")))
    elif wanted in ("ordered", "completed", "canceled"):
        query = query.filter(PurchaseOrder.status == wanted)
    elif wanted and wanted != "all":
        raise HTTPException(status_code=400, detail="وضعیت سفارش نامعتبر است")
    if supplier:
        query = query.filter(PurchaseOrder.supplier == supplier)
    if vendor_id:
        query = query.filter(PurchaseOrder.vendor_id == vendor_id)
    if part_id:
        query = query.filter(PurchaseOrder.part_id == part_id)
    if order_code:
        query = query.filter(PurchaseOrder.order_code == order_code)
    if requester:
        query = query.filter(PurchaseOrder.requester == requester)
    if project:
        query = query.filter(PurchaseOrder.project_name == project)
    if source_kind in ("supply", "shortage"):
        query = query.filter(PurchaseOrder.source_kind == source_kind)
    # Literal text (not func.* with bound parameters) so SQLite matches
    # the ix_po_date_expr / ix_po_status_date_expr expression indexes
    # exactly; with bound parameters the planner cannot prove the
    # expression is the indexed one and sorts the whole history.
    date_expr = literal_column(
        "coalesce(nullif(purchase_orders.order_date, ''), "
        "strftime('%Y-%m-%dT%H:%M', purchase_orders.created_at))")
    if date_from:
        query = query.filter(date_expr >= date_from)
    if date_to:
        query = query.filter(date_expr <= date_to + "T23:59"
                             if len(date_to) == 10 else date_expr <= date_to)
    for neg, value in _log_query_tokens(q):
        hit = PurchaseOrder.search_text.like(
            "%" + _like_escape(value) + "%", escape="\\")
        query = query.filter(not_(hit) if neg else hit)
    total = query.count()
    limit = max(1, min(int(limit or 500), 1000))
    offset = max(0, int(offset or 0))
    sort_key = sort if sort in ("date_desc", "date_asc", "price_desc",
                                "price_asc", "supplier", "part") \
        else "date_desc"
    sorters = {
        "date_desc": (date_expr.desc(), PurchaseOrder.id.desc()),
        "date_asc": (date_expr.asc(), PurchaseOrder.id.asc()),
        "price_desc": (PurchaseOrder.price.desc(), PurchaseOrder.id.desc()),
        "price_asc": (PurchaseOrder.price.asc(), PurchaseOrder.id.desc()),
        "supplier": (PurchaseOrder.supplier.asc(), PurchaseOrder.id.desc()),
        "part": (PurchaseOrder.part_name.asc(), PurchaseOrder.id.desc()),
    }
    # v3.8.15 keyset pagination for the date sorts: offset paging walks
    # every skipped row (1.7 s at offset 200k in the capacity proof),
    # while a (date, id) cursor seeks straight into the expression
    # index. Offset stays supported for existing callers; the response
    # carries nextCursor so callers can switch to seeking.
    cursor_date = None
    if cursor:
        if sort_key not in ("date_desc", "date_asc"):
            raise HTTPException(status_code=400,
                                detail="نشانگر صفحه برای این مرتب‌سازی معتبر نیست")
        try:
            decoded = json.loads(base64.urlsafe_b64decode(
                cursor.encode("ascii")).decode("utf-8"))
            cursor_date, cursor_id = str(decoded[0]), int(decoded[1])
        except Exception:
            raise HTTPException(status_code=400,
                                detail="نشانگر صفحه نامعتبر است")
        if sort_key == "date_desc":
            query = query.filter(or_(
                date_expr < cursor_date,
                and_(date_expr == cursor_date,
                     PurchaseOrder.id < cursor_id)))
        else:
            query = query.filter(or_(
                date_expr > cursor_date,
                and_(date_expr == cursor_date,
                     PurchaseOrder.id > cursor_id)))
        offset = 0
    dated = query.add_columns(date_expr.label("_sort_date")) \
        if sort_key in ("date_desc", "date_asc") else None
    if dated is not None:
        # One extra row proves hasMore exactly, cursor or offset alike.
        pairs = (dated.order_by(*sorters[sort_key])
                 .offset(offset).limit(limit + 1).all())
        has_more = len(pairs) > limit
        pairs = pairs[:limit]
        rows = [po for po, _d in pairs]
        last_date = pairs[-1][1] if pairs else None
    else:
        rows = (query.order_by(*sorters[sort_key])
                .offset(offset).limit(limit).all())
        last_date = None
        has_more = offset + len(rows) < total
    next_cursor = None
    if has_more and rows and last_date is not None:
        next_cursor = base64.urlsafe_b64encode(json.dumps(
            [str(last_date), rows[-1].id]).encode("utf-8")).decode("ascii")
    out = {"rows": [_purchase_order_row(r) for r in rows],
           "visible": len(rows), "total": total,
           "limit": limit, "offset": offset,
           "hasMore": has_more, "nextCursor": next_cursor}
    if summary:
        # price is the row total; a completed order closed short after a
        # partial receive only spent the received share (legacy rows
        # with qty_received=0 count in full).
        _spend_expr = case(
            # v3.8.42: closed short with nothing received spent 0 —
            # same rule as vendor totalSpend; without this the KPI
            # counted it at full price and never reconciled.
            (and_(PurchaseOrder.status == "completed",
                  PurchaseOrder.closed_short_zero.is_(True)), 0),
            (and_(PurchaseOrder.status == "completed",
                  PurchaseOrder.qty_ordered > 0,
                  PurchaseOrder.qty_received > 0,
                  PurchaseOrder.qty_received < PurchaseOrder.qty_ordered),
             PurchaseOrder.price * PurchaseOrder.qty_received
             / PurchaseOrder.qty_ordered),
            else_=PurchaseOrder.price)
        agg = {}
        for st, n, total_price in (db.query(
                PurchaseOrder.status, func.count(PurchaseOrder.id),
                func.coalesce(func.sum(_spend_expr), 0))
                .group_by(PurchaseOrder.status).all()):
            agg[st] = (n, float(total_price or 0))
        out["summary"] = {
            "orderedCount": agg.get("ordered", (0, 0))[0],
            "orderedTotal": agg.get("ordered", (0, 0))[1],
            "completedCount": agg.get("completed", (0, 0))[0],
            "completedTotal": agg.get("completed", (0, 0))[1],
            "canceledCount": agg.get("canceled", (0, 0))[0],
            "historyCount": agg.get("completed", (0, 0))[0]
                            + agg.get("canceled", (0, 0))[0],
        }
    return out



@app.get("/api/parts/last-suppliers")
def parts_last_suppliers(ids: str = "", db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_session)):
    """Last supplier per part (v3.8.43 shortage-by-supplier view).

    Same unified attribution as the admin supplier proposal
    (_part_supplier_history: purchase orders, stock-in/creation
    events, then the part's own source) — the newest option's
    supplier name. Supplier names are visible to signed-in users
    (part history shows them); price/link are never returned here.
    """
    wanted = []
    seen = set()
    for raw in str(ids or "").split(","):
        pid = raw.strip()
        if pid and pid not in seen:
            seen.add(pid)
            wanted.append(pid)
        if len(wanted) >= 1000:
            break
    data = None
    if wanted:
        try:
            _row, data = _load_state_payload(db)
        except HTTPException:
            data = None
    out = {}
    for pid in wanted:
        history = _part_supplier_history(db, pid, data)
        out[pid] = history[0]["supplier"] if history else ""
    return {"suppliers": out}


@app.get("/api/parts/{part_id}/purchase-history")
def part_purchase_history(part_id: str, limit: int = 200, offset: int = 0,
                          db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session)):
    """Purchases of one part for «تاریخچه‌ی قطعه» (v3.8.32).

    Purchase-order rows for this part, newest first. Price and the
    purchase link are admin-only data (the purchase section itself is
    admin-only); other signed-in users see vendor/date/qty/status.
    Stock-in warehouse events are merged client-side from /api/logs.
    """
    limit = max(1, min(int(limit or 200), 500))
    offset = max(0, int(offset or 0))
    query = db.query(PurchaseOrder).filter(
        PurchaseOrder.part_id == part_id)
    total = query.count()
    rows = (query.order_by(PurchaseOrder.id.desc())
            .offset(offset).limit(limit).all())
    out = []
    for po in rows:
        row = {
            "id": po.id, "status": po.status,
            "supplier": (po.supplier or getattr(po, "chosen_supplier", "")
                         or getattr(po, "suggested_supplier", "") or ""),
            "qtyOrdered": po.qty_ordered, "qtyReceived": po.qty_received,
            "unit": po.unit or "", "orderDate": po.order_date or "",
            "orderCode": po.order_code or "",
            "orderedBy": po.ordered_by or "",
            "orderedAt": po.ordered_at.isoformat() + "Z"
            if po.ordered_at else "",
            "completedBy": po.completed_by or "",
            "completedAt": po.completed_at.isoformat() + "Z"
            if po.completed_at else "",
            "canceledBy": po.canceled_by or "",
            "projectName": po.project_name or "",
            "requester": po.requester or "",
        }
        row["supplierSource"] = getattr(po, "chosen_source", "") or ""
        row["supplierSourceLabel"] = SUPPLIER_SOURCE_LABELS.get(
            row["supplierSource"], "")
        if user.is_admin:
            row["price"] = po.price
            row["link"] = (po.link or getattr(po, "chosen_link", "")
                           or "")
            row["chosenBy"] = getattr(po, "chosen_by", "") or ""
            row["chosenSupplier"] = getattr(
                po, "chosen_supplier", "") or ""
            row["chosenLink"] = getattr(po, "chosen_link", "") or ""
        out.append(row)
    return {"rows": out, "total": total, "isAdmin": bool(user.is_admin)}


@app.get("/api/purchase-orders/{po_id}")
def get_purchase_order(po_id: int, db: Session = Depends(get_db),
                       user: AuthUser = Depends(require_admin)):
    """One purchase order by id (rows can live off the loaded page)."""
    po = db.query(PurchaseOrder).filter(PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="سفارش خرید پیدا نشد")
    return {"row": _purchase_order_row(po)}


def _canonicalize_part_sources(db, payload):
    """Snap part.source to existing canonical Vendor name (ignoring extra/missing spaces)."""
    if not isinstance(payload, dict):
        return
    parts = payload.get("parts")
    if not isinstance(parts, list):
        return
    by_nk = {v.norm_key: v for v in db.query(Vendor).all()}
    for p in parts:
        if not isinstance(p, dict):
            continue
        raw = p.get("source")
        if raw is None or not str(raw).strip():
            continue
        disp = _clean_vendor_display(raw)[:200]
        nk = _norm_vendor_key(disp)
        if not nk:
            continue
        v = by_nk.get(nk)
        if v:
            p["source"] = v.name
        else:
            p["source"] = disp


def _po_search_text(po) -> str:
    return _search_norm(" ".join(str(x or "") for x in (
        po.part_code, po.part_name, po.order_code, po.supplier,
        po.requester, po.project_name, po.link, po.source_ref,
        getattr(po, "item_mpn", ""), getattr(po, "item_manufacturer", ""),
        getattr(po, "item_value", ""), getattr(po, "item_link", ""),
        getattr(po, "suggested_supplier", ""),
        getattr(po, "suggested_link", ""),
        getattr(po, "chosen_supplier", ""),
        getattr(po, "chosen_link", ""),
        "ثبت‌نشده" if getattr(po, "is_unregistered", 0) else "")))


def _build_po_from_item(db, data, body, user, header_code=None, header_date=None, header_link="", header_supplier=""):
    """Shared validation + StockRequest resolution helper for single & batch PO creation."""
    merged = dict(body or {})
    if header_code is not None and not str(merged.get("orderCode") or "").strip():
        merged["orderCode"] = header_code
    if header_date is not None and not str(merged.get("orderDate") or "").strip():
        merged["orderDate"] = header_date
    if header_link and not str(merged.get("link") or "").strip():
        merged["link"] = header_link
    if header_supplier and not str(merged.get("supplier") or "").strip():
        merged["supplier"] = header_supplier
    source_kind = str(merged.get("sourceKind") or "supply")
    if source_kind not in ("supply", "shortage"):
        raise HTTPException(status_code=400, detail="منبع سفارش نامعتبر است")
    cleaned = _validate_po_fields(merged)
    supply_row = None
    if source_kind == "supply":
        if merged.get("supplyRequestId") is None:
            raise HTTPException(status_code=400, detail="درخواست تامین مشخص نشده است")
        try:
            rid = int(merged.get("supplyRequestId"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
        supply_row = db.query(StockRequest).filter(StockRequest.id == rid).first()
        if not supply_row:
            raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
        if getattr(supply_row, "kind", None) != "supply":
            raise HTTPException(status_code=409, detail="این یک درخواست کسر است — فقط درخواست تامین سفارش خرید می‌شود")
        if supply_row.status != "added_to_purchase":
            raise HTTPException(status_code=409, detail="این درخواست در لیست خرید نیست")
        part_id, part_code, part_name, unit = (supply_row.part_id, supply_row.part_code,
                                               supply_row.part_name, supply_row.unit)
        _item_fields = {
            "is_unregistered": int(getattr(supply_row, "is_unregistered", 0) or 0),
            "item_mpn": getattr(supply_row, "item_mpn", "") or "",
            "item_manufacturer": getattr(supply_row, "item_manufacturer", "") or "",
            "item_value": getattr(supply_row, "item_value", "") or "",
            "item_link": getattr(supply_row, "item_link", "") or "",
            "similar_ack": getattr(supply_row, "similar_ack", "") or "",
            "order_source": getattr(supply_row, "order_source", "") or "",
            "suggested_supplier": getattr(
                supply_row, "suggested_supplier", "") or "",
            "suggested_vendor_id": getattr(
                supply_row, "suggested_vendor_id", None),
            "suggested_link": getattr(
                supply_row, "suggested_link", "") or "",
            "chosen_supplier": getattr(
                supply_row, "chosen_supplier", "") or "",
            "chosen_vendor_id": getattr(
                supply_row, "chosen_vendor_id", None),
            "chosen_link": getattr(supply_row, "chosen_link", "") or "",
            "chosen_source": getattr(
                supply_row, "chosen_source", "") or "",
            "chosen_by": getattr(supply_row, "chosen_by", "") or "",
            "chosen_at": getattr(supply_row, "chosen_at", None),
        }
        qty_needed = supply_row.qty
        requester, project_name = supply_row.requester, supply_row.project_name
        source_ref = json.dumps([{"projectName": project_name, "requester": requester}])[:8000]
    else:
        if merged.get("supplyRequestId") is not None:
            raise HTTPException(status_code=400, detail="سفارش کسری به درخواست تامین وصل نمی‌شود")
        part_id = str(merged.get("partId") or "")
        part = next((p for p in data.get("parts", []) if isinstance(p, dict)
                     and str(p.get("id")) == part_id), None)
        if not part:
            raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
        part_code, part_name = str(part.get("stockCode") or ""), str(part.get("name") or "")
        unit = str(part.get("unit") or "")
        qty_needed = cleaned.get("qty_needed", cleaned["qty_ordered"])
        requester, project_name = "", ""
        source_ref = cleaned.get("source_ref", "[]")
        _item_fields = {}
    if source_kind == "shortage":
        _dup = db.query(PurchaseOrder.id).filter(
            PurchaseOrder.source_kind == "shortage",
            PurchaseOrder.status == "ordered",
            PurchaseOrder.part_id == part_id).all()
        if _dup:
            _codes = {r[0] for r in db.query(PurchaseOrder.order_code)
                      .filter(PurchaseOrder.id.in_(
                          [d[0] for d in _dup])).all()}
            if _serial_norm(cleaned["order_code"]) in {
                    _serial_norm(c) for c in _codes}:
                raise HTTPException(
                    status_code=409,
                    detail="برای این قطعه با همین کد سفارش، سفارش کسری باز وجود دارد")
    now_dt = server_now()
    part_obj = next((p for p in data.get("parts", []) if isinstance(p, dict)
                     and str(p.get("id")) == str(part_id)), None)
    # v3.8.42: an explicitly-sent empty supplier/link is the admin
    # clearing the reviewed choice — it must not resurrect. Only an
    # ABSENT field falls back: reviewed choice, then last-purchase
    # history (legacy/analytics-queued rows never got the review),
    # then the part's recorded source.
    _auto_hist = None
    if "supplier" in cleaned:
        raw_sup = cleaned.get("supplier") or ""
    elif _item_fields.get("chosen_supplier"):
        raw_sup = _item_fields.get("chosen_supplier")
    else:
        _hist = _part_supplier_history(db, part_id, data) if part_id else []
        _auto_hist = _hist[0] if _hist else None
        raw_sup = ((_auto_hist or {}).get("supplier")
                   or (str(part_obj.get("source") or "").strip()
                       if part_obj else ""))
    _created_vendors = []
    v_obj = _resolve_or_create_vendor(db, raw_sup, user.username,
                                      created_out=_created_vendors) if raw_sup else None
    po_sup = v_obj.name if v_obj else _clean_vendor_display(raw_sup)
    po = PurchaseOrder(
        source_kind=source_kind,
        supply_request_id=supply_row.id if supply_row else None,
        part_id=part_id, part_code=part_code, part_name=part_name, unit=unit,
        qty_needed=qty_needed, qty_ordered=cleaned["qty_ordered"],
        status="ordered",
        link=(cleaned.get("link", "") if "link" in cleaned else
              (_item_fields.get("chosen_link", "")
               or _item_fields.get("item_link", "")
               or ((_auto_hist or {}).get("link") or ""))),
        price=cleaned["price"], order_date=cleaned["order_date"],
        order_code=cleaned["order_code"], source_ref=source_ref,
        requester=requester, project_name=project_name,
        supplier=po_sup, vendor_id=v_obj.id if v_obj else None,
        ordered_by=user.username, ordered_at=now_dt, created_at=now_dt,
        **_item_fields)
    # v3.8.39: ordering from a different supplier/link than the
    # reviewed choice re-stamps the audit as a manual admin choice;
    # a shortage order (no review step) records its supplier the
    # same way. An unchanged reviewed choice keeps its source.
    if _auto_hist and not po.chosen_supplier and po.supplier:
        po.chosen_supplier = po.supplier
        po.chosen_vendor_id = po.vendor_id
        po.chosen_link = po.link or ""
        po.chosen_source = "auto_last"
        po.chosen_by = user.username
        po.chosen_at = now_dt
    elif (po.supplier or po.link) and (
            _norm_vendor_key(po.supplier)
            != _norm_vendor_key(po.chosen_supplier or "")
            or (po.link or "") != (po.chosen_link or "")):
        po.chosen_supplier = po.supplier
        po.chosen_vendor_id = po.vendor_id
        po.chosen_link = po.link or ""
        po.chosen_source = "manual"
        po.chosen_by = user.username
        po.chosen_at = now_dt
    po.search_text = _po_search_text(po)
    db.add(po)
    db.flush()
    if supply_row is not None:
        supply_row.status = "ordered"
    for _v in _created_vendors:
        _append_vendor_event_to(
            data, _v, user.username, "vendor_add",
            "تامین‌کنندهٔ جدید هنگام ثبت سفارش خرید ساخته شد: " + _v.name)
    details = ("سفارش خرید ثبت شد — کد سفارش: " + po.order_code
               + " — قطعه: " + part_name + " — کد انبار: " + part_code
               + " — تعداد: " + _fmt_qty(po.qty_ordered)
               + ((" — تامین‌کننده: " + po.supplier) if po.supplier else "")
               + ((" — تاریخ سفارش: " + po.order_date[:10]) if po.order_date else "")
               + ((" — درخواست‌دهنده: " + requester) if requester else "")
               + " — پروژه: " + (project_name or "بدون پروژه هدف")
               + ((" — لینک خرید: " + po.link) if po.link else "")
               + " — قیمت کل ردیف: " + _fmt_qty(po.price))
    _append_purchase_event(data, po, user.username, details,
                           action_type="purchase_create")
    return po


@app.post("/api/purchase-orders")
def create_purchase_order(payload: dict, db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session),
                          x_edit_token: Optional[str] = Header(None)):
    """Admin confirms the «سفارش خرید» pop-up: the item moves to
    «سفارشات در حال تامین» (status 'ordered')."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    op_id = _clean_op_id((payload or {}).get("opId"))
    seen = _op_seen(db, op_id, user.username, "po_create", payload={k: v for k, v in (payload or {}).items() if k != "opId"})
    if seen is not None:
        db.rollback()
        return seen
    state, data = _load_state_payload(db)
    po = _build_po_from_item(db, data, payload or {}, user)
    version = _save_state_with_version(db, state, data)
    db.flush()
    result = {"ok": True, "version": version, "row": _purchase_order_row(po)}
    _op_record(db, op_id, user.username, "po_create", result, payload={k: v for k, v in (payload or {}).items() if k != "opId"})
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result



@app.post("/api/purchase-orders/batch")
def create_purchase_order_batch(payload: dict, db: Session = Depends(get_db),
                                user: AuthUser = Depends(require_session),
                                x_edit_token: Optional[str] = Header(None)):
    """Create a multi-item batch PO (تجمیع سبد خرید) sharing one order code/date."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    body = payload or {}
    op_id = _clean_op_id(body.get("opId"))
    seen = _op_seen(db, op_id, user.username, "po_batch", payload={k: v for k, v in (payload or {}).items() if k != "opId"})
    if seen is not None:
        db.rollback()
        return seen
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="حداقل یک ردیف برای ثبت سفارش گروهی انتخاب کنید")
    if len(items) > 200:
        raise HTTPException(status_code=400, detail="در هر سفارش گروهی حداکثر 200 قلم مجاز است")
    header_code = str(body.get("orderCode") or "").strip()
    header_date = _parse_po_datetime(body.get("orderDate"))
    header_link = str(body.get("link") or "").strip()
    header_supplier = _clean_vendor_display(body.get("supplier"))[:200]
    if not header_code or len(header_code) > 100:
        raise HTTPException(status_code=400, detail="کد سفارش مشترک را معتبر وارد کنید")
    if header_date is None:
        raise HTTPException(status_code=400, detail="تاریخ و ساعت خرید نامعتبر است")
    if header_link and (len(header_link) > 2000 or not (header_link.startswith("http://") or header_link.startswith("https://"))):
        raise HTTPException(status_code=400, detail="لینک خرید باید با http:// یا https:// شروع شود")
    seen_sids = set()
    for it in items:
        if isinstance(it, dict) and it.get("supplyRequestId") is not None:
            try:
                sid = int(it.get("supplyRequestId"))
            except (TypeError, ValueError):
                sid = it.get("supplyRequestId")
            if sid in seen_sids:
                raise HTTPException(status_code=400, detail="درخواست تکراری در سبد خرید وجود دارد")
            seen_sids.add(sid)
    state, data = _load_state_payload(db)
    created = []
    for it in items:
        if not isinstance(it, dict):
            raise HTTPException(status_code=400, detail="ساختار ردیف سفارش نامعتبر است")
        created.append(_build_po_from_item(
            db, data, it, user,
            header_code=header_code, header_date=header_date, header_link=header_link,
            header_supplier=header_supplier))
    version = _save_state_with_version(db, state, data)
    db.flush()
    result = {"ok": True, "version": version, "count": len(created),
              "rows": [_purchase_order_row(po) for po in created]}
    _op_record(db, op_id, user.username, "po_batch", result, payload={k: v for k, v in (payload or {}).items() if k != "opId"})
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result


@app.patch("/api/purchase-orders/{po_id}")
def edit_purchase_order(po_id: int, payload: dict, db: Session = Depends(get_db),
                        user: AuthUser = Depends(require_session),
                        x_edit_token: Optional[str] = Header(None)):
    """Admin edits an order's data (link / price / date / code / qty)
    before completion. Completed/canceled orders are immutable history."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username,
                     "po_edit:%d" % po_id, payload=_op_payload)
    if _seen is not None:
        db.rollback()
        return _seen
    po = db.query(PurchaseOrder).filter(PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="سفارش خرید پیدا نشد")
    if po.status != "ordered":
        raise HTTPException(status_code=409, detail="فقط سفارش در حال تامین قابل ویرایش است")
    cleaned = _validate_po_fields(payload or {}, partial=True)
    if "qty_ordered" in cleaned and cleaned["qty_ordered"] + 1e-9 < float(po.qty_received or 0):
        raise HTTPException(status_code=400, detail="تعداد سفارش نمی‌تواند کمتر از مقدار دریافت‌شده باشد")
    _po_labels = {"qty_ordered": "تعداد سفارش", "price": "قیمت کل ردیف",
                  "order_code": "کد سفارش", "order_date": "تاریخ سفارش",
                  "link": "لینک خرید", "supplier": "تامین‌کننده",
                  "qty_needed": "تعداد موردنیاز",
                  "source_ref": "منبع نیاز"}
    _old_po = {k: getattr(po, k) for k in _po_labels}
    _created_vendors = []
    if "supplier" in cleaned:
        sup_val = cleaned.pop("supplier")
        v_obj = _resolve_or_create_vendor(db, sup_val, user.username,
                                          created_out=_created_vendors) if sup_val else None
        po.supplier = v_obj.name if v_obj else ""
        po.vendor_id = v_obj.id if v_obj else None
    for key, value in cleaned.items():
        setattr(po, key, value)
    # v3.8.42: editing supplier/link re-stamps the chosen audit the
    # same way PO creation does — otherwise history kept claiming
    # the new supplier was the user suggestion / auto proposal.
    if (_norm_vendor_key(po.supplier or "")
            != _norm_vendor_key(_old_po.get("supplier") or "")
            or (po.link or "") != (_old_po.get("link") or "")):
        po.chosen_supplier = po.supplier or ""
        po.chosen_vendor_id = po.vendor_id
        po.chosen_link = po.link or ""
        po.chosen_source = "manual" if (po.supplier or po.link) else ""
        po.chosen_by = user.username
        po.chosen_at = server_now()
    po.search_text = _po_search_text(po)
    state, data = _load_state_payload(db)
    _changes = []
    for _k, _label in _po_labels.items():
        _before, _after = _old_po.get(_k), getattr(po, _k)
        if _audit_equal(_before, _after):
            continue
        _change = _audit_change(_label, _before, _after)
        if _change:
            _changes.append(_change)
    if not _changes and not _created_vendors:
        # A save that changed nothing is not warehouse activity.
        db.commit()
        db.refresh(po)
        return {"ok": True, "version": state.version,
                "row": _purchase_order_row(po)}
    for _v in _created_vendors:
        _append_vendor_event_to(
            data, _v, user.username, "vendor_add",
            "تامین‌کنندهٔ جدید هنگام ویرایش سفارش خرید ساخته شد: " + _v.name)
    details = ("سفارش خرید ویرایش شد — کد سفارش: " + po.order_code
               + " — قطعه: " + po.part_name + " — کد انبار: " + po.part_code)
    _append_purchase_event(data, po, user.username, details,
                           action_type="purchase_edit", changes=_changes)
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version,
              "row": _purchase_order_row(po)}
    _op_record(db, _op_id, user.username, "po_edit:%d" % po_id,
               result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result



def _resolve_unregistered_po(db, data, po, body, user):
    """Receive-time identity resolution for an unregistered PO (v3.8.37).

    The admin either links an existing part or registers a new one
    (qty=0, created in this same transaction — the receive that
    follows adds the received qty exactly once). Backfills
    part_id/part_code on the PO and its supply request. Anything
    unresolved/invalid is a Persian 400 and nothing is received.
    """
    resolve = body.get("resolve") if isinstance(body, dict) else None
    if not isinstance(resolve, dict):
        resolve = {}
        if body.get("resolveMode") or body.get("linkPartId") \
                or body.get("newStockCode"):
            resolve = {"mode": body.get("resolveMode") or "",
                       "partId": body.get("linkPartId") or "",
                       "stockCode": body.get("newStockCode") or "",
                       "palletId": body.get("newPalletId") or ""}
    mode = str(resolve.get("mode") or "").strip().lower()
    parts = [p for p in data.get("parts", []) if isinstance(p, dict)]
    if mode in ("link", "existing") or (not mode and resolve.get("partId")):
        part_id = str(resolve.get("partId") or "")
        part = next((p for p in parts if str(p.get("id")) == part_id), None)
        if not part:
            raise HTTPException(
                status_code=400,
                detail="قطعه موجود برای اتصال این قلم ثبت‌نشده پیدا نشد — قطعه را دوباره انتخاب کنید")
        created = False
    elif mode in ("register", "new", "create"):
        stock_code = _clean_item_text(resolve.get("stockCode"),
                                      "کد انبار", 100, required=True)
        owner = next((p for p in parts
                      if str(p.get("stockCode") or "").strip().lower()
                      == stock_code.lower()), None)
        if owner:
            raise HTTPException(
                status_code=400,
                detail="این کد انبار قبلاً به «%s» داده شده است"
                       % str(owner.get("name") or ""))
        pallet_id = str(resolve.get("palletId") or "")
        pallet = next((p for p in data.get("pallets", [])
                       if isinstance(p, dict)
                       and str(p.get("id")) == pallet_id), None)
        if not pallet:
            raise HTTPException(
                status_code=400,
                detail="پالت قطعه جدید را انتخاب کنید — هر قطعه باید در یک پالت قرار بگیرد")
        if pallet.get("singlePart"):
            other = next((p for p in parts
                          if str(p.get("palletId") or "") == pallet_id
                          and str(p.get("stockCode") or "").strip()
                          and str(p.get("stockCode")).strip() != stock_code),
                         None)
            if other:
                raise HTTPException(
                    status_code=400,
                    detail="این پالت مختص یک کد انبار است (کد فعلی: «%s») و کد «%s» را نمی‌پذیرد"
                           % (str(other.get("stockCode")).strip(), stock_code))
        location_id = str(resolve.get("locationId")
                          or resolve.get("categoryId") or "")
        if location_id and not any(
                isinstance(n, dict) and str(n.get("id")) == location_id
                for n in data.get("tree", [])):
            raise HTTPException(status_code=400,
                                detail="گروه انتخاب‌شده پیدا نشد")
        name = _clean_item_text(resolve.get("name") or po.part_name,
                                "نام قطعه", 200, required=True)
        mpn = _clean_item_text(
            resolve.get("mpn") or resolve.get("itemMpn")
            or getattr(po, "item_mpn", ""), "پارت نامبر", 200)
        manufacturer = _clean_item_text(
            resolve.get("manufacturer") or resolve.get("itemManufacturer")
            or getattr(po, "item_manufacturer", ""), "سازنده", 200)
        value = _clean_item_text(
            resolve.get("value") or resolve.get("itemValue")
            or getattr(po, "item_value", ""), "مشخصات / مقدار", 200)
        link = _clean_item_link(
            resolve.get("link") or resolve.get("itemLink")
            or getattr(po, "item_link", "") or po.link or "")
        unit = _clean_item_text(resolve.get("unit") or po.unit,
                                "واحد", 50) or "عدد"
        new_id = secrets.token_urlsafe(9)
        while any(str(p.get("id")) == new_id for p in parts):
            new_id = secrets.token_urlsafe(9)
        attrs = {}
        if manufacturer:
            attrs["سازنده"] = manufacturer
        part = {"id": new_id, "stockCode": stock_code, "name": name,
                "value": value, "locationId": location_id or None,
                "palletId": pallet_id, "projectRef": None, "qty": 0,
                "unit": unit, "buyDate": "",
                "source": getattr(po, "supplier", "") or "",
                "price": None, "note": "", "attrs": attrs,
                "lowMin": None, "imgLink": link, "imgLink2": "",
                "partNumber": mpn}
        data.setdefault("parts", []).append(part)
        created = True
    else:
        raise HTTPException(
            status_code=400,
            detail="این قلم در انبار ثبت‌نشده است — هنگام دریافت، آن را به یک قطعه موجود وصل کنید یا به‌عنوان قطعه جدید ثبت کنید")
    po.part_id = str(part.get("id"))
    po.part_code = str(part.get("stockCode") or "")
    # v3.8.42: resolved — no longer «ثبت‌نشده» in badge/search.
    po.is_unregistered = 0
    po.search_text = _po_search_text(po)
    if po.supply_request_id:
        supply_row = db.query(StockRequest).filter(
            StockRequest.id == po.supply_request_id).first()
        if supply_row is not None:
            supply_row.part_id = po.part_id
            supply_row.part_code = po.part_code
            supply_row.is_unregistered = 0
    # Backfill this item's earlier warehouse events (create/approval/
    # add-to-purchase/PO-create were written with part_id='' under
    # the typed name) so part history keeps the whole story even
    # when the registered name differs from the typed one.
    try:
        _pairs = [("purchase_orders", str(po.id))]
        if po.supply_request_id:
            _pairs.append(("stock_requests", str(po.supply_request_id)))
        _logs = []
        for _etype, _eid in _pairs:
            _logs += (db.query(WarehouseLog)
                      .filter(WarehouseLog.part_id == "",
                              WarehouseLog.entity_type == _etype,
                              WarehouseLog.entity_id == _eid).all())
        for _log in _logs:
            _log.part_id = po.part_id
            try:
                _payload = json.loads(_log.payload or "{}")
            except (TypeError, ValueError):
                _payload = {}
            if isinstance(_payload, dict):
                _payload["partId"] = po.part_id
                _payload["stockCode"] = po.part_code
                _log.payload = json.dumps(_payload, ensure_ascii=False)
                _log.search_text = _log_haystack(_payload)
    except Exception:
        pass
    data.setdefault("logs", []).append(_warehouse_event(
        user.username, "add" if created else "edit",
        "part_add" if created else "purchase_receive",
        str(part.get("name") or po.part_name),
        ("قطعه جدید هنگام دریافت سفارش ثبت‌نشده ثبت شد — نام: "
         + str(part.get("name") or "") + " — کد انبار: " + po.part_code
         + " — کد سفارش: " + po.order_code)
        if created else
        ("قلم ثبت‌نشده هنگام دریافت به قطعه موجود وصل شد — قطعه: "
         + str(part.get("name") or "") + " — کد انبار: " + po.part_code
         + " — کد سفارش: " + po.order_code),
        entity_type="parts", entity_id=po.part_id, part_id=po.part_id,
        stock_code=po.part_code, qty=0 if created else None,
        project=po.project_name, purchase_order_code=po.order_code))
    trim_state_payload(data)
    return part


@app.post("/api/purchase-orders/{po_id}/complete")
def complete_purchase_order(po_id: int, payload: dict = None, db: Session = Depends(get_db),
                            user: AuthUser = Depends(require_session),
                            x_edit_token: Optional[str] = Header(None)):
    """«تکمیل خرید / دریافت جزئی»: supports both incremental partial deliveries
    and full/final order completion. Received quantity is added immediately to
    warehouse stock and pending reservations are fulfilled."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    op_id = _clean_op_id((payload or {}).get("opId"))
    seen = _op_seen(db, op_id, user.username, "po_complete:%d" % po_id, payload={k: v for k, v in (payload or {}).items() if k != "opId"})
    if seen is not None:
        db.rollback()
        return seen
    po = db.query(PurchaseOrder).filter(PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="سفارش خرید پیدا نشد")
    if po.status != "ordered":
        raise HTTPException(status_code=409, detail="فقط سفارش در حال تامین قابل تکمیل است")
    body = payload or {}
    prev_received = float(po.qty_received or 0.0)
    remaining = max(0.0, float(po.qty_ordered or 0.0) - prev_received)
    close_order = bool(body.get("closeOrder", False))
    want_partial = bool(body.get("partial", False))
    if body.get("receivedQty") is None:
        received = remaining
    else:
        received = _finite_number(body.get("receivedQty"),
                                  "تعداد دریافتی نامعتبر است",
                                  lo=-1000000, hi=1000000)
    if (not close_order and received <= 0) or (close_order and received < 0):
        raise HTTPException(status_code=400, detail="تعداد دریافتی باید بیشتر از صفر باشد")
    if received > remaining + 1e-9:
        # Over-receiving used to add unlimited stock (and a partial
        # receive + qty edit + empty complete double-counted). The
        # ordered quantity is the ceiling; edit the order first if the
        # supplier really sent more.
        raise HTTPException(
            status_code=400,
            detail="تعداد دریافتی نمی‌تواند از مقدار باقی‌ماندهٔ سفارش بیشتر باشد")
    state, data = _load_state_payload(db)
    part = next((p for p in data.get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == str(po.part_id)), None) \
        if po.part_id else None
    if not part:
        # v3.8.37: an unregistered item (or one whose linked part was
        # deleted) must be resolved by the admin in this same
        # transaction before any stock is added. Closing short with
        # zero received adds no stock, so it needs no resolution.
        if getattr(po, "is_unregistered", 0) and received > 0:
            part = _resolve_unregistered_po(db, data, po, body, user)
        elif getattr(po, "is_unregistered", 0) and close_order \
                and received == 0:
            part = {"id": "", "qty": 0}
        else:
            raise HTTPException(status_code=404, detail="قطعه ثبت‌شده در انبار پیدا نشد")
    try:
        on_hand = float(part.get("qty") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="مقدار نامعتبر در انبار ثبت شده است")
    new_total = prev_received + received
    is_complete = bool(close_order or (new_total + 1e-9 >= float(po.qty_ordered or 0.0)))
    fulfilled = 0
    if received > 0:
        part["qty"] = on_hand + received
        # v3.8.42: receiving an OLD order after a newer purchase must
        # not regress the part's displayed supplier/price/buyDate.
        _master_fresh = not (
            po.order_date and part.get("buyDate")
            and str(part.get("buyDate"))[:10] > po.order_date[:10])
        if po.order_date and _master_fresh:
            part["buyDate"] = po.order_date[:10]
        if po.price and _master_fresh:
            # po.price is the ROW TOTAL (batch form «مبلغ کل ردیف», list
            # summary and vendor totalSpend all treat it as a total), but
            # part["price"] is a UNIT price (analytics qty×price, batch
            # prefill unit×qty). Storing the total here inflated the unit
            # price ~qty× after every order; store the unit price instead.
            _qo = float(po.qty_ordered or 0)
            if _qo > 0:
                part["price"] = round(float(po.price) / _qo, 2)
        if getattr(po, "supplier", "") and _master_fresh:
            part["source"] = po.supplier
        ts = server_now().isoformat() + "Z"
        prefix = "تکمیل خرید" if is_complete else "دریافت جزئی خرید"
        details = (prefix + " — کد سفارش: " + po.order_code
                   + " — قطعه: " + po.part_name + " — کد انبار: " + po.part_code
                   + ((" — تامین‌کننده: " + po.supplier) if getattr(po, "supplier", "") else "")
                   + " — تعداد دریافتی: " + _fmt_qty(received)
                   + ("" if is_complete else (" — مجموع دریافتی: " + _fmt_qty(new_total) + " از " + _fmt_qty(po.qty_ordered)))
                   + ((" — درخواست‌دهنده: " + po.requester) if po.requester else "")
                   + " — پروژه: " + (po.project_name or "بدون پروژه هدف"))
        logs = data.setdefault("logs", [])
        logs.append(_warehouse_event(
            user.username, "in", "purchase_receive", po.part_name, details,
            entity_type="purchase_orders", entity_id=str(po.id),
            part_id=po.part_id, stock_code=po.part_code, qty=received,
            qty_before=on_hand, qty_after=part["qty"], delta=received,
            supplier=getattr(po, "supplier", "") or "",
            project=po.project_name, purchase_order_code=po.order_code,
            buy_date=(po.order_date or "")[:10],
            price=(round(float(po.price) / float(po.qty_ordered), 2)
                   if po.price and float(po.qty_ordered or 0) > 0
                   else None),
            purchase_link=po.link or "",
            event_status="completed" if is_complete else ""))
        fulfilled = _fulfil_pending_reservations(data, po.part_id)
        if fulfilled:
            logs[-1]["details"] = details + " — رزروهای معلق تأمین شد: " + _fmt_qty(fulfilled)
        trim_state_payload(data)
    elif close_order:
        _append_purchase_event(
            data, po, user.username,
            "بستن نهایی سفارش خرید — کد سفارش: " + po.order_code
            + " — قطعه: " + po.part_name + " — کد انبار: " + po.part_code
            + " — دریافت نهایی: " + _fmt_qty(new_total) + " از " + _fmt_qty(po.qty_ordered),
            action_type="purchase_close", event_status="completed",
            qty=0)
    po.qty_received = new_total
    if is_complete:
        comp_dt = server_now()
        raw_comp = (payload or {}).get("completedDate") if isinstance(payload, dict) else None
        if raw_comp:
            parsed_comp = _parse_po_datetime(raw_comp)
            if not parsed_comp:
                raise HTTPException(
                    status_code=400,
                    detail="تاریخ تکمیل خرید نامعتبر است")
            _today = (server_now() + TEHRAN_OFFSET).date().isoformat()
            if parsed_comp[:10] > _today:
                raise HTTPException(
                    status_code=400,
                    detail="تاریخ تکمیل خرید نمی‌تواند در آینده باشد")
            if po.order_date and parsed_comp[:10] < po.order_date[:10]:
                raise HTTPException(
                    status_code=400,
                    detail="تاریخ تکمیل خرید نمی‌تواند پیش از تاریخ سفارش باشد")
            comp_dt = datetime.strptime(
                parsed_comp, "%Y-%m-%dT%H:%M") - _IRAN_TZ_OFFSET
        if new_total <= 0:
            po.closed_short_zero = True
        po.status = "completed"
        po.completed_by = user.username
        po.completed_at = comp_dt
        if po.supply_request_id:
            supply_row = db.query(StockRequest).filter(StockRequest.id == po.supply_request_id).first()
            if supply_row is not None:
                supply_row.status = "completed"
                supply_row.completed_by = user.username
                supply_row.completed_at = comp_dt
    version = _save_state_with_version(db, state, data)
    db.flush()
    result = {"ok": True, "version": version, "partial": not is_complete,
              "part": {"id": po.part_id, "qty": part["qty"]},
              "fulfilledReservations": fulfilled,
              "row": _purchase_order_row(po)}
    _op_record(db, op_id, user.username, "po_complete:%d" % po_id, result, payload={k: v for k, v in (payload or {}).items() if k != "opId"})
    db.commit()
    _record_state_rev(version, user.username, scopes=["inv", "pal", "prj", "pur", "log"])
    return result


@app.post("/api/purchase-orders/{po_id}/cancel")
def cancel_purchase_order(po_id: int, payload: dict = None, db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session),
                          x_edit_token: Optional[str] = Header(None)):
    """Cancel an order before completion. No stock is touched.

    With nothing received yet the order and its linked supply row move
    to 'canceled'. After a partial receive the goods already in the
    warehouse stay, so canceling the remainder closes the order short
    instead: PO and supply row become 'completed' (the requester did
    receive part of the goods, and vendor spend keeps the received
    share) rather than pretending nothing arrived."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username,
                     "po_cancel:%d" % po_id, payload=_op_payload)
    if _seen is not None:
        db.rollback()
        return _seen
    po = db.query(PurchaseOrder).filter(PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="سفارش خرید پیدا نشد")
    if po.status != "ordered":
        raise HTTPException(status_code=409, detail="فقط سفارش در حال تامین قابل لغو است")
    state, data = _load_state_payload(db)
    received = float(po.qty_received or 0.0)
    partial = received > 0
    now = server_now()
    if partial:
        po.status = "completed"
        po.completed_by = user.username
        po.completed_at = now
    else:
        po.status = "canceled"
        po.canceled_by = user.username
        po.canceled_at = now
    if po.supply_request_id:
        supply_row = db.query(StockRequest).filter(
            StockRequest.id == po.supply_request_id).first()
        if supply_row is not None:
            if partial:
                supply_row.status = "completed"
                supply_row.completed_by = user.username
                supply_row.completed_at = now
            else:
                supply_row.status = "canceled"
                supply_row.canceled_by = user.username
                supply_row.canceled_at = now
    if partial:
        details = ("باقی‌ماندهٔ سفارش خرید لغو و سفارش با دریافت جزئی بسته شد"
                   " — کد سفارش: " + po.order_code
                   + " — قطعه: " + po.part_name + " — کد انبار: " + po.part_code
                   + " — دریافتی: " + _fmt_qty(received)
                   + " از " + _fmt_qty(po.qty_ordered)
                   + ((" — درخواست‌دهنده: " + po.requester) if po.requester else ""))
    else:
        details = ("سفارش خرید لغو شد — کد سفارش: " + po.order_code
                   + " — قطعه: " + po.part_name + " — کد انبار: " + po.part_code
                   + " — تعداد: " + _fmt_qty(po.qty_ordered)
                   + ((" — درخواست‌دهنده: " + po.requester) if po.requester else ""))
    _append_purchase_event(
        data, po, user.username, details,
        action_type="purchase_cancel" if not partial else "purchase_close",
        event_status="cancelled" if not partial else "completed",
        qty=received if partial else po.qty_ordered)
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version, "partial": partial,
              "row": _purchase_order_row(po)}
    _op_record(db, _op_id, user.username, "po_cancel:%d" % po_id,
               result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result


# ==== Vendors / Suppliers Management (فروشندگان و تامین‌کنندگان) ====

def _validate_vendor_fields(body, partial=False):
    body = body or {}
    out = {}
    if not partial or "name" in body:
        disp = _clean_vendor_display(body.get("name"))
        if not disp:
            raise HTTPException(status_code=400, detail="نام فروشنده / تامین‌کننده الزامی است")
        if len(disp) > 200:
            raise HTTPException(status_code=400, detail="نام فروشنده نمی‌تواند بیش از 200 نویسه باشد")
        out["name"] = disp
        out["norm_key"] = _norm_vendor_key(disp)
        if not out["norm_key"]:
            raise HTTPException(status_code=400, detail="نام فروشنده معتبر نیست")
    for field, key, max_len in (
        ("website", "website", 500),
        ("phone", "phone", 80),
        ("mobile", "mobile", 80),
        ("contactPerson", "contact_person", 120),
        ("address", "address", 1000),
        ("categoryTags", "category_tags", 300),
        ("notes", "notes", 2000),
    ):
        if key == "notes" and field not in body:
            continue
        if not partial or field in body:
            out[key] = str(body.get(field) or "").strip()[:max_len]
    if "website" in out and out["website"]:
        w = out["website"]
        if not (w.startswith("http://") or w.startswith("https://")):
            w = "https://" + w
            out["website"] = w[:500]
    if "manualLeadDays" in body:
        raw_ml = body.get("manualLeadDays")
        if raw_ml is None or str(raw_ml).strip() == "":
            out["manual_lead_days"] = None
        else:
            ml = _finite_number(
                raw_ml, "زمان تامین پیش‌فرض باید بین 0 تا 365 روز باشد",
                lo=0, hi=365)
            out["manual_lead_days"] = round(ml, 1)
    return out


@app.post("/api/vendors/sync")
def sync_vendors(db: Session = Depends(get_db),
                 user: AuthUser = Depends(require_admin),
x_edit_token: Optional[str] = Header(None)):
    """Discover vendors from part sources / PO supplier names (explicit write).

    The vendors page calls this before listing; the GET endpoints stay
    read-only. Normal flows already create vendors at write time, so
    this only picks up legacy/imported names.
    """
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    _check_no_maintenance(db, user.username, x_edit_token)
    # Reload inside the write transaction: a vendor deleted/merged by
    # a concurrent editor must not be resurrected from stale data.
    _state, data = _load_state_payload(db)
    created, relinked = _sync_vendors_from_data(db, data, commit=False)
    if created or relinked:
        _insert_warehouse_logs(db, [_warehouse_event(
            user.username, "vendor_sync", "vendor_sync",
            "همگام‌سازی تامین‌کنندگان",
            f"همگام‌سازی تامین‌کنندگان: {created} تامین‌کنندهٔ جدید ساخته و "
            f"{relinked} سفارش خرید به تامین‌کننده وصل شد",
            entity_type="vendors", qty=None)])
    version = None
    if created or relinked:
        _touch = _load_state_payload(db)[0]
        _touch.version += 1
        _touch.updated_at = server_now()
        version = _touch.version
    db.commit()
    if version is not None:
        _record_state_rev(version, user.username, scopes=["pur", "log"])
    return {"ok": True, "created": created, "relinked": relinked,
            "version": version}


@app.get("/api/vendors")
def list_vendors(db: Session = Depends(get_db),
                 user: AuthUser = Depends(require_admin)):
    """List all registered vendors with working-day lead-time stats."""
    _state, data = _load_state_payload(db)
    vendors, agg = _build_vendor_summary_map(db, data)
    rows = [_vendor_row(v, agg[v.id]) for v in vendors]
    return {"rows": rows, "count": len(rows)}



def _xlsx_safe_cell(value):
    """Numbers stay numbers; formula-looking text is neutralised."""
    if isinstance(value, float) and not math.isfinite(value):
        return ""  # NaN/Inf have no Excel representation
    if value is None or isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    text = str(value)[:10000]
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        text = "'" + text
    return text


def _xlsx_auto_widths(headers, rows):
    widths = []
    for i, head in enumerate(headers):
        longest = len(str(head or ""))
        for row in rows[:400]:
            if i < len(row) and row[i] is not None:
                longest = max(longest, min(46, len(str(row[i]))))
        widths.append(max(10, min(46, longest + 3)))
    return widths


def _xlsx_sheets_response(sheets, filename):
    """v3.8.26 — the ONE styled RTL .xlsx builder for every export:
    title row, export date + record count, meta rows, coloured
    header, freeze panes, auto-filter, fitted widths."""
    if _openpyxl is None:
        raise HTTPException(status_code=503,
                            detail=_PARTS_EXPORT_MISSING_OPENPYXL)
    from openpyxl.styles import Alignment as _XLAlign
    from openpyxl.styles import Font as _XLFont2
    from openpyxl.styles import PatternFill as _XLFill
    from openpyxl.cell import WriteOnlyCell as _WOC
    wb = _openpyxl.Workbook(write_only=True)
    title_font = _XLFont2(name="Calibri", size=14, bold=True)
    head_font = _XLFont2(name="Calibri", size=11, bold=True, color="FFFFFF")
    head_fill = _XLFill("solid", fgColor="2F5597")
    center = _XLAlign(horizontal="center", vertical="center", wrap_text=True)
    wrap = _XLAlign(vertical="center", wrap_text=True)
    now = server_now()
    date_txt = ("تاریخ خروجی: " + _parts_export_jalali(
        now.year, now.month, now.day) + f" - {now.hour:02d}:{now.minute:02d}")
    used_names = set()
    total = 0
    for sheet in sheets:
        aoa = sheet.get("aoa")
        if aoa is not None:
            hi = max(0, min(int(sheet.get("headerIndex") or 0), len(aoa) - 1)) if aoa else 0
            meta = [r for r in aoa[:hi] if any(c not in (None, "") for c in r)]
            headers = list(aoa[hi]) if aoa else []
            rows = [list(r) for r in aoa[hi + 1:]]
            title = sheet.get("title") or (
                " — ".join(str(c) for c in meta[0] if c not in (None, ""))
                if meta else "خروجی اکسل")
        else:
            meta = [list(r) for r in (sheet.get("meta") or [])]
            headers = list(sheet.get("headers") or [])
            rows = [list(r) for r in (sheet.get("rows") or [])]
            title = sheet.get("title") or "خروجی اکسل"
        subtitle = str(sheet.get("subtitle") or "")[:500]
        title = str(title)[:300]
        widths = sheet.get("widths") or _xlsx_auto_widths(headers, rows)
        name = re.sub(r"[\\/?*\[\]:]", " ", str(sheet.get("name") or "لیست")).strip()[:31] or "لیست"
        base, n = name, 2
        while name in used_names:
            name = (base[:27] + "-%d" % n)
            n += 1
        used_names.add(name)
        ws = wb.create_sheet(name)
        ws.sheet_view.rightToLeft = True
        for i, width in enumerate(widths, 1):
            ws.column_dimensions[_xl_col_letter(i)].width = max(2.0, min(80.0, float(width)))

        def styled(value, font=None, fill=None, alignment=None, _ws=ws):
            cell = _WOC(_ws, value=_xlsx_safe_cell(value))
            if font is not None:
                cell.font = font
            if fill is not None:
                cell.fill = fill
            if alignment is not None:
                cell.alignment = alignment
            return cell

        header_row = 3 + len(meta)
        # write-only sheets need freeze/filter set before rows append
        ws.freeze_panes = "A%d" % (header_row + 1)
        if headers:
            ws.auto_filter.ref = "A%d:%s%d" % (
                header_row, _xl_col_letter(len(headers)), header_row)
        ws.append([styled(title, font=title_font)])
        ws.append([date_txt, subtitle, "تعداد رکورد: " + str(len(rows))])
        for meta_row in meta:
            ws.append([styled(c) for c in meta_row])
        if headers:
            ws.append([styled(h, font=head_font, fill=head_fill,
                              alignment=center) for h in headers])
        for row in rows:
            ws.append([styled(value, alignment=wrap if isinstance(value, str)
                               and len(value) > 28 else center)
                       for value in row])
        total += len(rows)
    buf = io.BytesIO()
    wb.save(buf)
    safe_name = re.sub(r'[\\/:*?"<>|]', "-", str(filename or "export.xlsx"))[:120]
    if not safe_name.lower().endswith(".xlsx"):
        safe_name += ".xlsx"
    from urllib.parse import quote as _url_quote
    return Response(
        content=buf.getvalue(),
        media_type=("application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"),
        headers={"Content-Disposition":
                 "attachment; filename=\"export.xlsx\"; filename*=UTF-8''"
                 + _url_quote(safe_name),
                 "X-Exported-Rows": str(total),
                 "X-Vendor-Exported": str(total)})


def _vendor_export_response(title, subtitle, headers, widths, rows,
                            sheet_name, filename):
    """Vendor exports use the same unified builder as everything else."""
    return _xlsx_sheets_response(
        [{"name": sheet_name, "title": title, "subtitle": subtitle,
          "headers": headers, "widths": list(widths), "rows": rows}],
        filename)


@app.post("/api/export/xlsx")
def export_unified_xlsx(payload: dict,
                        user: AuthUser = Depends(require_session)):
    """v3.8.26 — generic styled RTL .xlsx for every list export.

    The client sends the exact rows it is showing (current filter,
    sort and selected columns already applied); the server only
    formats. Caps keep a malformed payload from building an
    unbounded workbook.
    """
    body = payload or {}
    sheets = body.get("sheets")
    if not isinstance(sheets, list) or not sheets or len(sheets) > 40:
        raise HTTPException(status_code=400, detail="خروجی نامعتبر است")

    def _bad(detail="خروجی نامعتبر است"):
        raise HTTPException(status_code=400, detail=detail)

    # v3.8.27: every row the builder will write counts toward the cap
    # (meta rows included — they were previously uncounted, so 200k
    # meta rows built a file), widths are validated instead of
    # crashing openpyxl with a 500, and total cells / text sizes are
    # bounded because any logged-in user may call this endpoint.
    total_rows = 0
    total_cells = 0
    for sheet in sheets:
        if not isinstance(sheet, dict):
            _bad()
        for key, limit in (("title", 300), ("subtitle", 500),
                           ("name", 100)):
            value = sheet.get(key)
            if value is not None and (not isinstance(value, str)
                                      or len(value) > limit):
                _bad()
        widths = sheet.get("widths")
        if widths is not None:
            if not isinstance(widths, list) or len(widths) > 64:
                _bad("عرض ستون‌های خروجی نامعتبر است")
            clean_widths = []
            for width in widths:
                if isinstance(width, bool) or not isinstance(
                        width, (int, float)) or not math.isfinite(width):
                    _bad("عرض ستون‌های خروجی نامعتبر است")
                clean_widths.append(max(2.0, min(80.0, float(width))))
            sheet["widths"] = clean_widths
        header_index = sheet.get("headerIndex")
        if header_index is not None and (
                isinstance(header_index, bool)
                or not isinstance(header_index, int)
                or header_index < 0 or header_index > 50):
            _bad()
        aoa = sheet.get("aoa")
        if aoa is not None and not isinstance(aoa, list):
            _bad()
        rows = aoa if isinstance(aoa, list) else sheet.get("rows")
        if not isinstance(rows, list):
            _bad()
        meta = sheet.get("meta")
        if meta is not None and not isinstance(meta, list):
            _bad()
        meta = meta or []
        if len(meta) > 50:
            _bad("تعداد ردیف‌های توضیحی خروجی بیش از حد مجاز است")
        headers = sheet.get("headers")
        if headers is not None and (not isinstance(headers, list)
                                    or len(headers) > 64):
            _bad()
        total_rows += len(rows) + len(meta)
        total_cells += len(headers or [])
        for row in list(rows) + list(meta):
            if not isinstance(row, list) or len(row) > 64:
                _bad()
            total_cells += len(row)
            for cell in row:
                if isinstance(cell, str) and len(cell) > 10000:
                    _bad("متن یکی از سلول‌های خروجی بیش از حد طولانی است")
                if isinstance(cell, (dict, list)):
                    _bad()
    if total_rows > 100000:
        _bad("تعداد ردیف‌های خروجی بیش از حد مجاز است")
    if total_cells > 1000000:
        _bad("حجم خروجی بیش از حد مجاز است")
    filename = body.get("filename")
    if filename is not None and not isinstance(filename, str):
        _bad()
    return _xlsx_sheets_response(sheets, filename)


def _vendor_export_jalali(raw):
    text = str(raw or "")[:10]
    try:
        y, m, d = (int(x) for x in text.split("-"))
        return _parts_export_jalali(y, m, d)
    except Exception:
        return text


def _vendor_po_conditions(db, vendor, part_ids):
    """PO attribution conditions for vendor detail/export (v3.8.42).

    Same priority as the summary map: vendor_id wins; name matches
    (supplier, then chosen, then suggested, then part source) only
    count for rows whose vendor_id is missing/unknown — otherwise a
    PO whose vendor_id and supplier text disagree appeared in BOTH
    vendors' histories while counted once in totals."""
    def _names(col):
        return [name for (name,) in db.query(col).filter(
            col.isnot(None), col != "").distinct().all()
            if _norm_vendor_key(name) == vendor.norm_key]
    known_ids = [vid for (vid,) in db.query(Vendor.id).all()]
    unassigned = or_(PurchaseOrder.vendor_id.is_(None),
                     not_(PurchaseOrder.vendor_id.in_(known_ids))
                     if known_ids else PurchaseOrder.vendor_id.is_(None))
    conds = [PurchaseOrder.vendor_id == vendor.id]
    sup_names = _names(PurchaseOrder.supplier)
    if sup_names:
        conds.append(and_(unassigned,
                          PurchaseOrder.supplier.in_(sup_names)))
    empty_sup = or_(PurchaseOrder.supplier.is_(None),
                    PurchaseOrder.supplier == "")
    chosen_names = _names(PurchaseOrder.chosen_supplier)
    if chosen_names:
        conds.append(and_(unassigned, empty_sup,
                          PurchaseOrder.chosen_supplier.in_(chosen_names)))
    empty_chosen = or_(PurchaseOrder.chosen_supplier.is_(None),
                       PurchaseOrder.chosen_supplier == "")
    sugg_names = _names(PurchaseOrder.suggested_supplier)
    if sugg_names:
        conds.append(and_(
            unassigned, empty_sup, empty_chosen,
            PurchaseOrder.suggested_supplier.in_(sugg_names)))
    if part_ids:
        conds.append(and_(
            unassigned, empty_sup, empty_chosen,
            or_(PurchaseOrder.suggested_supplier.is_(None),
                PurchaseOrder.suggested_supplier == ""),
            PurchaseOrder.part_id.in_(part_ids)))
    return conds


@app.post("/api/vendors/export.xlsx")
def export_vendors_xlsx(payload: dict, db: Session = Depends(get_db),
                        user: AuthUser = Depends(require_admin)):
    """Real .xlsx for the vendor list/detail views (current filter/sort)."""
    body = payload or {}
    kind = str(body.get("kind") or "list")
    _state, data = _load_state_payload(db)
    vendors, agg = _build_vendor_summary_map(db, data)
    rows_by_id = {v.id: _vendor_row(v, agg[v.id]) for v in vendors}
    stamp = server_now().strftime("%Y%m%d-%H%M")
    if kind == "list":
        q = str(body.get("q") or "").strip()
        rows = list(rows_by_id.values())
        if q:
            tokens = [_norm_vendor_key(t) for t in q.split()
                      if _norm_vendor_key(t)]
            def _matches(v):
                hay = _norm_vendor_key(" ".join(str(v.get(k) or "") for k in (
                    "name", "website", "phone", "mobile", "contactPerson",
                    "address", "categoryTags", "notes")))
                return all(t in hay for t in tokens)
            rows = [v for v in rows if _matches(v)]
        sort_key = str(body.get("sortKey") or "orders")
        reverse = int(body.get("sortDir") or -1) < 0
        def _sort_value(v):
            if sort_key == "name":
                return str(v.get("name") or "")
            if sort_key == "parts":
                return v.get("partsCount") or 0
            if sort_key == "spend":
                return v.get("totalSpend") or 0
            if sort_key == "first":
                return v.get("firstOrderDate") or ""
            if sort_key == "lead":
                return v.get("estimatedLeadDays")
            return v.get("totalOrders") or 0
        present = [v for v in rows if _sort_value(v) not in (None, "")]
        missing = [v for v in rows if _sort_value(v) in (None, "")]
        present.sort(key=_sort_value, reverse=reverse)
        rows = present + missing
        headers = ["ردیف", "نام فروشنده", "حوزه تامین", "وب‌سایت", "تلفن",
                   "موبایل", "رابط", "آدرس", "تعداد قطعات", "کل سفارش‌ها",
                   "سفارش‌های تکمیل‌شده", "تاریخ اولین سفارش", "مجموع خرید",
                   "برآورد زمان تامین (روز کاری ش-چ)"]
        out = [[i + 1, v["name"], v["categoryTags"], v["website"],
                v["phone"], v["mobile"], v["contactPerson"], v["address"],
                v["partsCount"], v["totalOrders"], v["completedOrders"],
                _vendor_export_jalali(v["firstOrderDate"]),
                round(v["totalSpend"] or 0),
                v["estimatedLeadDays"] if v["estimatedLeadDays"] is not None else ""]
               for i, v in enumerate(rows)]
        return _vendor_export_response(
            "لیست تامین‌کنندگان و فروشندگان (Vendor List)",
            ("جستجو: " + q) if q else "بدون جستجو", headers,
            (8, 30, 22, 30, 16, 16, 20, 42, 13, 13, 17, 17, 16, 22),
            out, "فروشندگان", "vendors-%s.xlsx" % stamp)
    try:
        vendor_id = int(body.get("vendorId"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="شناسه فروشنده نامعتبر است")
    vendor = next((v for v in vendors if v.id == vendor_id), None)
    if vendor is None:
        raise HTTPException(status_code=404, detail="تامین‌کننده پیدا نشد")
    bucket = agg[vendor.id]
    if kind == "parts":
        headers = ["ردیف", "کد انبار", "نام قطعه", "مشخصات", "موجودی",
                   "واحد", "قیمت", "آخرین تاریخ خرید", "لینک"]
        out = [[i + 1, str(part.get("stockCode") or ""),
                str(part.get("name") or ""), str(part.get("value") or ""),
                part.get("qty") or 0, str(part.get("unit") or "عدد"),
                part.get("price") if part.get("price") is not None else "",
                _vendor_export_jalali(part.get("buyDate")),
                str(part.get("imgLink2") or part.get("imgLink") or "")]
               for i, part in enumerate(bucket["parts"])]
        return _vendor_export_response(
            "قطعات مرتبط با فروشنده — " + vendor.name, "همه قطعات متصل",
            headers, (8, 18, 38, 28, 12, 10, 14, 17, 42), out,
            "قطعات فروشنده", "vendor-parts-%d-%s.xlsx" % (vendor.id, stamp))
    if kind == "orders":
        # Export the whole history, not the detail page's newest 500.
        part_ids = [str(part.get("id")) for part in bucket["parts"]
                    if part.get("id")]
        conds = _vendor_po_conditions(db, vendor, part_ids)
        orders = [_purchase_order_row(po) for po in db.query(PurchaseOrder)
                  .filter(or_(*conds))
                  .order_by(PurchaseOrder.order_date.desc(),
                            PurchaseOrder.id.desc()).all()]
        status_fa = {"completed": "تکمیل شد", "ordered": "در حال تامین",
                     "canceled": "لغو شد"}
        headers = ["ردیف", "کد سفارش", "کد انبار", "نام قطعه",
                   "تعداد سفارش", "دریافت‌شده", "مبلغ", "تاریخ سفارش",
                   "تاریخ تحویل", "مدت تحویل (روز کاری ش-چ)", "وضعیت",
                   "لینک"]
        def _spent(po):
            # Same spend rule as totalSpend: canceled/closed-zero 0,
            # partial pro-rated — export sum must reconcile (v3.8.42).
            if po["status"] == "canceled":
                return 0
            if po.get("closedShortZero"):
                return 0
            if (po["status"] == "completed" and po["qtyOrdered"] > 0
                    and 0 < po["qtyReceived"] < po["qtyOrdered"]):
                return round((po["price"] or 0) * po["qtyReceived"]
                             / po["qtyOrdered"])
            return round(po["price"] or 0)
        out = [[i + 1, po["orderCode"], po["partCode"], po["partName"],
                po["qtyOrdered"], po["qtyReceived"], _spent(po),
                _vendor_export_jalali(po["orderDate"]),
                _vendor_export_jalali(po["completedAt"]),
                po["workingDays"] if po["workingDays"] is not None else "",
                status_fa.get(po["status"], po["status"]), po["link"]]
               for i, po in enumerate(orders)]
        return _vendor_export_response(
            "تاریخچه سفارش‌های خرید — " + vendor.name,
            "همه سفارش‌ها", headers,
            (8, 18, 16, 38, 13, 13, 16, 17, 17, 22, 16, 42), out,
            "تاریخچه خرید", "vendor-orders-%d-%s.xlsx" % (vendor.id, stamp))
    raise HTTPException(status_code=400, detail="نوع خروجی فروشنده نامعتبر است")


@app.get("/api/vendors/{vendor_id}")
def get_vendor_detail(vendor_id: int, db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_admin)):
    """Return full vendor profile, linked warehouse parts, PO history and lead-time stats."""
    v = db.query(Vendor).filter(Vendor.id == vendor_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="تامین‌کننده پیدا نشد")
    _state, data = _load_state_payload(db)
    vendors, agg = _build_vendor_summary_map(db, data)
    bucket = agg.get(v.id) or {
        "parts": [], "pos": [], "durations": [],
        "totalOrders": 0, "completedOrders": 0, "pendingOrders": 0,
        "canceledOrders": 0, "totalSpend": 0.0, "dates": [],
    }
    row = _vendor_row(v, bucket)
    parts_rows = [{
        "id": str(p.get("id")),
        "stockCode": str(p.get("stockCode") or ""),
        "name": str(p.get("name") or ""),
        "value": str(p.get("value") or ""),
        "qty": p.get("qty") or 0,
        "unit": str(p.get("unit") or "عدد"),
        "price": p.get("price"),
        "buyDate": str(p.get("buyDate") or ""),
        "imgLink": str(p.get("imgLink") or ""),
        "imgLink2": str(p.get("imgLink2") or ""),
    } for p in bucket["parts"]]
    # Match the summary assignment exactly: vendor_id, else a supplier
    # name that normalises to this vendor, else (supplier empty) a part
    # whose source normalises to this vendor. The old exact-name query
    # silently dropped history rows the summary had counted.
    _part_ids = [str(part.get("id")) for part in bucket["parts"]
                 if part.get("id")]
    _po_conds = _vendor_po_conditions(db, v, _part_ids)
    po_query = db.query(PurchaseOrder).filter(or_(*_po_conds))
    orders_total = po_query.count()
    po_rows = [_purchase_order_row(po) for po in po_query.order_by(
        PurchaseOrder.order_date.desc(), PurchaseOrder.id.desc())
        .limit(500).all()]
    return {"vendor": row, "parts": parts_rows, "orders": po_rows,
            "ordersTotal": orders_total}


@app.post("/api/vendors")
def create_vendor(payload: dict, db: Session = Depends(get_db),
                  user: AuthUser = Depends(require_admin),
                  x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id, _op_payload, _seen = _op_begin(
        db, payload, user.username, "vendor_create")
    if _seen is not None:
        return _seen
    cleaned = _validate_vendor_fields(payload, partial=False)
    existing = db.query(Vendor).filter(Vendor.norm_key == cleaned["norm_key"]).first()
    if existing:
        raise HTTPException(
            status_code=409,
            detail="تامین‌کننده «%s» قبلاً با همین نام (یا فاصله متفاوت) ثبت شده است" % existing.name)
    now = server_now()
    v = Vendor(
        name=cleaned["name"], norm_key=cleaned["norm_key"],
        website=cleaned.get("website", ""), phone=cleaned.get("phone", ""),
        mobile=cleaned.get("mobile", ""), contact_person=cleaned.get("contact_person", ""),
        address=cleaned.get("address", ""), category_tags=cleaned.get("category_tags", ""),
        notes=cleaned.get("notes", ""), manual_lead_days=cleaned.get("manual_lead_days"),
        created_by=user.username, created_at=now, updated_at=now)
    db.add(v)
    db.flush()
    _insert_warehouse_logs(db, [_warehouse_event(
        user.username, "vendor_add", "vendor_add", v.name,
        "تامین‌کنندهٔ جدید ثبت شد: " + v.name
        + ((" — تلفن: " + v.phone) if v.phone else "")
        + ((" — وب‌سایت: " + v.website) if v.website else ""),
        entity_type="vendors", entity_id=str(v.id), supplier=v.name)])
    _state, data = _load_state_payload(db)
    similar = []
    for other in db.query(Vendor).filter(Vendor.id != v.id).all():
        if _levenshtein_dist(v.norm_key, other.norm_key) <= 2 and min(len(v.norm_key), len(other.norm_key)) >= 4:
            similar.append({"id": other.id, "name": other.name})
    _touch = _load_state_payload(db)[0]
    _touch.version += 1
    _touch.updated_at = server_now()
    version = _touch.version
    _, agg = _build_vendor_summary_map(db, data)
    result = {"ok": True, "version": version,
              "vendor": _vendor_row(v, agg[v.id]), "similar": similar}
    _op_record(db, _op_id, user.username, "vendor_create", result,
               payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result


@app.patch("/api/vendors/{vendor_id}")
def update_vendor(vendor_id: int, payload: dict, db: Session = Depends(get_db),
                  user: AuthUser = Depends(require_admin),
                  x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id, _op_payload, _seen = _op_begin(
        db, payload, user.username, "vendor_update:%d" % vendor_id)
    if _seen is not None:
        return _seen
    v = db.query(Vendor).filter(Vendor.id == vendor_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="تامین‌کننده پیدا نشد")
    old_nk = v.norm_key
    _old_vendor = {k: getattr(v, k) for k in
                   ("name", "website", "phone", "mobile", "contact_person",
                    "address", "category_tags", "notes", "manual_lead_days")}
    cleaned = _validate_vendor_fields(payload, partial=True)
    if "norm_key" in cleaned:
        conflict = db.query(Vendor).filter(
            Vendor.norm_key == cleaned["norm_key"], Vendor.id != v.id).first()
        if conflict:
            raise HTTPException(
                status_code=409,
                detail="نام انتخاب‌شده با «%s» تکراری است — برای یکی‌کردن، از «ادغام فروشندگان» استفاده کنید" % conflict.name)
    for key, value in cleaned.items():
        setattr(v, key, value)
    v.updated_at = server_now()

    state, data = _load_state_payload(db)
    state_changed = False
    renamed_parts = renamed_orders = 0
    if "name" in cleaned:
        new_name = v.name
        for p in data.get("parts", []):
            if isinstance(p, dict) and _norm_vendor_key(p.get("source") or "") == old_nk:
                if p.get("source") != new_name:
                    p["source"] = new_name
                    state_changed = True
                    renamed_parts += 1
        for po in db.query(PurchaseOrder).all():
            _touched = False
            if po.vendor_id == v.id or _norm_vendor_key(po.supplier or "") == old_nk:
                if po.supplier != new_name:
                    renamed_orders += 1
                po.vendor_id = v.id
                po.supplier = new_name
                _touched = True
            # v3.8.42: suggestion/chosen audit text follows the rename
            # (merge already did), and search_text is refreshed.
            for _f, _id_f in (("suggested_supplier", "suggested_vendor_id"),
                              ("chosen_supplier", "chosen_vendor_id")):
                if (getattr(po, _id_f, None) == v.id
                        or _norm_vendor_key(getattr(po, _f, "") or "")
                        == old_nk):
                    setattr(po, _f, new_name)
                    setattr(po, _id_f, v.id)
                    _touched = True
            if _touched:
                po.search_text = _po_search_text(po)
        for sr in db.query(StockRequest).all():
            for _f, _id_f in (("suggested_supplier", "suggested_vendor_id"),
                              ("chosen_supplier", "chosen_vendor_id")):
                if (getattr(sr, _id_f, None) == v.id
                        or _norm_vendor_key(getattr(sr, _f, "") or "")
                        == old_nk):
                    setattr(sr, _f, new_name)
                    setattr(sr, _id_f, v.id)
    _v_labels = {"name": "نام", "website": "وب‌سایت", "phone": "تلفن",
                 "mobile": "موبایل", "contact_person": "شخص تماس",
                 "address": "نشانی", "category_tags": "دسته‌بندی",
                 "notes": "یادداشت", "manual_lead_days": "زمان تامین پیش‌فرض"}
    _v_changes = []
    for _k, _label in _v_labels.items():
        if _audit_equal(_old_vendor.get(_k), getattr(v, _k)):
            continue
        _change = _audit_change(_label, _old_vendor.get(_k), getattr(v, _k))
        if _change:
            _v_changes.append(_change)
    if _v_changes:
        _details = "تامین‌کننده ویرایش شد: " + v.name
        if renamed_parts or renamed_orders:
            _details += (f" — نام تامین‌کننده روی {renamed_parts} قطعه و "
                         f"{renamed_orders} سفارش خرید به‌روز شد")
        _insert_warehouse_logs(db, [_warehouse_event(
            user.username, "vendor_edit", "vendor_edit", v.name, _details,
            entity_type="vendors", entity_id=str(v.id), supplier=v.name,
            changes=_v_changes)])
    if state_changed:
        version = _save_state_with_version(db, state, data)
    else:
        # Vendor-only edits live outside the state JSON, but other open
        # sessions still need a live-sync signal to refresh vendor pages.
        state.version += 1
        state.updated_at = server_now()
        version = state.version
    _, agg = _build_vendor_summary_map(db, data)
    result = {"ok": True, "version": version,
              "vendor": _vendor_row(v, agg[v.id])}
    _op_record(db, _op_id, user.username,
               "vendor_update:%d" % vendor_id, result,
               payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username,
                      scopes=["inv", "pur", "log"] if state_changed
                      else ["pur", "log"])
    return result


@app.post("/api/vendors/merge")
def merge_vendors(payload: dict, db: Session = Depends(get_db),
                  user: AuthUser = Depends(require_admin),
                  x_edit_token: Optional[str] = Header(None)):
    """Merge duplicate/typo source vendor into target vendor without losing any history."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _op_id, _op_payload, _seen = _op_begin(
        db, payload, user.username, "vendor_merge")
    if _seen is not None:
        return _seen
    body = payload or {}
    try:
        src_id = int(body.get("sourceId"))
        tgt_id = int(body.get("targetId"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="شناسه فروشنده مبدا یا مقصد نامعتبر است")
    if src_id == tgt_id:
        raise HTTPException(status_code=400, detail="فروشنده مبدا و مقصد نمی‌توانند یکسان باشند")
    src = db.query(Vendor).filter(Vendor.id == src_id).first()
    tgt = db.query(Vendor).filter(Vendor.id == tgt_id).first()
    if not src or not tgt:
        raise HTTPException(status_code=404, detail="تامین‌کننده مبدا یا مقصد پیدا نشد")

    src_nk = src.norm_key
    src_name = src.name
    state, data = _load_state_payload(db)

    moved_parts = 0
    for p in data.get("parts", []):
        if isinstance(p, dict) and _norm_vendor_key(p.get("source") or "") == src_nk:
            p["source"] = tgt.name
            moved_parts += 1

    moved_orders = 0
    for po in db.query(PurchaseOrder).all():
        if po.vendor_id == src.id or _norm_vendor_key(po.supplier or "") == src_nk:
            po.vendor_id = tgt.id
            po.supplier = tgt.name
            moved_orders += 1
        # v3.8.39: suggestion/chosen references follow the merge, so a
        # later review proposes the surviving vendor, never the dead id.
        _touched = po.vendor_id == tgt.id and moved_orders > 0
        for _f, _id_f in (("suggested_supplier", "suggested_vendor_id"),
                          ("chosen_supplier", "chosen_vendor_id")):
            if (getattr(po, _id_f, None) == src.id
                    or _norm_vendor_key(getattr(po, _f, "") or "")
                    == src_nk):
                setattr(po, _id_f, tgt.id)
                setattr(po, _f, tgt.name)
                _touched = True
        if _touched or po.vendor_id == tgt.id:
            po.search_text = _po_search_text(po)
    for sr in db.query(StockRequest).all():
        for _f, _id_f in (("suggested_supplier", "suggested_vendor_id"),
                          ("chosen_supplier", "chosen_vendor_id")):
            if (getattr(sr, _id_f, None) == src.id
                    or _norm_vendor_key(getattr(sr, _f, "") or "")
                    == src_nk):
                setattr(sr, _id_f, tgt.id)
                setattr(sr, _f, tgt.name)

    # Preserve contact info if target lacked fields that source had
    if tgt.manual_lead_days is None and src.manual_lead_days is not None:
        tgt.manual_lead_days = src.manual_lead_days
    for col in ("website", "phone", "mobile", "contact_person", "address", "category_tags"):
        if not (getattr(tgt, col, "") or "").strip() and (getattr(src, col, "") or "").strip():
            setattr(tgt, col, getattr(src, col))
    if (src.notes or "").strip():
        t_notes = (tgt.notes or "").strip()
        if not t_notes:
            tgt.notes = src.notes
        elif src.notes.strip() not in t_notes:
            tgt.notes = (t_notes + "\n[ادغام از " + src_name + "]: " + src.notes.strip())[:2000]
    tgt.updated_at = server_now()

    _append_vendor_event_to(
        data, tgt, user.username, "vendor_merge",
        "ادغام تامین‌کننده: «%s» در «%s» ادغام شد — قطعات منتقل‌شده: %d، "
        "سفارش‌های منتقل‌شده: %d" % (src_name, tgt.name, moved_parts,
                                      moved_orders),
        changes=[{"label": "تامین‌کنندهٔ ادغام‌شده", "before": src_name,
                  "after": tgt.name}])
    db.delete(src)
    version = _save_state_with_version(db, state, data)
    _, agg = _build_vendor_summary_map(db, data)
    result = {
        "ok": True,
        "version": version,
        "movedParts": moved_parts,
        "movedOrders": moved_orders,
        "targetVendor": _vendor_row(tgt, agg[tgt.id]),
    }
    _op_record(db, _op_id, user.username, "vendor_merge", result,
               payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["inv", "pur", "log"])
    return result


@app.delete("/api/vendors/{vendor_id}")
def delete_vendor(vendor_id: int, db: Session = Depends(get_db),
                  user: AuthUser = Depends(require_admin),
                  x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    v = db.query(Vendor).filter(Vendor.id == vendor_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="تامین‌کننده پیدا نشد")
    _state, data = _load_state_payload(db)
    parts_ref = sum(1 for p in data.get("parts", [])
                    if isinstance(p, dict) and _norm_vendor_key(p.get("source") or "") == v.norm_key)
    po_ref = db.query(PurchaseOrder).filter(
        PurchaseOrder.vendor_id == v.id).count()
    po_ref += sum(
        n for sup, n in db.query(
            PurchaseOrder.supplier, func.count(PurchaseOrder.id))
        .filter(PurchaseOrder.supplier != "",
                or_(PurchaseOrder.vendor_id.is_(None),
                    PurchaseOrder.vendor_id != v.id))
        .group_by(PurchaseOrder.supplier).all()
        if _norm_vendor_key(sup or "") == v.norm_key)
    # v3.8.42: suggested/chosen references count too — deleting left
    # dangling vendor ids that later 400'd the admin review confirm.
    for _model in (PurchaseOrder, StockRequest):
        for _id_col, _txt_col in (
                (_model.suggested_vendor_id, _model.suggested_supplier),
                (_model.chosen_vendor_id, _model.chosen_supplier)):
            po_ref += db.query(_model).filter(_id_col == v.id).count()
            po_ref += sum(
                n for sup, n in db.query(_txt_col, func.count(_model.id))
                .filter(_txt_col != "",
                        or_(_id_col.is_(None), _id_col != v.id))
                .group_by(_txt_col).all()
                if _norm_vendor_key(sup or "") == v.norm_key)
    if parts_ref > 0 or po_ref > 0:
        raise HTTPException(
            status_code=409,
            detail="این فروشنده دارای %d قطعه و %d سفارش ثبت‌شده است — برای تجمیع از «ادغام فروشندگان» استفاده کنید" % (parts_ref, po_ref))
    _insert_warehouse_logs(db, [_warehouse_event(
        user.username, "vendor_delete", "vendor_delete", v.name,
        "تامین‌کننده حذف شد: " + v.name,
        entity_type="vendors", entity_id=str(v.id), supplier=v.name)])
    db.delete(v)
    _touch = _load_state_payload(db)[0]
    _touch.version += 1
    _touch.updated_at = server_now()
    version = _touch.version
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return {"ok": True, "version": version}


# ==== Cycle Count / Stocktaking (انبارگردانی سریع) & Consumption Analytics ====

def _parse_log_dt_utc(ts_val):
    s = str(ts_val or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        pass
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d")
    except Exception:
        return None


@app.post("/api/stocktake/commit")
def commit_stocktake(payload: dict, db: Session = Depends(get_db),
                     user: AuthUser = Depends(require_session),
                     x_edit_token: Optional[str] = Header(None)):
    """Batch cycle-count (انبارگردانی سریع): atomically adjusts part quantities,
    logs every delta + summary, and fulfils pending reservations on stock gains."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _fresh = db.query(User).filter_by(username=user.username).first()
    perms = _user_permissions(_fresh) if _fresh else {}
    if not (_fresh and (_fresh.is_admin or perms.get("warehouse_full"))):
        raise HTTPException(status_code=403, detail="انبارگردانی نیازمند دسترسی کامل بخش انبار است")
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    body = payload or {}
    counts = body.get("counts")
    if not isinstance(counts, list) or not counts:
        raise HTTPException(status_code=400, detail="هیچ شمارشی برای ثبت ارسال نشده است")
    if len(counts) > 5000:
        raise HTTPException(status_code=400, detail="تعداد ردیف‌های انبارگردانی بیش از حد مجاز است")
    _op_id = _clean_op_id(body.get("opId"))
    _op_payload = {k: v for k, v in body.items() if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username, "stocktake",
                     payload=_op_payload)
    if _seen is not None:
        return _seen
    scope_label = str(body.get("scopeLabel") or "کل انبار").strip()[:120]
    state, data = _load_state_payload(db)
    parts_by_id = {str(p.get("id")): p for p in data.get("parts", []) if isinstance(p, dict) and p.get("id")}
    logs = data.setdefault("logs", [])
    now_dt = server_now()
    ts = now_dt.isoformat() + "Z"
    checked = 0
    adjusted = 0
    fulfilled_total = 0.0
    updated_parts = []
    for entry in counts:
        if not isinstance(entry, dict):
            continue
        pid = str(entry.get("partId") or "")
        part = parts_by_id.get(pid)
        if not part:
            raise HTTPException(status_code=404, detail="قطعه مورد نظر در انبار یافت نشد")
        try:
            new_qty = float(entry.get("countedQty"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="مقدار شمارش نامعتبر است")
        if not math.isfinite(new_qty) or new_qty < 0:
            raise HTTPException(status_code=400, detail="مقدار شمارش نمی‌تواند منفی باشد")
        try:
            old_qty = float(part.get("qty") or 0)
        except (TypeError, ValueError):
            old_qty = 0.0
        # v3.8.20: a count is an absolute value taken at count time.
        # If stock moved since (another user/tab), committing it would
        # silently erase that movement — conflict instead.
        if entry.get("expectedQty") is not None:
            try:
                expected_qty = float(entry.get("expectedQty"))
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="مقدار مورد انتظار شمارش نامعتبر است")
            if abs(expected_qty - old_qty) > 1e-9:
                raise HTTPException(
                    status_code=409,
                    detail=("موجودی قطعهٔ «%s» از زمان شمارش تغییر کرده است "
                            "(سیستم: %s)؛ انبارگردانی ثبت نشد، دوباره شمارش کنید"
                            % (str(part.get("name") or pid), _fmt_qty(old_qty))))
        note = str(entry.get("note") or "").strip()[:300]
        checked += 1
        part["lastStocktakeAt"] = ts
        diff = new_qty - old_qty
        if abs(diff) > 1e-9:
            adjusted += 1
            part["qty"] = new_qty
            pname = str(part.get("name") or "")
            pcode = str(part.get("stockCode") or "")
            sign = "+" if diff > 0 else "-"
            det = ("انبارگردانی سریع (" + scope_label + ") — قطعه: " + pname
                   + ((" — کد انبار: " + pcode) if pcode else "")
                   + " — موجودی سیستم: " + _fmt_qty(old_qty)
                   + " — شمارش واقعی: " + _fmt_qty(new_qty)
                   + " — اختلاف: " + sign + _fmt_qty(abs(diff))
                   + ((" — یادداشت: " + note) if note else ""))
            logs.append(_warehouse_event(
                user.username, "in" if diff > 0 else "out",
                "stocktake_in" if diff > 0 else "stocktake_out", pname, det,
                entity_type="parts", entity_id=pid, part_id=pid,
                stock_code=pcode, qty=abs(diff), qty_before=old_qty,
                qty_after=new_qty, delta=diff,
                note=note or "انبارگردانی سریع",
                changes=[{"label": "موجودی", "before": _fmt_qty(old_qty),
                          "after": _fmt_qty(new_qty)}]))
            if diff > 0:
                fulfilled_total += _fulfil_pending_reservations(data, pid)
        updated_parts.append({"id": pid, "qty": part["qty"], "lastStocktakeAt": ts})
    logs.append(_warehouse_event(
        user.username, "edit", "stocktake",
        "انبارگردانی سریع (" + scope_label + ")",
        "انبارگردانی سریع (" + scope_label + "): " + str(checked)
        + " قلم شمارش شد، " + str(adjusted) + " قلم تعدیل شد و "
        + str(checked - adjusted) + " قلم بدون اختلاف بود",
        entity_type="parts", entity_id="", qty=None))
    trim_state_payload(data)
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version, "checked": checked,
              "adjusted": adjusted,
              "fulfilledReservations": fulfilled_total,
              "parts": updated_parts}
    _op_record(db, _op_id, user.username, "stocktake", result,
               payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["inv", "pal", "prj", "pur", "log"])
    return result


@app.get("/api/analytics/consumption")
def get_consumption_analytics(days: int = 90, targetDays: int = 45, safetyPct: int = 20,
                              db: Session = Depends(get_db),
                              user: AuthUser = Depends(require_admin)):
    """Smart consumption velocity, stockout runway, ABC Pareto, and restock advisor."""
    days = max(7, min(int(days), 3650))
    target_days = max(7, min(int(targetDays), 365))
    safety_pct = max(0, min(int(safetyPct), 200))
    safety_mult = 1.0 + (safety_pct / 100.0)
    lead_days = max(7, round(target_days * 0.45))

    _state, data = _load_state_payload(db)
    parts = [p for p in data.get("parts", []) if isinstance(p, dict) and p.get("id")]
    reservations = [r for r in data.get("reservations", []) if isinstance(r, dict)]
    prj_items = [it for it in (data.get("prjItems") or []) if isinstance(it, dict)]

    now_dt = server_now()
    since_dt = now_dt - timedelta(days=days)
    mid_dt = now_dt - timedelta(days=max(1, days // 2))
    bin_count = 6
    bin_secs = max(1.0, (days * 86400.0) / bin_count)

    bom_projects = {}
    bom_total_qty = {}
    for it in prj_items:
        if it.get("manual") or it.get("kind") == "assembly":
            continue
        pid = str(it.get("partId") or "")
        if not pid:
            continue
        prid = str(it.get("prjId") or "")
        if prid:
            bom_projects.setdefault(pid, set()).add(prid)
        try:
            iq = float(it.get("qty") or 0)
        except (TypeError, ValueError):
            iq = 0.0
        if iq > 0:
            bom_total_qty[pid] = bom_total_qty.get(pid, 0.0) + iq

    active_res = {}
    pending_res = {}
    for r in reservations:
        pid = str(r.get("partId") or "")
        if not pid:
            continue
        try:
            q = float(r.get("qty") or 0)
        except (TypeError, ValueError):
            continue
        if q <= 0:
            continue
        if r.get("status") == "pending":
            pending_res[pid] = pending_res.get(pid, 0.0) + q
        else:
            active_res[pid] = active_res.get(pid, 0.0) + q

    in_transit = {}
    for pid, rem in (db.query(
            PurchaseOrder.part_id,
            func.sum(PurchaseOrder.qty_ordered - PurchaseOrder.qty_received))
            .filter(PurchaseOrder.status == "ordered")
            .group_by(PurchaseOrder.part_id).all()):
        if pid and rem and float(rem) > 0:
            in_transit[str(pid)] = float(rem)

    price_by_id = {}
    for p in parts:
        try:
            pr_val = float(p.get("price") or 0)
        except (TypeError, ValueError):
            pr_val = 0.0
        price_by_id[str(p["id"])] = max(0.0, pr_val)

    consumed_by_part = {}
    first_half_by_part = {}
    second_half_by_part = {}
    events_by_part = {}
    bins_by_part = {}
    last_out_dt_by_part = {}
    out_dts_in_win = {}
    timeline_qty = [0.0] * bin_count
    timeline_val = [0.0] * bin_count

    # v3.7.0: consumption comes from indexed warehouse_logs queries —
    # last-out per part as one GROUP BY, and only the requested window's
    # out-rows are read (never the whole history).
    now_epoch = now_dt.replace(tzinfo=timezone.utc).timestamp()
    since_epoch = since_dt.replace(tzinfo=timezone.utc).timestamp()
    out_filter = (WarehouseLog.action == "out",
                  WarehouseLog.action_type.notin_(("stocktake_out", "stocktake")),
                  WarehouseLog.part_id != "",
                  WarehouseLog.qty > 0,
                  WarehouseLog.ts_utc.isnot(None),
                  WarehouseLog.ts_utc <= now_epoch + 12 * 3600)
    for pid, last_epoch in (db.query(WarehouseLog.part_id,
                                     func.max(WarehouseLog.ts_utc))
                            .filter(*out_filter)
                            .group_by(WarehouseLog.part_id).all()):
        if pid and last_epoch:
            last_out_dt_by_part[str(pid)] = datetime.fromtimestamp(
                last_epoch, tz=timezone.utc).replace(tzinfo=None)
    # Window aggregates in SQL: per part+bin sums, halves, event counts
    # and distinct out-days — never one Python row per log entry.
    mid_epoch = mid_dt.replace(tzinfo=timezone.utc).timestamp()
    bin_expr = func.cast((WarehouseLog.ts_utc - since_epoch) / bin_secs,
                         Integer)
    agg_rows = (db.query(
        WarehouseLog.part_id, bin_expr,
        func.sum(WarehouseLog.qty), func.count(WarehouseLog.id),
        func.sum(case((WarehouseLog.ts_utc < mid_epoch,
                       WarehouseLog.qty), else_=0)))
        .filter(*out_filter, WarehouseLog.ts_utc >= since_epoch)
        .group_by(WarehouseLog.part_id, bin_expr).all())
    for pid_raw, bidx_raw, q_sum, ev_count, first_sum in agg_rows:
        pid = str(pid_raw or "")
        if not pid:
            continue
        q = float(q_sum or 0)
        bidx = min(bin_count - 1, max(0, int(bidx_raw or 0)))
        consumed_by_part[pid] = consumed_by_part.get(pid, 0.0) + q
        events_by_part[pid] = events_by_part.get(pid, 0) + int(ev_count or 0)
        first_half_by_part[pid] = (first_half_by_part.get(pid, 0.0)
                                   + float(first_sum or 0))
        pb = bins_by_part.setdefault(pid, [0.0] * bin_count)
        pb[bidx] += q
        timeline_qty[bidx] += q
        timeline_val[bidx] += q * price_by_id.get(pid, 0.0)
    for pid in consumed_by_part:
        second_half_by_part[pid] = (consumed_by_part[pid]
                                    - first_half_by_part.get(pid, 0.0))
    day_expr = func.date(WarehouseLog.ts_utc, "unixepoch")
    for pid_raw, day in (db.query(WarehouseLog.part_id, day_expr)
                         .filter(*out_filter,
                                 WarehouseLog.ts_utc >= since_epoch)
                         .group_by(WarehouseLog.part_id, day_expr).all()):
        if pid_raw and day:
            out_dts_in_win.setdefault(str(pid_raw), []).append(
                datetime.strptime(day, "%Y-%m-%d"))

    items = []
    critical_n = warning_n = watch_n = stagnant_n = project_standby_n = active_n = 0
    total_consumed_qty = total_consumed_val = total_stock_val = total_restock_cost = 0.0

    for p in parts:
        pid = str(p["id"])
        try:
            on_hand = float(p.get("qty") or 0)
        except (TypeError, ValueError):
            on_hand = 0.0
        res_a = active_res.get(pid, 0.0)
        res_p = pending_res.get(pid, 0.0)
        avail = max(0.0, on_hand - res_a)
        transit = in_transit.get(pid, 0.0)
        price = price_by_id.get(pid, 0.0)

        bom_prjs = bom_projects.get(pid, set())
        bom_prj_cnt = len(bom_prjs)
        bom_qty_val = round(bom_total_qty.get(pid, 0.0), 2)
        pref = str(p.get("projectRef") or "").strip()
        has_project_link = (bom_prj_cnt > 0 or bool(pref))

        last_out_dt = last_out_dt_by_part.get(pid)
        days_since_last_out = max(0, int((now_dt - last_out_dt).total_seconds() // 86400)) if last_out_dt else None
        buy_dt = _parse_log_dt_utc(p.get("buyDate"))
        if days_since_last_out is not None:
            waiting_days = days_since_last_out
        elif buy_dt is not None and buy_dt <= now_dt + timedelta(hours=12):
            waiting_days = max(0, int((now_dt - buy_dt).total_seconds() // 86400))
        else:
            waiting_days = None

        win_dts = sorted(out_dts_in_win.get(pid) or [])
        distinct_days = {d.strftime("%Y-%m-%d") for d in win_dts}
        avg_gap_days = None
        if len(distinct_days) >= 2:
            span_days = max(1.0, (win_dts[-1] - win_dts[0]).total_seconds() / 86400.0)
            avg_gap_days = round(span_days / float(len(distinct_days) - 1), 1)

        low_raw = p.get("lowMin")
        low_min = None
        if low_raw is not None and str(low_raw) != "":
            try:
                lv = float(low_raw)
                if lv >= 0:
                    low_min = lv
            except (TypeError, ValueError):
                pass

        cons = consumed_by_part.get(pid, 0.0)
        ev_cnt = events_by_part.get(pid, 0)
        daily_burn = cons / float(days)
        monthly_burn = daily_burn * 30.0
        h1 = first_half_by_part.get(pid, 0.0)
        h2 = second_half_by_part.get(pid, 0.0)
        if h1 > 0:
            accel_pct = round(((h2 - h1) / h1) * 100.0, 1)
        elif h2 > 0:
            accel_pct = 100.0
        else:
            accel_pct = 0.0

        pb = bins_by_part.get(pid, [0.0] * bin_count)
        active_bins = sum(1 for v in pb if v > 0)
        cv = None
        adi = None
        xyz = "-"
        if cons > 0:
            mean_b = cons / float(bin_count)
            var_b = sum((v - mean_b) ** 2 for v in pb) / float(bin_count)
            cv = round(math.sqrt(var_b) / mean_b, 2) if mean_b > 1e-9 else 0.0
            adi = round(float(bin_count) / float(max(1, active_bins)), 2)
            if cv <= 0.50:
                xyz = "X"
                demand_pattern = "smooth"
            elif cv <= 1.05:
                xyz = "Y"
                demand_pattern = "intermittent" if adi >= 1.5 else "erratic"
            else:
                xyz = "Z"
                demand_pattern = "single_burst" if active_bins <= 1 else "lumpy"
        else:
            demand_pattern = "project_standby" if (has_project_link or res_a > 0 or res_p > 0) else "dormant"

        runway_days = round(avail / daily_burn, 1) if daily_burn > 1e-9 else (0.0 if (avail <= 0 and res_p > 0) else None)
        eff_supply = avail + transit
        suggested_min = math.ceil(daily_burn * lead_days * safety_mult) if daily_burn > 1e-9 else (int(low_min) if low_min is not None else 0)
        target_stock = (math.ceil(daily_burn * target_days * safety_mult) if daily_burn > 1e-9 else 0) + res_p
        min_floor = float(low_min or 0.0)
        desired_level = max(float(target_stock), min_floor + res_p if (low_min is not None and avail <= low_min) else 0.0)
        suggested_order = max(0, math.ceil(desired_level - eff_supply))

        cons_val = cons * price
        stk_val = on_hand * price
        restock_cost = suggested_order * price

        total_consumed_qty += cons
        total_consumed_val += cons_val
        total_stock_val += stk_val
        total_restock_cost += restock_cost

        low_hit = (low_min is not None and avail <= low_min)
        reason = ""
        if (daily_burn > 1e-9 and (avail <= 0 or (runway_days is not None and runway_days <= 14))) or res_p > eff_supply + 1e-9:
            urgency = "critical"
            critical_n += 1
            if res_p > eff_supply + 1e-9:
                reason = "رزرو معلق بیش از موجودی و سفارش در راه"
            elif avail <= 0:
                reason = "موجودی صفر با مصرف فعال ماهانه"
            else:
                reason = f"پوشش بحرانی ({round(runway_days)} روز)"
        elif (daily_burn > 1e-9 and runway_days is not None and runway_days <= 30) or (suggested_order > 0 and low_hit):
            urgency = "warning"
            warning_n += 1
            reason = "کمبود زیر آستانه / نزدیک اتمام"
        elif suggested_order > 0:
            urgency = "watch"
            watch_n += 1
            reason = f"تامین برای پوشش {target_days} روز"
        elif daily_burn > 1e-9:
            urgency = "healthy"
            reason = "موجودی پایدار"
        elif on_hand > 0 and res_a == 0 and res_p == 0:
            if has_project_link:
                urgency = "project_standby"
                project_standby_n += 1
                w_txt = f" · انتظار: {waiting_days} روز" if waiting_days is not None else ""
                reason = (f"آماده برای BOM {bom_prj_cnt} پروژه{w_txt}"
                          if bom_prj_cnt > 0
                          else f"مرتبط با پروژه (بدون خروج در بازه){w_txt}")
            else:
                urgency = "stagnant"
                stagnant_n += 1
                if days_since_last_out is not None:
                    reason = f"بدون مصرف در {days} روز (آخرین خروج: {days_since_last_out} روز پیش)"
                elif waiting_days is not None:
                    reason = f"بدون خروج از زمان ثبت ({waiting_days} روز در انبار)"
                else:
                    reason = "بدون مصرف و بدون اتصال به پروژه"
        elif res_a > 0:
            urgency = "healthy"
            reason = f"رزرو فعال برای پروژه ({round(res_a, 2):g})"
        else:
            urgency = "healthy"
            reason = "بدون مصرف و بدون موجودی"

        if cons > 0:
            active_n += 1

        items.append({
            "id": pid,
            "stockCode": str(p.get("stockCode") or ""),
            "name": str(p.get("name") or ""),
            "value": str(p.get("value") or ""),
            "unit": str(p.get("unit") or "عدد"),
            "locationId": p.get("locationId"),
            "palletId": p.get("palletId"),
            "source": str(p.get("source") or ""),
            "price": price,
            "onHand": on_hand,
            "available": avail,
            "reserved": res_a,
            "pendingRes": res_p,
            "inTransit": transit,
            "lowMin": low_min,
            "consumedTotal": round(cons, 2),
            "monthlyBurn": round(monthly_burn, 2),
            "dailyBurn": round(daily_burn, 3),
            "accelPct": accel_pct,
            "outEvents": ev_cnt,
            "bins": [round(x, 2) for x in pb],
            "activeBins": active_bins,
            "cv": cv,
            "adi": adi,
            "daysSinceLastOut": days_since_last_out,
            "waitingDays": waiting_days,
            "avgGapDays": avg_gap_days,
            "bomProjectCount": bom_prj_cnt,
            "bomTotalQty": bom_qty_val,
            "demandPattern": demand_pattern,
            "runwayDays": runway_days,
            "suggestedMin": int(suggested_min),
            "suggestedOrderQty": int(suggested_order),
            "estRestockCost": round(restock_cost, 2),
            "stockValue": round(stk_val, 2),
            "consumedValue": round(cons_val, 2),
            "abc": "-",
            "xyz": xyz,
            "abcXyz": "-",
            "policyHint": "",
            "urgency": urgency,
            "reason": reason,
        })

    policy_map = {
        "AX": "جریان مستمر و کلیدی · سفارش‌دهی خودکار (JIT)",
        "AY": "کلیدی و دوره‌ای · همگام‌سازی با برنامه تولید",
        "AZ": "کلیدی ولی نامنظم/پروژه‌ای · خرید طبق BOM تاییدشده",
        "BX": "مصرف منظم متوسط · حفظ ذخیره اطمینان استاندارد",
        "BY": "مصرف دوره‌ای متوسط · بازبینی دوره‌ای سفارش",
        "BZ": "پراکنده متوسط · خرید پس از قطعی شدن پروژه",
        "CX": "مصرف منظم کم‌ارزش · خرید عمده‌ی اقتصادی",
        "CY": "کم‌ارزش و دوره‌ای · تامین با حداقل هزینه انبار",
        "CZ": "پراکنده و کم‌ارزش · فقط در صورت نیاز قطعی",
    }

    active_items = [x for x in items if x["consumedTotal"] > 0]
    use_val = sum(x["consumedValue"] for x in active_items) > 0
    metric_key = "consumedValue" if use_val else "consumedTotal"
    total_metric = sum(x[metric_key] for x in active_items)
    abc_counts = {"A": 0, "B": 0, "C": 0}
    xyz_counts = {"X": 0, "Y": 0, "Z": 0}
    abc_xyz_counts = {a + b: 0 for a in ("A", "B", "C") for b in ("X", "Y", "Z")}
    if total_metric > 0:
        active_items.sort(key=lambda x: x[metric_key], reverse=True)
        cum = 0.0
        for x in active_items:
            cum += x[metric_key]
            share = cum / total_metric
            if share <= 0.80 or abc_counts["A"] == 0:
                x["abc"] = "A"
            elif share <= 0.95:
                x["abc"] = "B"
            else:
                x["abc"] = "C"
            abc_counts[x["abc"]] += 1
            if x["xyz"] in xyz_counts:
                xyz_counts[x["xyz"]] += 1
                combo = x["abc"] + x["xyz"]
                x["abcXyz"] = combo
                abc_xyz_counts[combo] = abc_xyz_counts.get(combo, 0) + 1
                x["policyHint"] = policy_map.get(combo, "")

    for x in items:
        if not x["policyHint"]:
            if x["urgency"] == "project_standby":
                x["policyHint"] = "ذخیره در انبار برای BOM پروژه (آماده مصرف پس از صدور سفارش)"
            elif x["urgency"] == "stagnant":
                x["policyHint"] = "بدون خروج در بازه و بدون اتصال به پروژه"

    urg_rank = {"critical": 0, "warning": 1, "watch": 2, "healthy": 3, "project_standby": 4, "stagnant": 5}
    items.sort(key=lambda x: (urg_rank.get(x["urgency"], 9), -x["suggestedOrderQty"], -x["monthlyBurn"], x["name"]))

    timeline = []
    for b in range(bin_count):
        b_start = (since_dt + timedelta(seconds=b * bin_secs)).strftime("%Y-%m-%d")
        b_end = (since_dt + timedelta(seconds=(b + 1) * bin_secs)).strftime("%Y-%m-%d")
        timeline.append({"start": b_start, "end": b_end,
                         "qty": round(timeline_qty[b], 2),
                         "value": round(timeline_val[b], 2)})

    return {
        "days": days,
        "targetDays": target_days,
        "safetyPct": safety_pct,
        "summary": {
            "totalParts": len(items),
            "activeParts": active_n,
            "criticalCount": critical_n,
            "warningCount": warning_n,
            "watchCount": watch_n,
            "projectStandbyCount": project_standby_n,
            "stagnantCount": stagnant_n,
            "abcCounts": abc_counts,
            "xyzCounts": xyz_counts,
            "abcXyzCounts": abc_xyz_counts,
            "totalConsumedQty": round(total_consumed_qty, 2),
            "totalConsumedValue": round(total_consumed_val, 2),
            "totalStockValue": round(total_stock_val, 2),
            "totalRestockCost": round(total_restock_cost, 2),
        },
        "timeline": timeline,
        "items": items,
    }


@app.post("/api/analytics/apply-min")
def apply_suggested_min(payload: dict, db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_session),
                      x_edit_token: Optional[str] = Header(None)):
    """Batch-apply suggested lowMin thresholds from Consumption Analytics."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _fresh = db.query(User).filter_by(username=user.username).first()
    perms = _user_permissions(_fresh) if _fresh else {}
    if not (_fresh and (_fresh.is_admin or perms.get("warehouse_full"))):
        raise HTTPException(status_code=403, detail="ویرایش حد هشدار نیازمند دسترسی کامل بخش انبار است")
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    body = payload or {}
    updates = body.get("updates")
    if not isinstance(updates, list) or not updates:
        raise HTTPException(status_code=400, detail="لیست بروزرسانی خالی است")
    state, data = _load_state_payload(db)
    parts_by_id = {str(p.get("id")): p for p in data.get("parts", []) if isinstance(p, dict) and p.get("id")}
    logs = data.setdefault("logs", [])
    now_dt = server_now()
    ts = now_dt.isoformat() + "Z"
    updated_count = 0
    for u in updates:
        if not isinstance(u, dict):
            continue
        pid = str(u.get("partId") or "")
        part = parts_by_id.get(pid)
        if not part:
            continue
        try:
            lm = int(u.get("lowMin"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="مقدار حد هشدار نامعتبر است")
        if lm < 0:
            raise HTTPException(status_code=400, detail="حد هشدار نمی‌تواند منفی باشد")
        old_lm = part.get("lowMin")
        if _audit_equal(old_lm, lm):
            continue
        part["lowMin"] = lm
        updated_count += 1
        logs.append(_warehouse_event(
            user.username, "edit", "part_edit", str(part.get("name") or ""),
            f"تنظیم هوشمند حد هشدار قطعه «{part.get('name') or ''}»",
            entity_type="parts", entity_id=pid, part_id=pid,
            stock_code=str(part.get("stockCode") or ""), qty=None,
            note="پیشنهاد هوشمند مصرف",
            changes=[{"label": "حد هشدار",
                      "before": "" if old_lm is None else _fmt_qty(old_lm),
                      "after": _fmt_qty(lm)}]))
    trim_state_payload(data)
    version = _save_state_with_version(db, state, data)
    db.commit()
    _record_state_rev(version, user.username, scopes=["inv", "log"])
    return {"ok": True, "version": version, "updatedCount": updated_count}


@app.post("/api/analytics/queue-purchase")
def analytics_queue_purchase(payload: dict, db: Session = Depends(get_db),
                             user: AuthUser = Depends(require_session),
                             x_edit_token: Optional[str] = Header(None)):
    """Admin queues recommended restock parts directly into Stage C («نیازمند خرید و تامین»)."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username, "queue_purchase",
                     payload=_op_payload)
    if _seen is not None:
        return _seen
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    body = payload or {}
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="موردی برای ارسال به لیست خرید انتخاب نشده است")
    if len(items) > 200:
        raise HTTPException(status_code=400, detail="در هر ارسال حداکثر 200 قلم مجاز است")
    state, data = _load_state_payload(db)
    # Dedup against ANY open supply row for the part, not only earlier
    # smart suggestions: queueing a part a user already requested (or
    # that is already ordered) would double-order it.
    already = {r.part_id for r in db.query(StockRequest.part_id).filter(
        StockRequest.kind == "supply",
        StockRequest.status.in_(("pending", "awaiting_approval",
                                 "added_to_purchase", "ordered"))).all()}
    # An open shortage PO for the part also blocks queueing (A13).
    already |= {r.part_id for r in db.query(PurchaseOrder.part_id).filter(
        PurchaseOrder.source_kind == "shortage",
        PurchaseOrder.status == "ordered").all()}
    parts_by_id = {str(p.get("id")): p for p in data.get("parts", []) if isinstance(p, dict) and p.get("id")}
    now_dt = server_now()
    created = []
    skipped = 0
    for it in items:
        if not isinstance(it, dict):
            skipped += 1
            continue
        pid = str(it.get("partId") or "")
        part = parts_by_id.get(pid)
        if not part or pid in already:
            skipped += 1
            continue
        already.add(pid)
        qty = _finite_number(
            it.get("qty"),
            "تعداد پیشنهادی باید بیشتر از صفر و حداکثر 1000000 باشد",
            lo=0, hi=1000000)
        if qty <= 0:
            raise HTTPException(status_code=400, detail="تعداد پیشنهادی باید بیشتر از صفر و حداکثر 1000000 باشد")
        note = str(it.get("note") or "پیشنهاد هوشمند سیستم بر اساس روند مصرف").strip()[:1000]
        row = StockRequest(
            part_id=pid,
            part_code=str(part.get("stockCode") or ""),
            part_name=str(part.get("name") or ""),
            unit=str(part.get("unit") or "عدد"),
            qty=qty,
            project_id="",
            project_name="پیشنهاد هوشمند تامین",
            note=note,
            requester=user.username,
            created_at=now_dt,
            status="added_to_purchase",
            kind="supply",
            approved_by=user.username,
            approved_at=now_dt,
            current_approver=None,
            approval_history="[]",
        )
        db.add(row)
        db.flush()
        created.append(_stock_request_row(row, data))
        _append_request_event(
            data, row, user.username,
            "درخواست تامین: پیشنهاد هوشمند تامین به لیست خرید ارسال شد"
            + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
            + " — تعداد: " + _fmt_qty(row.qty))
    if not created:
        # Fully deduped no-op: do not bump the state version/rev or
        # wake every client's live-sync for nothing.
        db.rollback()
        return {"ok": True, "count": 0, "skipped": skipped, "rows": [],
                "version": int(getattr(state, "version", 0) or 0)}
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "count": len(created), "skipped": skipped,
              "rows": created, "version": version}
    _op_record(db, _op_id, user.username, "queue_purchase", result,
               payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result


@app.post("/api/supply-requests/{rid}/cancel-purchase")
def cancel_queued_supply_request(rid: int, payload: dict = None, db: Session = Depends(get_db),
                                 user: AuthUser = Depends(require_session),
                                 x_edit_token: Optional[str] = Header(None)):
    """Admin cancels a supply request sitting in the purchase list
    (status 'added_to_purchase', not yet ordered) from the «مدیریت خرید»
    tab. The still-pending cancel stays on POST /api/stock-requests/{id}/cancel."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    _op_id = _clean_op_id((payload or {}).get("opId"))
    _op_payload = {k: v for k, v in (payload or {}).items()
                   if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username,
                     "cancel_purchase:%d" % rid, payload=_op_payload)
    if _seen is not None:
        return _seen
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if getattr(row, "kind", None) != "supply":
        raise HTTPException(status_code=409, detail="این یک درخواست کسر است")
    if row.status != "added_to_purchase":
        raise HTTPException(status_code=409, detail="فقط درخواست در لیست خرید قابل لغو است")
    state, data = _load_state_payload(db)
    row.status = "canceled"
    row.canceled_by = user.username
    row.canceled_at = server_now()
    details = (_request_kind_label(row) + ": کاربر " + user.username
               + " درخواست کاربر " + row.requester + " را از لیست خرید لغو کرد"
               + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
               + " — تعداد: " + _fmt_qty(row.qty)
               + " — پروژه: " + (row.project_name or "بدون پروژه هدف"))
    _append_request_event(data, row, user.username, details,
                          event_status="cancelled")
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version,
              "row": _stock_request_row(row, data)}
    _op_record(db, _op_id, user.username, "cancel_purchase:%d" % rid,
               result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["pur", "log"])
    return result


@app.patch("/api/stock-requests/{rid}")
def edit_stock_request(rid: int, payload: dict, db: Session = Depends(get_db),
                       user: AuthUser = Depends(require_session),
                       x_edit_token: Optional[str] = Header(None)):
    """The requester edits qty / target project / note while still pending."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.requester != user.username:
        raise HTTPException(status_code=403, detail="فقط صاحب درخواست می‌تواند آن را ویرایش کند")
    # v89: a requester WITH edit access edits only while holding the edit
    # lock (same owned_lock() 409 as PUT /api/state). A preview-only
    # requester cannot hold a lock, so their own-request edit stays
    # lock-free — preview users' own-request flow is unaffected.
    current = db.query(User).filter_by(username=user.username).first()
    if current and (current.is_admin or current.can_edit):
        owned_lock(db, "edit", user.username, x_edit_token)
        _check_no_maintenance(db, user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    if row.status not in ("pending", "awaiting_approval"):
        raise HTTPException(status_code=409, detail="فقط درخواست در انتظار تأیید قابل ویرایش است")
    body = payload or {}
    _op_id = _clean_op_id(body.get("opId"))
    _op_payload = {k: v for k, v in body.items() if k != "opId"}
    _seen = _op_seen(db, _op_id, user.username,
                     "request_edit:%d" % rid, payload=_op_payload)
    if _seen is not None:
        return _seen
    qty = _finite_number(body.get("qty"),
                         "تعداد باید بیشتر از صفر و حداکثر 1000000 باشد",
                         lo=0, hi=1000000)
    if qty <= 0:
        raise HTTPException(status_code=400, detail="تعداد باید بیشتر از صفر باشد")
    state, data = _load_state_payload(db)
    project_id = str(body.get("projectId") or "")
    project_name = "بدون پروژه هدف"
    if project_id:
        project = next((p for p in data.get("projects", []) if isinstance(p, dict)
                        and str(p.get("id")) == project_id), None)
        if not project:
            raise HTTPException(status_code=404, detail="پروژه هدف پیدا نشد")
        project_name = str(project.get("name") or project_name)
    note = str(body.get("note") or "").strip()[:1000]
    # Re-check the stock premise at edit time (historical limitation):
    # a part-page supply request is only for an out-of-stock part, and
    # a deduct request may not exceed what is available now.
    # v3.8.37: «سفارشات من» orders (order_source='my_orders') and
    # unregistered items have no such premise — ordering ahead of
    # need / a not-yet-registered item is the whole point.
    _unreg = bool(getattr(row, "is_unregistered", 0))
    _my_order = getattr(row, "order_source", "") == "my_orders"
    _on_hand, available = (None, None) if _unreg else \
        _stock_request_stock(data, row.part_id)
    if not _unreg and available is None:
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    if getattr(row, "kind", None) == "supply" and not _my_order \
            and not _unreg and available > 0:
        raise HTTPException(
            status_code=400,
            detail="این قطعه اکنون موجود است (موجودی قابل دسترس: %s) — درخواست تامین دیگر لازم نیست؛ آن را لغو کنید"
                   % _fmt_qty(available))
    if getattr(row, "kind", None) != "supply" and available is not None \
            and qty > available:
        raise HTTPException(
            status_code=400,
            detail="تعداد بیشتر از موجودی قابل دسترس است (موجودی قابل دسترس: %s)"
                   % _fmt_qty(available))
    changes = []
    if qty != row.qty:
        changes.append({"label": "تعداد", "before": _fmt_qty(row.qty),
                        "after": _fmt_qty(qty)})
    if project_id != row.project_id:
        changes.append({"label": "پروژه",
                        "before": row.project_name or "بدون پروژه هدف",
                        "after": project_name})
    if note != row.note:
        changes.append({"label": "یادداشت", "before": row.note or "",
                        "after": note})
    # v3.8.37: unregistered identity is editable by its owner while
    # pending; an existing part's identity is immutable here.
    _item_edits = {}
    if _unreg:
        _specs = (("name", "نام قلم", "part_name", 200, True),
                  ("mpn", "پارت نامبر", "item_mpn", 200, False),
                  ("itemMpn", "پارت نامبر", "item_mpn", 200, False),
                  ("manufacturer", "سازنده", "item_manufacturer", 200, False),
                  ("itemManufacturer", "سازنده", "item_manufacturer", 200, False),
                  ("value", "مشخصات / مقدار", "item_value", 200, False),
                  ("itemValue", "مشخصات / مقدار", "item_value", 200, False),
                  ("unit", "واحد", "unit", 50, False))
        for _key, _label, _attr, _max, _req in _specs:
            if _key in body:
                _val = _clean_item_text(body.get(_key), _label, _max,
                                        required=_req)
                if _attr == "unit" and not _val:
                    _val = "عدد"
                _item_edits[_attr] = (_label, _val)
        if "link" in body or "itemLink" in body:
            _item_edits["item_link"] = (
                "لینک خرید",
                _clean_item_link(body.get("link", body.get("itemLink"))))
        if "similarAck" in body:
            _ack = body.get("similarAck")
            _item_edits["similar_ack"] = (
                "تأیید بررسی مشابه",
                "1" if _ack in (True, 1, "1", "true")
                else _clean_item_text(_ack, "تأیید بررسی مشابه", 200))
        for _attr, (_label, _val) in _item_edits.items():
            if _val != (getattr(row, _attr, "") or ""):
                changes.append({"label": _label,
                                "before": getattr(row, _attr, "") or "",
                                "after": _val})
    # v3.8.42: suggested supplier/link are editable while pending;
    # proposal must never review a stale suggestion.
    _sug_edits = {}
    if getattr(row, "kind", None) == "supply" and (
            "suggestedSupplier" in body or "supplier" in body
            or "suggestedLink" in body or "suggestedVendorId" in body):
        _sup, _vid, _link = _parse_supplier_suggestion(db, body)
        _sug_edits = {"suggested_supplier": _sup,
                      "suggested_vendor_id": _vid,
                      "suggested_link": _link}
        for _attr, _label in (("suggested_supplier", "فروشنده پیشنهادی"),
                              ("suggested_link", "لینک خرید پیشنهادی")):
            if _sug_edits[_attr] != (getattr(row, _attr, "") or ""):
                changes.append({"label": _label,
                                "before": getattr(row, _attr, "") or "",
                                "after": _sug_edits[_attr]})
    if not changes:
        db.commit()
        return {"ok": True, "version": state.version, "row": _stock_request_row(row, data),
                "changed": False}
    row.qty = qty
    row.project_id = project_id
    row.project_name = project_name
    row.note = note
    for _attr, (_label, _val) in _item_edits.items():
        setattr(row, _attr, _val)
    for _attr, _val in _sug_edits.items():
        setattr(row, _attr, _val)
    # Editing qty/project after a supervisor approved resets the
    # approval chain: the approval was for the old content (A12).
    _hist = _parse_approval_history(
        getattr(row, "approval_history", "[]"))
    _material = any(c["label"] in (
        "تعداد", "پروژه", "نام قلم", "پارت نامبر", "سازنده",
        "مشخصات / مقدار", "واحد", "لینک خرید",
        "فروشنده پیشنهادی", "لینک خرید پیشنهادی") for c in changes)
    if _material and _hist:
        _requester = db.query(User).filter(
            User.username == row.requester).first()
        _first = _effective_approver(
            db, getattr(_requester, "approver", None)
            if _requester else "", row.requester)
        # v3.8.42: keep prior approvals in the record; append the
        # reset instead of erasing who approved what, when.
        _hist.append({
            "approver": user.username, "action": "reset",
            "at": server_now().isoformat() + "Z",
            "note": "ویرایش اساسی درخواست — زنجیره تأیید از ابتدا"})
        row.approval_history = json.dumps(_hist)
        row.current_approver = _first or None
        row.status = "awaiting_approval" if _first else "pending"
    details = (_request_kind_label(row) + ": کاربر " + user.username
               + " درخواست خود را ویرایش کرد — قطعه: " + row.part_name
               + " — کد انبار: " + row.part_code)
    _append_request_event(data, row, user.username, details, changes=changes)
    raw = _state_raw(db, data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    version = state.version
    result = {"ok": True, "version": version,
              "row": _stock_request_row(row, data), "changed": True}
    _op_record(db, _op_id, user.username, "request_edit:%d" % rid,
               result, payload=_op_payload)
    db.commit()
    _record_state_rev(version, user.username, scopes=["log"])
    return result
# ==== Local warehouse log (state["logs"]) — paginated read API ====
# Rows stay inside app_state (they are part of the backup file) but are served
# page by page, so the poll/save payload stays small even with 50k records.

# /api/logs and /api/logs/meta run on every page change and on each search
# keystroke. Parsing the whole state blob (up to 50k log rows) for each call
# made the log tab slower as the warehouse grew, so the parsed rows and their
# summary are cached until app_state.version changes. A snapshot is built once
# and then treated as read-only; the next version replaces it atomically.
# ==== Warehouse log kinds ====
# The events list is grouped so one question stays askable ("what happened to
# the pallets?") instead of scanning every row. A kind is derived on read, so
# rows written before entityType existed are classified by the same rules.
# `project:<id>` is not a kind: it is a per-project view handled by get_logs().
LOG_KIND_CATEGORY = {
    "part_in": "parts", "part_out": "parts", "part_add": "parts",
    "part_edit": "parts", "part_delete": "parts", "part_request": "parts",
    "supply_request": "parts", "part_image": "parts",
    "part_substitute": "parts", "stocktake_in": "parts",
    "stocktake_out": "parts", "stocktake": "parts",
    "pallet_add": "pallets", "pallet_edit": "pallets", "pallet_delete": "pallets",
    "pallet_group": "pallets",
    "project_add": "projects", "project_delete": "projects", "project_edit": "projects",
    "project_bom": "projects", "project_reserve": "projects",
    "project_order_add": "projects", "project_order_edit": "projects",
    "project_order_cancel": "projects", "project_group": "projects",
    "agg_order_add": "projects", "agg_order_edit": "projects",
    "agg_order_cancel": "projects", "agg_order_delete": "projects",
    "purchase_create": "purchases", "purchase_edit": "purchases",
    "purchase_receive": "purchases", "purchase_cancel": "purchases",
    "purchase_close": "purchases",
    "vendor_add": "vendors", "vendor_edit": "vendors",
    "vendor_delete": "vendors", "vendor_merge": "vendors",
    "vendor_sync": "vendors",
    "category": "categories",
    "state_restore": "other", "log_import": "other", "bulk_image": "other",
    "other": "other",
}
LOG_CATEGORIES = ("parts", "pallets", "projects", "purchases", "vendors",
                  "categories", "other")
_LOG_KIND_LABELS = {
    "part_in": "ورود", "part_out": "خروج", "part_add": "ثبت اولیه",
    "part_edit": "ویرایش قطعه", "part_delete": "حذف قطعه",
    "part_request": "درخواست کسر", "supply_request": "درخواست تامین",
    "part_image": "تصویر قطعه", "part_substitute": "قطعه جایگزین",
    "stocktake_in": "انبارگردانی — افزایش", "stocktake_out": "انبارگردانی — کاهش",
    "stocktake": "انبارگردانی",
    "pallet_add": "پالت جدید", "pallet_edit": "ویرایش پالت",
    "pallet_delete": "حذف پالت", "pallet_group": "گروه پالت",
    "project_add": "افزودن پروژه", "project_delete": "حذف پروژه",
    "project_edit": "ویرایش پروژه", "project_bom": "تغییر BOM",
    "project_reserve": "رزرو قطعات", "project_order_add": "سفارش تولید جدید",
    "project_order_edit": "ویرایش سفارش تولید",
    "project_order_cancel": "لغو سفارش تولید", "project_group": "گروه پروژه",
    "agg_order_add": "سفارش تجمیعی جدید", "agg_order_edit": "ویرایش سفارش تجمیعی",
    "agg_order_cancel": "لغو سفارش تجمیعی", "agg_order_delete": "حذف سفارش تجمیعی",
    "purchase_create": "سفارش خرید جدید", "purchase_edit": "ویرایش سفارش خرید",
    "purchase_receive": "دریافت خرید", "purchase_cancel": "لغو سفارش خرید",
    "purchase_close": "بستن سفارش خرید",
    "vendor_add": "افزودن تامین‌کننده", "vendor_edit": "ویرایش تامین‌کننده",
    "vendor_delete": "حذف تامین‌کننده", "vendor_merge": "ادغام تامین‌کننده",
    "vendor_sync": "همگام‌سازی تامین‌کنندگان",
    "category": "گروه‌بندی", "state_restore": "بازیابی پشتیبان",
    "log_import": "ورود تاریخچه", "bulk_image": "دانلود گروهی تصویر",
    "other": "سایر",
}

# action_type written by _inventory_audit_diff / direct endpoints -> kind
_KIND_BY_ACTION_TYPE = {
    "part_add": "part_add", "part_edit": "part_edit", "part_delete": "part_delete",
    "part_in": "part_in", "part_out": "part_out",
    "part_request": "part_request", "supply_request": "supply_request",
    "part_image_add": "part_image", "part_image_edit": "part_image",
    "part_image_delete": "part_image", "part_image": "part_image",
    "part_substitute_add": "part_substitute",
    "part_substitute_delete": "part_substitute",
    "part_substitute": "part_substitute",
    "stocktake_in": "stocktake_in", "stocktake_out": "stocktake_out",
    "stocktake": "stocktake",
    "pallet_add": "pallet_add", "pallet_edit": "pallet_edit",
    "pallet_delete": "pallet_delete",
    "palGroup_add": "pallet_group", "palGroup_edit": "pallet_group",
    "palGroup_delete": "pallet_group",
    "category_add": "category", "category_edit": "category",
    "category_delete": "category",
    "tre_add": "category", "tre_edit": "category", "tre_delete": "category",
    "project_add": "project_add", "project_delete": "project_delete",
    "project_edit": "project_edit", "project_bom": "project_bom",
    "project_reserve": "project_reserve",
    "project_order_add": "project_order_add",
    "project_order_edit": "project_order_edit",
    "project_order_cancel": "project_order_cancel",
    "prjGroup_add": "project_group", "prjGroup_edit": "project_group",
    "prjGroup_delete": "project_group", "project_group": "project_group",
    "agg_order_add": "agg_order_add", "agg_order_edit": "agg_order_edit",
    "agg_order_cancel": "agg_order_cancel", "agg_order_delete": "agg_order_delete",
    "purchase_create": "purchase_create", "purchase_edit": "purchase_edit",
    "purchase_receive": "purchase_receive", "purchase_cancel": "purchase_cancel",
    "purchase_close": "purchase_close",
    "vendor_add": "vendor_add", "vendor_edit": "vendor_edit",
    "vendor_delete": "vendor_delete", "vendor_merge": "vendor_merge",
    "vendor_sync": "vendor_sync",
    "state_restore": "state_restore", "log_import": "log_import",
    "bulk_image": "bulk_image",
}

# Old bulk rows were written without an entity type, so their label is the only
# trustworthy hint. Just the unambiguous ones are mapped; the rest stays
# "other" and is still reachable from «همه».
_LEGACY_LABEL_KINDS = (("افزودن گروهی", "part_add"), ("حذف گروهی", "part_delete"),
                       ("حذف گروه «", "category"))


def _log_kind(row: dict) -> str:
    """Kind of one warehouse log row (derived on read, never stored in payload).

    v3.8.14: purchase/vendor/supply/stocktake rows written before their own
    actionTypes existed are classified from their (unambiguous) details
    prefix, so old history lands under the right chip without rewriting it.
    """
    action_type = str(row.get("actionType") or "")
    details = str(row.get("details") or "")
    # Legacy purchase rows reused actionType 'part_request' (and receives
    # used action 'in'); their details prefix is the only honest signal.
    if action_type == "part_request" or (
            str(row.get("action") or "") == "in"
            and details.startswith(("تکمیل خرید", "دریافت جزئی خرید"))):
        if details.startswith(("تکمیل خرید", "دریافت جزئی خرید")):
            return "purchase_receive"
        if details.startswith("سفارش خرید ثبت شد"):
            return "purchase_create"
        if details.startswith("سفارش خرید ویرایش شد"):
            return "purchase_edit"
        if details.startswith(("سفارش خرید لغو شد",
                               "باقی‌ماندهٔ سفارش خرید لغو")):
            return "purchase_cancel"
        if details.startswith("بستن نهایی سفارش خرید"):
            return "purchase_close"
        if details.startswith(("درخواست تامین", "تایید سرپرست",
                               "تایید نهایی سرپرست", "رد سرپرست")):
            return "supply_request"
    kind = _KIND_BY_ACTION_TYPE.get(action_type)
    if kind:
        return kind
    entity = str(row.get("entityType") or "")
    action = str(row.get("action") or "")
    if entity == "parts" or (not entity and row.get("partId")):
        kind = "part_" + action
    elif entity == "pallets":
        kind = "pallet_" + action
    elif entity in ("palGroups", "palGroup"):
        kind = "pallet_group"
    elif entity == "prjGroups":
        kind = "project_group"
    elif entity == "tree":
        kind = "category"
    elif entity == "projects":
        kind = "project_" + action
    elif entity == "aggOrders":
        kind = "agg_order_" + action
    elif entity in ("vendors", "vendor", "pur"):
        kind = "vendor_" + action
    else:
        kind = ""
    if kind in LOG_KIND_CATEGORY:
        return kind
    label = str(row.get("partName") or "")
    for prefix, legacy_kind in _LEGACY_LABEL_KINDS:
        if label.startswith(prefix):
            return legacy_kind
    return "other"


def _log_event_status(row: dict) -> str:
    """completed | cancelled | rejected | reversed | '' for one row.

    New rows carry eventStatus explicitly. For old rows only unambiguous
    wording counts: a cancel/reject sentence marks the row, while a mere
    before-value in an edit never does (that was the false red line).
    """
    status = str(row.get("eventStatus") or "").strip()
    if status in ("completed", "cancelled", "rejected", "reversed"):
        return status
    kind = _log_kind(row)
    if kind in ("purchase_cancel", "project_order_cancel", "agg_order_cancel"):
        return "cancelled"
    details = str(row.get("details") or "")
    if "را رد کرد" in details or details.startswith("رد سرپرست"):
        return "rejected"
    if ("درخواست خود را لغو کرد" in details or "را لغو کرد" in details
            or "از لیست خرید لغو کرد" in details):
        return "cancelled"
    return ""


def _log_kind_matches(wanted: str, row: dict) -> bool:
    """Does one row belong to the chip the user picked?

    A category selects a whole family, a concrete kind selects one
    sub-chip, and `project:<id>` selects a single project's history.
    Unknown values behave like "all" instead of silently emptying the list.
    """
    kind = _log_kind(row)
    if wanted.startswith("project:"):
        return (kind.startswith("project_")
                and str(row.get("entityId") or "") == wanted.split(":", 1)[1])
    if wanted in LOG_CATEGORIES:
        return LOG_KIND_CATEGORY.get(kind, "other") == wanted
    if wanted in LOG_KIND_CATEGORY:
        return kind == wanted
    return True


# ==== Warehouse log storage (v3.7.0: indexed table, no retention cap) ====
# Rows used to live inside app_state.data["logs"], so every state save
# re-serialized the entire history and a 50k cap silently deleted old
# rows. They now live in warehouse_logs; the original row dict is kept
# verbatim in `payload`, extracted columns serve indexed queries.
# _LOG_CACHE/_log_snapshot names remain for old tests/tools that reset
# them; there is no in-memory snapshot any more.
_LOG_CACHE = {"version": None, "logs": [], "counts": {"all": 0}, "last_ts": "",
              "sources": [], "projects": [], "kinds": {}, "project_kinds": {}}
_LOG_CACHE_EMPTY = _LOG_CACHE
_LOG_CACHE_LOCK = threading.Lock()


def _warehouse_log_columns(row: dict) -> dict:
    """Extract indexed columns from one original log row dict."""
    qty = row.get("qty")
    try:
        qty_val = float(qty) if qty is not None and not isinstance(qty, bool) else None
        if qty_val is not None and not math.isfinite(qty_val):
            qty_val = None
    except (TypeError, ValueError):
        qty_val = None
    dt = _parse_log_dt_utc(row.get("ts"))
    return {
        "log_key": str(row.get("id")) if row.get("id") not in (None, "") else None,
        "ts": str(row.get("ts") or ""),
        "ts_utc": dt.replace(tzinfo=timezone.utc).timestamp() if dt else None,
        "action": str(row.get("action") or ""),
        "action_type": str(row.get("actionType") or ""),
        "kind": _log_kind(row),
        "entity_type": str(row.get("entityType") or ""),
        "entity_id": str(row.get("entityId") or ""),
        "part_id": str(row.get("partId") or ""),
        "part_name": str(row.get("partName") or ""),
        "qty": qty_val,
        "user": str(row.get("user") or ""),
        # v3.8.41: receive events carry the supplier under "supplier"
        # with source empty; the indexed column must carry it too.
        "source": str(row.get("source") or row.get("supplier") or ""),
        "project": str(row.get("project") or ""),
        "details": str(row.get("details") or ""),
        "note": str(row.get("note") or ""),
        "search_text": _log_haystack(row),
        "payload": json.dumps(row, ensure_ascii=False, allow_nan=False),
    }


def _insert_warehouse_logs(db: Session, rows, dedupe: bool = False) -> int:
    """Insert original log row dicts; returns how many were inserted.

    With dedupe=True, rows whose id already exists are skipped — a client
    retrying a save after a lost response must not double-append. Legacy
    migration/restore pass dedupe=False so duplicate-id history is kept
    exactly as it was.
    """
    clean = [r for r in (rows or []) if isinstance(r, dict)]
    if not clean:
        return 0
    if dedupe:
        keys = [str(r.get("id")) for r in clean if r.get("id") not in (None, "")]
        existing = {}
        for i in range(0, len(keys), 500):
            for k, payload in db.query(WarehouseLog.log_key,
                                       WarehouseLog.payload).filter(
                    WarehouseLog.log_key.in_(keys[i:i + 500])).all():
                existing.setdefault(k, payload)
        seen = {}
        kept = []
        for r in clean:
            key = str(r.get("id")) if r.get("id") not in (None, "") else None
            if key is not None and (key in existing or key in seen):
                prior = existing.get(key) or seen.get(key)
                try:
                    prior_row = json.loads(prior) if prior else None
                except (TypeError, ValueError):
                    prior_row = None
                # Stored rows may carry server enrichment; compare the
                # movement's core identity, not the whole payload.
                core = ("ts", "action", "partId", "qty", "delta")
                same = prior_row is not None and all(
                    prior_row.get(k) == r.get(k) for k in core)
                if same:
                    continue  # exact retry: already stored
                # Same id, different event: a real movement must never
                # vanish into an id collision — store it under a
                # fresh server id.
                r = dict(r)
                r["id"] = secrets.token_urlsafe(18)
                key = r["id"]
            if key is not None:
                seen[key] = json.dumps(r, ensure_ascii=False, default=str)
            kept.append(r)
        clean = kept
    for r in clean:
        db.add(WarehouseLog(**_warehouse_log_columns(r)))
    db.info["warehouse_logs_dirty"] = True
    db.flush()
    return len(clean)


def _replace_warehouse_logs(db: Session, rows) -> int:
    """Replace the whole warehouse log (backup restore, admin-only)."""
    db.query(WarehouseLog).delete(synchronize_session=False)
    db.info["warehouse_logs_dirty"] = True
    db.flush()
    return _insert_warehouse_logs(db, rows, dedupe=False)


def _warehouse_log_payloads(db: Session) -> list:
    """Every log row dict, oldest first — the backup-file shape."""
    out = []
    q = db.query(WarehouseLog.payload).order_by(WarehouseLog.id.asc())
    for (raw,) in q.yield_per(1000):
        try:
            row = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


# v3.8.15: _log_counts ran four full-history GROUP BYs on every
# /api/logs and /api/logs/meta call (2.7 s at 1.05M rows in the
# capacity proof). Counts only change when warehouse logs are
# written, so cache them keyed by a write version that increments on
# commit of any session that inserted/replaced logs (see
# _insert_warehouse_logs) plus the current max log id as a cheap
# probe against writes that bypass this process. A reader that
# computes while a writer commits does not store its result.
_LOG_COUNTS_LOCK = threading.Lock()
_LOG_COUNTS_VERSION = 0
_LOG_COUNTS_CACHE = None  # (version, max_id, counts, kinds, project_kinds, last_ts)


def _invalidate_log_counts():
    global _LOG_COUNTS_VERSION, _LOG_COUNTS_CACHE
    with _LOG_COUNTS_LOCK:
        _LOG_COUNTS_VERSION += 1
        _LOG_COUNTS_CACHE = None


@event.listens_for(Session, "after_commit")
def _log_counts_after_commit(session):
    if session.info.pop("warehouse_logs_dirty", False):
        _invalidate_log_counts()


@event.listens_for(Session, "after_rollback")
def _log_counts_after_rollback(session):
    session.info.pop("warehouse_logs_dirty", None)


def _log_counts(db: Session):
    """(counts by action incl. "all", kinds, project_kinds, last_ts)."""
    global _LOG_COUNTS_CACHE
    max_id = db.query(func.max(WarehouseLog.id)).scalar() or 0
    with _LOG_COUNTS_LOCK:
        version = _LOG_COUNTS_VERSION
        cached = _LOG_COUNTS_CACHE
    if cached and cached[0] == version and cached[1] == max_id:
        return cached[2], cached[3], cached[4], cached[5]
    counts = {"all": db.query(func.count(WarehouseLog.id)).scalar() or 0}
    for action, n in (db.query(WarehouseLog.action, func.count(WarehouseLog.id))
                      .group_by(WarehouseLog.action).all()):
        if action:
            counts[action] = n
    kinds = {k: n for k, n in
             db.query(WarehouseLog.kind, func.count(WarehouseLog.id))
             .group_by(WarehouseLog.kind).all()}
    project_kinds = {}
    for entity_id, n in (db.query(WarehouseLog.entity_id, func.count(WarehouseLog.id))
                         .filter(WarehouseLog.kind.like(r"project\_%", escape="\\"),
                                 WarehouseLog.entity_id != "")
                         .group_by(WarehouseLog.entity_id).all()):
        project_kinds[str(entity_id)] = n
    last_ts = db.query(func.max(WarehouseLog.ts)).scalar() or ""
    with _LOG_COUNTS_LOCK:
        if _LOG_COUNTS_VERSION == version:
            _LOG_COUNTS_CACHE = (version, max_id, counts, kinds,
                                 project_kinds, last_ts)
    return counts, kinds, project_kinds, last_ts

def _local_logs(db: Session) -> list:
    return _warehouse_log_payloads(db)


# Search normalization mirrors the frontend (searchNorm) so the same query
# returns the same rows no matter which side filters them.
_SEARCH_DIGIT_MAP = {
    "0": "0", "1": "1", "2": "2", "3": "3", "4": "4",
    "5": "5", "6": "6", "7": "7", "8": "8", "9": "9",
    "0": "0", "1": "1", "2": "2", "3": "3", "4": "4",
    "5": "5", "6": "6", "7": "7", "8": "8", "9": "9",
}
_SEARCH_LETTER_MAP = {
    "ي": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "أ": "ا",
    "إ": "ا", "آ": "ا", "ؤ": "و", "ئ": "ی", "ٱ": "ا",
}
_SEARCH_FIELDS = {
    "name": "name", "نام": "name",
    "code": "stockCode", "stockcode": "stockCode", "stock": "stockCode",
    "کد": "stockCode",
    "value": "value", "مقدار": "value",
    "src": "source", "source": "source", "supplier": "source",
    "فروشگاه": "source", "تامین": "source", "تأمین": "source",
    "unit": "unit", "واحد": "unit",
    "note": "note", "یادداشت": "note",
    "cat": "category", "category": "category", "دسته": "category", "گروه": "category",
    "pallet": "pallet", "پالت": "pallet",
    "qty": "qty", "تعداد": "qty",
    "avail": "avail", "available": "avail", "موجودی": "avail",
    "قابل‌دسترس": "avail",
    "price": "price", "قیمت": "price",
    "low": "lowMin", "lowmin": "lowMin", "حد": "lowMin",
    "date": "buyDate", "buydate": "buyDate", "تاریخ": "buyDate",
    "attr": "attr", "attrs": "attr", "ویژگی": "attr",
    "id": "id",
}
_SEARCH_NUM_FIELDS = {"qty", "avail", "price", "lowMin"}
_LOG_ACTION_LABELS = {"in": "ورود", "out": "خروج", "add": "ثبت اولیه",
                      "edit": "ویرایش", "delete": "حذف"}
_LOG_SORT_KEYS = {"ts", "user", "action", "partName", "qty", "detail", "note"}


def _search_norm_char(ch: str, keep_len: bool = False) -> str:
    mapped = _SEARCH_DIGIT_MAP.get(ch)
    if mapped is not None:
        return mapped
    mapped = _SEARCH_LETTER_MAP.get(ch)
    if mapped is not None:
        return mapped
    code = ord(ch)
    if 0x200B <= code <= 0x200F:
        return " " if keep_len else ""
    if code == 0x0640:
        return " " if keep_len else ""
    if 0x064B <= code <= 0x065F:
        return " " if keep_len else ""
    if 0x06D6 <= code <= 0x06ED:
        return " " if keep_len else ""
    low = ch.lower()
    return low if len(low) == len(ch) else ch


def _search_norm(value) -> str:
    text = "" if value is None else str(value)
    out = "".join(_search_norm_char(ch) for ch in text)
    return " ".join(out.split())


def _parse_log_token(raw: str):
    token = raw
    neg = False
    if len(token) > 1 and token.startswith("-"):
        neg = True
        token = token[1:]
    field = None
    value = token
    m = re.match(r"^([^:\s]+):([\s\S]*)$", token)
    if m:
        key = _SEARCH_FIELDS.get(_search_norm(m.group(1)))
        if key:
            field = key
            value = m.group(2)
    if field is None:
        om = re.match(r"^([^<>=:\s]+)\s*(>=|<=|>|<|=)\s*(\S+)$", token)
        if om:
            key = _SEARCH_FIELDS.get(_search_norm(om.group(1)))
            if key:
                field = key
                value = om.group(2) + om.group(3)
    # Numeric/date comparisons are parts-only; the log search ignores them.
    if field in _SEARCH_NUM_FIELDS:
        return None
    if field == "buyDate" and re.match(
            r"^(>=|<=|>|<|=)\s*(\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2})$", value):
        return None
    norm = _search_norm(value)
    return (neg, norm) if norm else None


def _log_query_tokens(query) -> list:
    raw = "" if query is None else str(query)
    tokens = []
    for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', raw):
        token = _parse_log_token(quoted if quoted else plain)
        if token:
            tokens.append(token)
    return tokens


def _log_haystack(row: dict) -> str:
    fields = (row.get("ts"), row.get("action"), row.get("actionType"),
              _LOG_KIND_LABELS.get(_log_kind(row), ""),
              row.get("partName"), row.get("stockCode"), row.get("qty"),
              row.get("qtyBefore"), row.get("qtyAfter"), row.get("delta"),
              row.get("source"), row.get("supplier"), row.get("project"),
              row.get("note"), row.get("user"), row.get("details"),
              row.get("changes"), row.get("eventStatus"),
              row.get("purchaseOrderCode"), row.get("purchaseLink"),
              row.get("buyDate"),
              row.get("exitDate"))
    parts = []
    for value in fields:
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            parts.append(json.dumps(value, ensure_ascii=False))
        else:
            parts.append(str(value))
    return _search_norm(" \u0001 ".join(parts))


def _log_haystack_cached(snapshot: dict, row: dict) -> str:
    """Search text for one row, built once per state version.

    A search still visits every row, but the normalization (and the JSON dump
    of nested values) was the expensive part, so reusing it keeps typing in
    the search box responsive with 50k rows.
    """
    key = id(row)
    cached = snapshot["haystacks"].get(key)
    if cached is None:
        cached = _log_haystack(row)
        with snapshot["hay_lock"]:
            snapshot["haystacks"][key] = cached
    return cached


def _log_matches(tokens, haystack: str) -> bool:
    for neg, value in tokens:
        hit = value in haystack
        if neg == hit:
            return False
    return True

_FA_DIGIT_CHARS = "۰۱۲۳۴۵۶۷۸۹"
_EN_DIGIT_CHARS = "0123456789"

def _to_fa_digits(s: str) -> str:
    """Latin digits -> Persian digits, so «12» also finds «12» in the audit text."""
    return "".join(_FA_DIGIT_CHARS[int(c)] if c in _EN_DIGIT_CHARS else c for c in str(s))

def _like_escape(s: str) -> str:
    """Escape LIKE wildcards in a user token so they match literally."""
    return str(s).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

def _history_query_tokens(query) -> list:
    """(negated, normalized) tokens for the user-activity search.

    Plain substring search (quoted phrases and -negation supported), the same
    shape as the warehouse-log search but without its field:/comparison
    syntax — the audit trail has no part fields to filter on.
    """
    raw = "" if query is None else str(query)
    tokens = []
    for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', raw):
        token = quoted if quoted else plain
        neg = False
        if len(token) > 1 and token.startswith("-"):
            neg = True
            token = token[1:]
        norm = _search_norm(token)
        if norm:
            tokens.append((neg, norm))
    return tokens

def _history_search_condition(tokens):
    """SQLAlchemy condition: every token must match (AND), negated ones must not.

    A token matches a row when it appears (in Latin or Persian digits) in the
    user, the action code, the details text, or the timestamp.
    """
    conds = []
    for neg, value in tokens:
        variants = {value, _to_fa_digits(value)}
        per_col = []
        for col in (Log.user, Log.action_type, Log.details):
            for v in variants:
                per_col.append(func.coalesce(col, "").ilike("%" + _like_escape(v) + "%", escape="\\"))
        for v in variants:
            per_col.append(func.coalesce(func.strftime("%Y-%m-%d %H:%M:%S", Log.timestamp), "").like(
                "%" + _like_escape(v) + "%", escape="\\"))
        hit = or_(*per_col)
        conds.append(not_(hit) if neg else hit)
    return and_(*conds) if conds else None


_LOG_TECHNICAL_SEGMENTS = ("mouser:", "lastStocktakeAt:", "partsSnapshot:",
                           "createdAt:", "updatedAt:")


def _log_change_text(change) -> str:
    """One structured change as readable Persian (no false strikethrough
    semantics in text form: additions/deletions say so in words)."""
    if not isinstance(change, dict):
        return ""
    label = str(change.get("label") or "").strip()
    before = change.get("before")
    after = change.get("after")
    b = "" if before is None else str(before).strip()
    a = "" if after is None else str(after).strip()
    if b in ("—", "-"):
        b = ""
    if a in ("—", "-"):
        a = ""
    if not label or (not b and not a) or b == a:
        return ""
    if not b:
        return f"{label}: {a}"
    if not a:
        return f"{label}: {b} (حذف شد)"
    return f"{label}: {b} ← {a}"


def _log_detail_text(row: dict) -> str:
    """Readable detail sentence for Excel/tooltips.

    Structured `changes` (v3.8.14+) are rendered from the data itself.
    Legacy free text is cleaned, never reinterpreted aggressively:
    technical cache segments and identity lines already shown in their
    own columns are dropped, narrative sentences stay whole.
    """
    parts = []
    seen = set()

    def add(text):
        text = str(text or "").strip()
        if text and text not in seen:
            seen.add(text)
            parts.append(text)

    name = str(row.get("partName") or "").strip()
    raw = str(row.get("details") or "")
    for line in raw.replace("\r\n", "\n").split("\n"):
        for seg in line.split("؛"):
            seg = seg.strip()
            if not seg:
                continue
            if seg.startswith(_LOG_TECHNICAL_SEGMENTS):
                if seg.startswith("mouser:"):
                    add("اطلاعات فنی Mouser به‌روزرسانی شد")
                continue
            if seg.startswith("کد انبار:"):
                continue  # own column
            m = re.match(r"^(قطعه|پروژه|پالت|گروه پالت|گروه|دسته):\s*(.+)$", seg)
            if m and name and m.group(2).strip() == name:
                continue  # identity already in the item column
            if re.match(r"^گروه:\s*[0-9a-z]{10,16}\s*←\s*[0-9a-z]{10,16}$", seg):
                add("گروه تغییر کرد")
                continue
            if re.match(r"^گروه:\s*—\s*←\s*[0-9a-z]{10,16}$", seg):
                add("به گروه اضافه شد")
                continue
            add(seg)
    for change in row.get("changes") or []:
        add(_log_change_text(change))
    # Context fields that live outside details text.
    joined = " ".join(parts)
    for label, key in (("منبع", "source"), ("تامین‌کننده", "supplier"),
                       ("پروژه", "project"),
                       ("کد سفارش خرید", "purchaseOrderCode"),
                       ("لینک خرید", "purchaseLink")):
        value = str(row.get(key) or "").strip()
        if value and value not in joined:
            add(f"{label}: {value}")
            joined += " " + value
    for label, key in (("تاریخ خرید", "buyDate"), ("تاریخ خروج", "exitDate")):
        iso = _parts_export_normalize_date(row.get(key))
        if iso:
            y, m, d = (int(x) for x in iso.split("-"))
            add(f"{label}: {_parts_export_jalali(y, m, d)}")
    return "\n".join(parts)


def _log_stock_code(row: dict) -> str:
    code = str(row.get("stockCode") or "").strip()
    if code:
        return code
    m = re.search(r"کد انبار:\s*([^؛\n—]+)", str(row.get("details") or ""))
    return m.group(1).strip() if m else ""


def _redact_log_row(row: dict) -> dict:
    """Strip admin-only amount/purchase-link data from a log row.

    v3.8.42: part history gates price/link to admins, but /api/logs
    served the raw payload to any signed-in user — purchaseLink,
    price and the price/link segments inside details/changes leaked.
    Supplier, order code, qty and dates stay visible (part history
    shows those to everyone)."""
    out = dict(row)
    for _k in list(out):
        _lk = str(_k).lower()
        if "link" in _lk or _lk in ("price", "amount", "totalprice"):
            out.pop(_k, None)
    details = str(out.get("details") or "")
    if details:
        kept = [seg for seg in details.replace("\r\n", "\n").split("\n")
                if not any(k in seg for k in
                           ("لینک خرید", "لینک پیشنهادی", "قیمت کل ردیف:",
                            "مبلغ:", "قیمت واحد:"))]
        # Purchase-create details are one « — »-joined line.
        cleaned = []
        for line in kept:
            parts = [seg for seg in line.split(" — ")
                     if not any(k in seg for k in
                                ("لینک خرید", "لینک پیشنهادی",
                                 "قیمت کل ردیف:", "مبلغ:", "قیمت واحد:"))]
            cleaned.append(" — ".join(parts))
        out["details"] = "\n".join(cleaned)
    changes = out.get("changes")
    if isinstance(changes, list):
        out["changes"] = [c for c in changes if not (
            isinstance(c, dict)
            and any(k in str(c.get("label") or "")
                    for k in ("قیمت", "لینک خرید")))]
    return out


def _log_public_row(row: dict, is_admin=True) -> dict:
    """One /api/logs row: payload + derived kind/status/stock code."""
    out = dict(row) if is_admin else _redact_log_row(row)
    out["kind"] = _log_kind(row)
    out["eventStatus"] = _log_event_status(row)
    if not out.get("stockCode"):
        code = _log_stock_code(row)
        if code:
            out["stockCode"] = code
    return out


def _log_sort_value(row: dict, key: str):
    if key == "qty":
        try:
            return float(row.get("qty"))
        except (TypeError, ValueError):
            return None
    if key == "action":
        return _LOG_KIND_LABELS.get(_log_kind(row), str(row.get("action") or ""))
    if key == "detail":
        return _log_detail_text(row)
    if key in ("ts", "user", "partName", "note"):
        return str(row.get(key) or "")
    return None


def _sort_logs(rows: list, key: str, descending: bool) -> list:
    """Sort like the log grid: empty values always sink to the bottom."""
    if key not in _LOG_SORT_KEYS:
        key = "ts"
    filled, empty = [], []
    for row in rows:
        value = _log_sort_value(row, key)
        (empty if value is None or value == "" else filled).append((value, row))
    filled.sort(key=lambda pair: pair[0], reverse=descending)
    ordered = [row for _value, row in filled]
    ordered.extend(row for _value, row in empty)
    return ordered


def _log_order(query, sort: str, descending: bool):
    """SQL ordering for the events grid (v3.8.14: detail/note included).

    Every sortable column is an extracted column now, so a page never
    loads the whole filtered set into Python just to sort it. Empty
    values sink last in both directions, like the old in-Python sort.
    """
    if not sort or sort not in _LOG_SORT_KEYS or (sort == "ts" and descending):
        return query.order_by(WarehouseLog.id.desc())
    col = {"ts": WarehouseLog.ts, "user": WarehouseLog.user,
           "partName": WarehouseLog.part_name, "qty": WarehouseLog.qty,
           "detail": WarehouseLog.details,
           "note": WarehouseLog.note}.get(sort)
    if sort == "action":
        # The grid sorts by the Persian kind label, not the code.
        col = case(*[(WarehouseLog.kind == code, label)
                     for code, label in _LOG_KIND_LABELS.items()],
                   else_=WarehouseLog.kind)
    empty = func.coalesce(func.cast(col, String), "") == ""
    return query.order_by(empty.asc(),
                          col.desc() if descending else col.asc(),
                          WarehouseLog.id.desc())


# One /api/logs page never dumps more than this many rows, even when the
# caller asks for "all" (per_page=0). A full export is still possible,
# but only with an explicit export=1 flag (CSV export / backups);
# without it, per_page=0 is just the capped first page. Storage itself
# is uncapped (v3.7.0 warehouse_logs table).
LOGS_PAGE_MAX = 1000


def _log_query(db: Session, action="", kind="", q="", part_id="", part_name=""):
    """Filtered warehouse_logs query (indexed columns + search_text)."""
    query = db.query(WarehouseLog)
    if part_id or part_name:
        conds = []
        if part_id:
            conds.append(WarehouseLog.part_id == part_id)
        if part_name:
            conds.append(and_(WarehouseLog.part_id == "",
                              WarehouseLog.part_name == part_name))
        query = query.filter(or_(*conds))
    if action and action != "all":
        query = query.filter(WarehouseLog.action == action)
    wanted = (kind or "").strip()
    if wanted and wanted != "all":
        if wanted.startswith("project:"):
            query = query.filter(
                WarehouseLog.kind.like(r"project\_%", escape="\\"),
                WarehouseLog.entity_id == wanted.split(":", 1)[1])
        elif wanted in LOG_CATEGORIES:
            kinds = [k for k, cat in LOG_KIND_CATEGORY.items() if cat == wanted]
            query = query.filter(WarehouseLog.kind.in_(kinds))
        elif wanted in LOG_KIND_CATEGORY:
            query = query.filter(WarehouseLog.kind == wanted)
        # Unknown kind values behave like "all" (never silently empty).
    for neg, value in _log_query_tokens(q):
        hit = WarehouseLog.search_text.like(
            "%" + _like_escape(value) + "%", escape="\\")
        query = query.filter(not_(hit) if neg else hit)
    return query


@app.get("/api/logs")
def get_logs(page: int = 1, per_page: int = 50, action: str = "", kind: str = "",
             q: str = "", sort: str = "ts", dir: str = "desc",
             part_id: str = "", part_name: str = "", export: str = "",
             db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    """One page of the warehouse log (newest first), filtered in SQL.

    `per_page=0` returns every matching row ONLY with export=1 (CSV
    export / backups). Without the flag it is capped to LOGS_PAGE_MAX.
    """
    counts, _kinds, _pk, last_ts = _log_counts(db)
    query = _log_query(db, action=action, kind=kind, q=q,
                       part_id=part_id, part_name=part_name)
    total = query.count()
    want_export = str(export or "").strip().lower() in ("1", "true", "yes")
    per_page = int(per_page)
    if per_page < 0:
        per_page = 50
    show_all = per_page == 0 and want_export
    if per_page == 0:
        per_page = LOGS_PAGE_MAX
    per_page = min(per_page, LOGS_PAGE_MAX)

    descending = dir != "asc"
    query = _log_order(query, sort, descending)
    if show_all:
        page_no, pages = 1, 1
        records = query.yield_per(1000)
        page_rows = [json.loads(r.payload) for r in records]
    else:
        pages = max(1, (total + per_page - 1) // per_page)
        page_no = min(max(1, int(page)), pages)
        records = (query.offset((page_no - 1) * per_page)
                   .limit(per_page).all())
        page_rows = [json.loads(r.payload) for r in records]
    return {
        "rows": [_log_public_row(row, is_admin=user.is_admin) for row in page_rows],
        "page": page_no, "pages": pages, "per_page": 0 if show_all else per_page,
        "total": total, "all": show_all or (page_no == 1 and len(page_rows) == total),
        "counts": counts, "last_ts": last_ts,
    }


@app.get("/api/logs/meta")
def get_logs_meta(db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    """Tiny summary used by the landing cards, the sidebar and autocomplete."""
    counts, kinds, project_kinds, last_ts = _log_counts(db)

    def pool(column):
        rows = (db.query(column, func.count(WarehouseLog.id))
                .filter(column != "")
                .group_by(column)
                .order_by(func.count(WarehouseLog.id).desc(), column.asc())
                .limit(200).all())
        return [str(name).strip() for name, _n in rows if str(name).strip()]

    return {
        "total": counts["all"], "last_ts": last_ts,
        "counts": counts, "sources": pool(WarehouseLog.source),
        "projects": pool(WarehouseLog.project),
        "kinds": kinds, "project_kinds": project_kinds,
    }


_LOG_EXPORT_HEADERS = ("ردیف", "زمان (شمسی)", "عملیات", "مورد", "کد انبار",
                       "تعداد", "تغییر موجودی", "موجودی قبل", "موجودی بعد",
                       "جزئیات", "یادداشت", "منبع / تامین‌کننده", "پروژه",
                       "کد سفارش خرید", "کاربر", "وضعیت")
_LOG_STATUS_FA = {"completed": "تکمیل شده", "cancelled": "لغو شده",
                  "rejected": "رد شده", "reversed": "برگشت خورده"}


def _log_export_time(ts, tz_offset_minutes: int) -> str:
    """Jalali date-time as the browser shows it (Latin digits, v3.6.0)."""
    dt = _parse_log_dt_utc(ts)
    if dt is None:
        return str(ts or "")
    local = dt + timedelta(minutes=tz_offset_minutes)
    return (_parts_export_jalali(local.year, local.month, local.day)
            + " - " + f"{local.hour:02d}:{local.minute:02d}")


def _log_export_row(index: int, row: dict, tz_offset_minutes: int) -> list:
    kind = _log_kind(row)
    status = _log_event_status(row)

    def num(key):
        value = row.get(key)
        try:
            return float(value) if value is not None and not isinstance(value, bool) else None
        except (TypeError, ValueError):
            return None

    return [index, _log_export_time(row.get("ts"), tz_offset_minutes),
            _LOG_KIND_LABELS.get(kind, str(row.get("action") or "")),
            str(row.get("partName") or ""), _log_stock_code(row),
            num("qty"), num("delta"), num("qtyBefore"), num("qtyAfter"),
            _log_detail_text(row), str(row.get("note") or ""),
            str(row.get("supplier") or row.get("source") or ""),
            str(row.get("project") or ""),
            str(row.get("purchaseOrderCode") or ""),
            str(row.get("user") or ""), _LOG_STATUS_FA.get(status, "")]


@app.get("/api/logs/export.xlsx")
def export_warehouse_logs(kind: str = "", q: str = "", sort: str = "ts",
                          dir: str = "desc", tz_offset: int = 0,
                          db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session)):
    """Real .xlsx of the CURRENT events view (same kind + search + sort).

    v3.8.14: the old export was a CSV that silently ignored the active
    search text. This streams a write-only workbook row by row, so a
    15-year history exports without holding it in memory. Cancelled /
    rejected rows keep their وضعیت column and a struck item name.
    """
    if _openpyxl is None:
        raise HTTPException(status_code=503, detail=_PARTS_EXPORT_MISSING_OPENPYXL)
    tz_offset = max(-720, min(840, int(tz_offset or 0)))
    query = _log_query(db, kind=kind, q=q)
    total = query.count()
    query = _log_order(query, sort, dir != "asc")
    from openpyxl.styles import Alignment as _XLAlign
    from openpyxl.styles import Font as _XLFont2
    from openpyxl.styles import PatternFill as _XLFill
    wb = _openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("رویدادهای انبار")
    ws.sheet_view.rightToLeft = True
    widths = (8, 18, 20, 34, 16, 10, 13, 12, 12, 64, 30, 22, 24, 18, 14, 13)
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[_xl_col_letter(i)].width = width
    title_font = _XLFont2(name="Calibri", size=14, bold=True)
    head_font = _XLFont2(name="Calibri", size=11, bold=True, color="FFFFFF")
    head_fill = _XLFill("solid", fgColor="2F5597")
    center = _XLAlign(horizontal="center", vertical="center", wrap_text=True)
    wrap = _XLAlign(vertical="center", wrap_text=True)
    now_local = server_now() + timedelta(minutes=tz_offset)
    from openpyxl.cell import WriteOnlyCell as _WOC

    def styled(value, font=None, fill=None, alignment=None):
        cell = _WOC(ws, value=value)
        if font is not None:
            cell.font = font
        if fill is not None:
            cell.fill = fill
        if alignment is not None:
            cell.alignment = alignment
        return cell

    ws.append([styled("رویدادهای انبار", font=title_font)])
    ws.append(["تاریخ خروجی: " + _parts_export_jalali(
        now_local.year, now_local.month, now_local.day)
        + f" - {now_local.hour:02d}:{now_local.minute:02d}",
        "تعداد رکورد: " + str(total),
        ("جستجو: " + q) if q else "بدون جستجو"])
    ws.append([styled(h, font=head_font, fill=head_fill, alignment=center)
               for h in _LOG_EXPORT_HEADERS])
    ws.auto_filter.ref = "A3:%s3" % _xl_col_letter(len(_LOG_EXPORT_HEADERS))
    strike_font = _XLFont2(name="Calibri", size=11, strike=True, color="C00000")
    index = 0
    for record in query.yield_per(1000):
        try:
            row = json.loads(record.payload)
        except (TypeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        index += 1
        if not user.is_admin:
            row = _redact_log_row(row)
        values = _log_export_row(index, row, tz_offset)
        if _log_event_status(row) in ("cancelled", "rejected", "reversed"):
            cells = []
            for col, value in enumerate(values):
                cell = _WOC(ws, value=value)
                if col in (3, 5):
                    cell.font = strike_font
                cell.alignment = wrap if col in (9, 10) else center
                cells.append(cell)
            ws.append(cells)
        else:
            ws.append(values)
    buf = io.BytesIO()
    wb.save(buf)
    stamp = now_local.strftime("%Y%m%d-%H%M")
    return Response(
        content=buf.getvalue(),
        media_type=("application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"),
        headers={"Content-Disposition":
                 'attachment; filename="warehouse-events-%s.xlsx"' % stamp,
                 "X-Log-Exported": str(index)})


@app.get("/api/logs/activity")
def get_logs_activity(db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_session)):
    """Last warehouse-usage timestamp per part (idle-parts view).

    One indexed GROUP BY instead of downloading log rows: a part is
    "used" by in/out/add events, by edits that changed quantity, and by
    any other action except delete (same predicate the Excel idle
    columns use).
    """
    # v3.8.15: the old single predicate
    #   action != 'delete' AND (action IN ('in','out','add')
    #                           OR action != 'edit' OR search LIKE ...)
    # is logically just
    #   action != 'delete' AND (action != 'edit' OR search LIKE ...)
    # but the OR over search_text forced a full scan with a LIKE on
    # every row (2.0 s at 1.05M rows in the capacity proof). Split
    # it: non-edit usage is served by ix_wlogs_part_action_tsutc, and
    # the edit-with-qty branch scans only edit rows.
    out = {}
    for pid, ts in (db.query(WarehouseLog.part_id,
                             func.max(WarehouseLog.ts_utc))
                    .filter(WarehouseLog.part_id != "",
                            WarehouseLog.action != "delete",
                            WarehouseLog.action != "edit")
                    .group_by(WarehouseLog.part_id).all()):
        if pid and ts:
            out[str(pid)] = ts
    for pid, ts in (db.query(WarehouseLog.part_id,
                             func.max(WarehouseLog.ts_utc))
                    .filter(WarehouseLog.part_id != "",
                            WarehouseLog.action == "edit",
                            WarehouseLog.search_text.like("%تعداد:%"))
                    .group_by(WarehouseLog.part_id).all()):
        if pid and ts and ts > out.get(str(pid), ""):
            out[str(pid)] = ts
    return {"activity": out}


@app.post("/api/logs/import")
def import_warehouse_logs(payload: dict, db: Session = Depends(get_db),
                          admin: AuthUser = Depends(require_admin),
                          x_edit_token: Optional[str] = Header(None)):
    """Chunked warehouse-log import for very large backup restores.

    mode=replace clears the table on the first chunk (chunk=0) and
    appends the rest; mode=append only appends. Admin + edit lock, like
    the restore it serves. Each chunk is one transaction.
    """
    require_clock_ok(db)
    body = payload or {}
    rows = body.get("rows")
    if not isinstance(rows, list) or len(rows) > 10000:
        raise HTTPException(status_code=400, detail="ردیف‌های لاگ نامعتبر است")
    if any(not isinstance(r, dict) for r in rows):
        raise HTTPException(status_code=400, detail="ردیف‌های لاگ نامعتبر است")
    mode = str(body.get("mode") or "append")
    chunk = int(body.get("chunk") or 0)
    db.execute(text("BEGIN IMMEDIATE"))
    owned_lock(db, "edit", admin.username, x_edit_token)
    _check_no_maintenance(db, admin.username, x_edit_token)
    if mode == "replace" and chunk == 0:
        inserted = _replace_warehouse_logs(db, rows)
    else:
        inserted = _insert_warehouse_logs(db, rows, dedupe=False)
    # The import itself is warehouse activity; the caller marks the last
    # chunk final=true so a chunked restore records exactly one event.
    if body.get("final"):
        _insert_warehouse_logs(db, [{
            "id": secrets.token_urlsafe(18),
            "ts": server_now().isoformat() + "Z", "user": admin.username,
            "action": "restore", "actionType": "log_import",
            "entityType": None, "entityId": None, "partId": None,
            "partName": "ورود تاریخچه",
            "details": ("تاریخچهٔ رویدادهای انبار از فایل پشتیبان وارد شد"
                        + (" (جایگزینی کامل)" if mode == "replace" else " (افزودن)")),
            "note": "", "qty": None, "eventStatus": "completed"}])
    total = db.query(func.count(WarehouseLog.id)).scalar() or 0
    db.commit()
    return {"ok": True, "inserted": inserted, "total": total}


_AUDIT_FIELD_LABELS = {
    "name": "نام", "groupId": "گروه", "parentId": "والد", "note": "یادداشت",
    "qty": "تعداد", "locationId": "گروه", "palletId": "پالت", "value": "مقدار",
    "unit": "واحد", "stockCode": "کد انبار", "price": "قیمت",
    "buyDate": "تاریخ خرید", "lowMin": "حد هشدار",
    "description": "توضیحات", "source": "تأمین‌کننده",
    "projectRef": "پروژه مرتبط", "imgLink": "لینک LCSC",
    "imgLink2": "لینک Mouser", "code": "کد", "status": "وضعیت",
    "customer": "مشتری", "date": "تاریخ", "prodCode": "کد تولید",
    "purpose": "کاربرد", "manual": "قطعه دستی", "kind": "نوع ردیف",
    "singlePart": "تک‌قطعه", "pbsParent": "والد PBS",
    "serials": "سریال نامبر بردها", "retiredSerials": "سریال‌های بازنشسته",
}
# Technical/cache fields are not warehouse activity: a Mouser price refresh
# or a stocktake timestamp must not fabricate a part-edit event (and its
# truncated JSON must never be struck through in the list).
_AUDIT_IGNORE_FIELDS = {"id", "attrs", "createdAt", "updatedAt", "mouser",
                        "lastStocktakeAt", "partsSnapshot", "logs",
                        "projectId"}

_AUDIT_STATUS_LABELS = {"wait": "در انتظار", "done": "تکمیل شده", "canc": "لغو شده",
                        "active": "فعال", "pending": "معلق"}

_AUDIT_VALUE_MAX = 80


def _audit_disp(value):
    """Format one audit value for the UI.

    Containers used to fall through to the f-string and printed a raw Python
    repr (e.g. a batch's partsSnapshot) inside the details column. They are
    rendered as compact JSON and trimmed instead.
    """
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dict, list)):
        if not value:
            return "—"
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            text = str(value)
        return text if len(text) <= _AUDIT_VALUE_MAX else text[:_AUDIT_VALUE_MAX] + "…"
    return value

def _audit_ref_name(payload, field, ident, entity_key=""):
    """Resolve an id field to the entity name so the audit line is readable."""
    if ident is None or ident == "":
        return "—"
    if field == "groupId":
        # v3.8.14: a project's group lives in prjGroups, a pallet's in
        # palGroups — resolving both against palGroups printed raw ids.
        ref = "prjGroups" if entity_key == "projects" else "palGroups"
    elif field == "parentId":
        ref = {"palGroups": "palGroups", "prjGroups": "prjGroups"}.get(
            entity_key, "tree")
    elif field == "locationId":
        ref = "tree"
    elif field == "palletId":
        ref = "pallets"
    elif field == "projectRef":
        # Stored as 'prj:<id>'; the client shows the project name, and
        # the raw id here duplicated the change chip (v3.8.42).
        if isinstance(ident, str) and ident.startswith("prj:"):
            ident = ident[4:]
        ref = "projects"
    else:
        return ident
    for item in payload.get(ref, []) or []:
        if isinstance(item, dict) and str(item.get("id")) == str(ident):
            return item.get("name") or ident
    return ident


def _audit_equal(a, b) -> bool:
    """Semantic equality for audit diffs: None/"" and 1/1.0 are not changes."""
    if a in (None, "") and b in (None, ""):
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        try:
            return json.dumps(a, sort_keys=True, ensure_ascii=False) == \
                json.dumps(b, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            return a == b
    return a == b


def _audit_change(label, before, after):
    """Structured change dict, or None when display values are identical."""
    b, a = _audit_disp(before), _audit_disp(after)
    if str(b) == str(a):
        return None
    return {"label": label,
            "before": "" if b == "—" else str(b),
            "after": "" if a == "—" else str(a)}


def _audit_part_name(payload, ident):
    """Resolve a part id to its name; ids alone are unreadable in a history line."""
    if ident in (None, ""):
        return "—"
    for part in payload.get("parts", []) or []:
        if isinstance(part, dict) and str(part.get("id")) == str(ident):
            return part.get("name") or ident
    return ident

def _audit_entity_summary(payload, key, item):
    """Meaningful snapshot lines for an add/delete event."""
    lines = []
    if key == "parts":
        if item.get("stockCode"):
            lines.append("کد انبار: " + str(item["stockCode"]))
        qty = item.get("qty")
        if qty is not None:
            lines.append("موجودی: " + _fmt_qty(qty)
                         + ((" " + str(item["unit"])) if item.get("unit") else ""))
        for field, label in (("locationId", "گروه"), ("palletId", "پالت"),
                             ("source", "تأمین‌کننده"), ("value", "مقدار")):
            value = item.get(field)
            if value:
                shown = (_audit_ref_name(payload, field, value, key)
                         if field in ("locationId", "palletId") else value)
                lines.append(f"{label}: {shown}")
    elif key == "pallets":
        group = _audit_ref_name(payload, "groupId", item.get("groupId"), key)
        if group != "—":
            lines.append("گروه پالت: " + str(group))
        if item.get("note"):
            lines.append("یادداشت: " + str(item["note"]))
    elif key in ("tree", "palGroups", "prjGroups"):
        parent = _audit_ref_name(payload, "parentId", item.get("parentId"), key)
        if parent != "—":
            lines.append("والد: " + str(parent))
    elif key == "projects":
        group = _audit_ref_name(payload, "groupId", item.get("groupId"), key)
        if group != "—":
            lines.append("گروه پروژه: " + str(group))
        if item.get("description"):
            lines.append("توضیحات: " + str(item["description"]))
    return lines


def _inventory_audit_diff(old_payload: dict, new_payload: dict, with_identity=False):
    """Describe user-facing CRUD changes to inventory entities in a state save.

    v3.8.14: semantic equality (None/"" and 1/1.0 are not changes),
    technical/cache fields never fabricate events, add/delete carry a
    meaningful snapshot instead of only a name, project children are
    audited even when the project itself was added/deleted (or is an
    orphan), aggregate orders are audited, and every edit also returns
    structured changes so the UI never has to guess from free text.
    """
    events = []

    def emit(action_type, label, detail, key, ident, item, old_item=None,
             changes=None):
        event = (action_type, label, detail)
        if with_identity:
            event = event + (key, ident, item, old_item, changes or [])
        events.append(event)

    groups = (("pallets", "پالت", "name", "pallet"),
              ("palGroups", "گروه پالت", "name", "palGroup"),
              ("parts", "قطعه", "name", "part"),
              ("tree", "گروه", "name", "category"),
              ("projects", "پروژه", "name", "project"),
              ("prjGroups", "گروه پروژه", "name", "prjGroup"))
    for key, label, title_key, prefix in groups:
        before = {str(x.get("id")): x for x in old_payload.get(key, []) if isinstance(x, dict) and x.get("id") is not None}
        after = {str(x.get("id")): x for x in new_payload.get(key, []) if isinstance(x, dict) and x.get("id") is not None}
        for ident in after.keys() - before.keys():
            item = after[ident]
            detail = f"{label}: {item.get(title_key) or ident}"
            extra = _audit_entity_summary(new_payload, key, item)
            if extra:
                detail += "\n" + "\n".join(extra)
            emit(f"{prefix}_add", f"افزودن {label}", detail, key, ident, item)
        for ident in before.keys() - after.keys():
            item = before[ident]
            detail = f"{label}: {item.get(title_key) or ident}"
            extra = _audit_entity_summary(old_payload, key, item)
            if extra:
                detail += "\n" + "\n".join(extra)
            emit(f"{prefix}_delete", f"حذف {label}", detail, key, ident, item,
                 old_item=item)
        for ident in before.keys() & after.keys():
            a, b = before[ident], after[ident]
            changes = []
            fields = list(_AUDIT_FIELD_LABELS) + sorted(
                (set(a) | set(b)) - set(_AUDIT_FIELD_LABELS)
                - _AUDIT_IGNORE_FIELDS)
            for field in fields:
                if field in _AUDIT_IGNORE_FIELDS:
                    continue
                if _audit_equal(a.get(field), b.get(field)):
                    continue
                flabel = _AUDIT_FIELD_LABELS.get(field, field)
                if field in ("groupId", "parentId", "locationId", "palletId",
                             "projectRef"):
                    old_v = _audit_ref_name(old_payload, field, a.get(field), key)
                    new_v = _audit_ref_name(new_payload, field, b.get(field), key)
                elif field == "status":
                    old_v = _AUDIT_STATUS_LABELS.get(str(a.get(field)), a.get(field))
                    new_v = _AUDIT_STATUS_LABELS.get(str(b.get(field)), b.get(field))
                elif field == "pbsParent":
                    def _pbs(payload, value):
                        if not isinstance(value, dict):
                            return "—"
                        ref = "projects" if value.get("type") == "project" else "prjItems"
                        name = value.get("id")
                        for row in payload.get(ref, []) or []:
                            if isinstance(row, dict) and str(row.get("id")) == str(name):
                                name = row.get("name") or name
                                break
                        qty = value.get("qty")
                        return str(name) + (f" ×{_fmt_qty(qty)}" if qty else "")
                    old_v, new_v = _pbs(old_payload, a.get(field)), _pbs(new_payload, b.get(field))
                else:
                    old_v, new_v = a.get(field), b.get(field)
                change = _audit_change(flabel, old_v, new_v)
                if change:
                    changes.append(change)
            attrs_a = a.get("attrs") if isinstance(a.get("attrs"), dict) else {}
            attrs_b = b.get("attrs") if isinstance(b.get("attrs"), dict) else {}
            for ak in sorted(set(attrs_a) | set(attrs_b)):
                if _audit_equal(attrs_a.get(ak), attrs_b.get(ak)):
                    continue
                change = _audit_change(f"ویژگی {ak}", attrs_a.get(ak), attrs_b.get(ak))
                if change:
                    changes.append(change)
            if changes:
                detail = (f"{label}: {b.get(title_key) or ident}\n"
                          + "\n".join(_log_change_text(c) for c in changes))
                emit(f"{prefix}_edit", f"ویرایش {label}", detail, key, ident, b,
                     old_item=a, changes=changes)

    # ---- project children (BOM / reservations / production orders) ----
    # Audited for every prjId present on either side: a project added or
    # deleted together with its children, and orphan rows, used to vanish.
    project_names = {}
    for payload in (old_payload, new_payload):
        for proj in payload.get("projects", []) or []:
            if isinstance(proj, dict) and proj.get("id") is not None:
                project_names[str(proj["id"])] = proj.get("name") or str(proj["id"])
    related_specs = (("prjItems", "bom", "تغییر BOM"),
                     ("reservations", "reserve", "رزرو قطعات"),
                     ("batches", "order", "سفارش تولید"))
    for related, bucket, bucket_label in related_specs:
        def rows_by_project(payload):
            out = {}
            for row in payload.get(related, []) or []:
                if isinstance(row, dict) and row.get("id") is not None:
                    out.setdefault(str(row.get("prjId") or ""), {})[str(row["id"])] = row
            return out
        old_by, new_by = rows_by_project(old_payload), rows_by_project(new_payload)
        for prj_id in sorted(set(old_by) | set(new_by)):
            if not prj_id:
                continue  # a child row with no project is not an event
            old_rows, new_rows = old_by.get(prj_id, {}), new_by.get(prj_id, {})
            # Lines grouped by event type: a new order and a cancelled
            # order in one save are two events, never one blended row.
            grouped = {}

            def add_line(action_type, label, line, row_changes=None):
                entry = grouped.setdefault(action_type,
                                           {"label": label, "lines": [],
                                            "changes": []})
                entry["lines"].append(line)
                entry["changes"].extend(row_changes or [])
            for row_id in sorted(set(old_rows) | set(new_rows)):
                old_row, new_row = old_rows.get(row_id), new_rows.get(row_id)
                if old_row is not None and new_row is not None and all(
                        _audit_equal(old_row.get(f), new_row.get(f))
                        for f in (set(old_row) | set(new_row))
                        - {"updatedAt", "partsSnapshot"}):
                    continue
                verb = "افزودن" if old_row is None else "حذف" if new_row is None else "ویرایش"
                item = new_row or old_row
                part = next((pp for pp in new_payload.get("parts", []) + old_payload.get("parts", [])
                             if isinstance(pp, dict) and str(pp.get("id")) == str(item.get("partId"))), {})
                title = item.get("name") or part.get("name") or item.get("code") or row_id
                if old_row is None:
                    summary = []
                    for field in ("qty", "status", "code", "prodCode", "purpose",
                                  "customer", "date", "note", "serials"):
                        value = item.get(field)
                        if value in (None, ""):
                            continue
                        if field == "status":
                            value = _AUDIT_STATUS_LABELS.get(str(value), value)
                        elif field == "serials" and isinstance(value, list):
                            value = "، ".join(
                                str(x.get("serial") or "")
                                for x in value if isinstance(x, dict))
                        summary.append(f"{_AUDIT_FIELD_LABELS.get(field, field)}: {_audit_disp(value)}")
                    _at = "project_order_add" if bucket == "order" else f"project_{bucket}"
                    _lb = "سفارش تولید جدید" if bucket == "order" else bucket_label
                    add_line(_at, _lb, f"افزودن {title}" + ("؛ " + "؛ ".join(summary) if summary else ""))
                elif new_row is None:
                    summary = []
                    for field in ("qty", "status", "code", "prodCode"):
                        value = item.get(field)
                        if value in (None, ""):
                            continue
                        if field == "status":
                            value = _AUDIT_STATUS_LABELS.get(str(value), value)
                        summary.append(f"{_AUDIT_FIELD_LABELS.get(field, field)}: {_audit_disp(value)}")
                    _at = "project_order_edit" if bucket == "order" else f"project_{bucket}"
                    _lb = "ویرایش سفارش تولید" if bucket == "order" else bucket_label
                    add_line(_at, _lb, f"حذف {title}" + ("؛ " + "؛ ".join(summary) if summary else ""))
                else:
                    row_changes = []
                    for field in sorted((set(old_row) | set(new_row))
                                        - {"id", "prjId", "createdAt", "updatedAt",
                                           "partsSnapshot", "projectId"}):
                        if field == "logs":
                            old_logs = old_row.get("logs") or []
                            new_logs = new_row.get("logs") or []
                            if len(new_logs) > len(old_logs):
                                for entry in new_logs[len(old_logs):]:
                                    text = entry.get("text") if isinstance(entry, dict) else entry
                                    if text:
                                        add_line("project_order_edit",
                                                 "ویرایش سفارش تولید",
                                                 f"{title}: {text}")
                            continue
                        previous, current = old_row.get(field), new_row.get(field)
                        if _audit_equal(previous, current):
                            continue
                        if field == "partId":
                            previous = _audit_part_name(old_payload, previous)
                            current = _audit_part_name(new_payload, current)
                        elif field == "status":
                            previous = _AUDIT_STATUS_LABELS.get(str(previous), previous)
                            current = _AUDIT_STATUS_LABELS.get(str(current), current)
                            pass
                        elif field == "kind":
                            previous = {"assembly": "زیرشاخه", "part": "قطعه"}.get(str(previous), previous)
                            current = {"assembly": "زیرشاخه", "part": "قطعه"}.get(str(current), current)
                        elif field in ("serials", "retiredSerials"):
                            def _ser_txt(v):
                                if not isinstance(v, list):
                                    return v
                                return "، ".join(
                                    str(x.get("serial") or "")
                                    for x in v if isinstance(x, dict)) or "—"
                            previous, current = _ser_txt(previous), _ser_txt(current)
                        flabel = {"partId": "قطعه"}.get(
                            field, _AUDIT_FIELD_LABELS.get(field, field))
                        change = _audit_change(flabel, previous, current)
                        if change:
                            row_changes.append(change)
                    if row_changes:
                        if bucket == "order" and str(new_row.get("status") or "") == "canc" \
                                and str(old_row.get("status") or "") != "canc":
                            _at, _lb = "project_order_cancel", "لغو سفارش تولید"
                        elif bucket == "order":
                            _at, _lb = "project_order_edit", "ویرایش سفارش تولید"
                        else:
                            _at, _lb = f"project_{bucket}", bucket_label
                        add_line(_at, _lb,
                                 f"ویرایش {title}؛ "
                                 + "؛ ".join(_log_change_text(c) for c in row_changes),
                                 row_changes)
            if not grouped:
                continue
            proj_name = project_names.get(prj_id) or "پروژه حذف‌شده"
            proj_item = next((pp for pp in new_payload.get("projects", []) + old_payload.get("projects", [])
                              if isinstance(pp, dict) and str(pp.get("id")) == prj_id),
                             {"id": prj_id, "name": proj_name})
            for action_type, entry in grouped.items():
                detail = f"پروژه: {proj_name}\n" + "\n".join(entry["lines"])
                emit(action_type, entry["label"], detail, "projects", prj_id,
                     proj_item, changes=entry["changes"])

    # ---- aggregate orders (سفارش تجمیعی): previously unaudited ----
    def agg_map(payload):
        return {str(x.get("id")): x for x in payload.get("aggOrders", []) or []
                if isinstance(x, dict) and x.get("id") is not None}
    agg_before, agg_after = agg_map(old_payload), agg_map(new_payload)
    for ident in agg_after.keys() - agg_before.keys():
        item = agg_after[ident]
        items = item.get("items") or []
        detail = (f"سفارش تجمیعی: {item.get('code') or ident}\n"
                  f"پروژه‌ها: {len(items)}")
        if item.get("customer"):
            detail += f"\nمشتری: {item['customer']}"
        emit("agg_order_add", "سفارش تجمیعی جدید", detail, "aggOrders", ident, item)
    for ident in agg_before.keys() - agg_after.keys():
        item = agg_before[ident]
        emit("agg_order_delete", "حذف سفارش تجمیعی",
             f"سفارش تجمیعی: {item.get('code') or ident}", "aggOrders", ident,
             item, old_item=item)
    for ident in agg_before.keys() & agg_after.keys():
        a, b = agg_before[ident], agg_after[ident]
        changes = []
        for field in ("code", "status", "customer", "date", "note"):
            if _audit_equal(a.get(field), b.get(field)):
                continue
            old_v, new_v = a.get(field), b.get(field)
            if field == "status":
                old_v = _AUDIT_STATUS_LABELS.get(str(old_v), old_v)
                new_v = _AUDIT_STATUS_LABELS.get(str(new_v), new_v)
            change = _audit_change(_AUDIT_FIELD_LABELS.get(field, field), old_v, new_v)
            if change:
                changes.append(change)
        if not _audit_equal(a.get("items"), b.get("items")):
            change = _audit_change("پروژه‌های سفارش", len(a.get("items") or []),
                                   len(b.get("items") or []))
            if change:
                changes.append(change)
            else:
                changes.append({"label": "پروژه‌های سفارش", "before": "",
                                "after": "به‌روز شد"})
        if changes:
            cancelled = str(b.get("status") or "") == "canc" and str(a.get("status") or "") != "canc"
            action_type = "agg_order_cancel" if cancelled else "agg_order_edit"
            detail = (f"سفارش تجمیعی: {b.get('code') or ident}\n"
                      + "\n".join(_log_change_text(c) for c in changes))
            emit(action_type,
                 "لغو سفارش تجمیعی" if cancelled else "ویرایش سفارش تجمیعی",
                 detail, "aggOrders", ident, b, old_item=a, changes=changes)
    return events


def _log_qty_fields(old_item, new_item, action):
    """(qty, qtyBefore, qtyAfter, delta) for a part event, or Nones."""
    def num(item):
        if not isinstance(item, dict) or item.get("qty") is None:
            return None
        try:
            return float(item["qty"])
        except (TypeError, ValueError):
            return None
    before, after = num(old_item), num(new_item)
    if action == "add" and after is not None:
        return after, 0.0, after, after
    if action == "delete" and before is not None:
        return before, before, 0.0, -before
    if before is not None and after is not None and before != after:
        return abs(after - before), before, after, after - before
    return None, before, after, None


_CHANGE_LABEL_ALIASES = {"منبع": "تأمین‌کننده", "تعداد": "موجودی",
                         "موجودی": "موجودی",
                         "لینک تصویر": "لینک LCSC",
                         "لینک صفحه تامین‌کننده": "لینک Mouser"}


def _merge_log_changes(row, changes, suppress_qty=False):
    """Merge structured changes into a client row without duplicates."""
    existing = [c for c in (row.get("changes") or []) if isinstance(c, dict)]
    seen = set()
    for c in existing:
        seen.add((_CHANGE_LABEL_ALIASES.get(str(c.get("label") or ""),
                                           str(c.get("label") or "")),
                  str(c.get("before") or ""), str(c.get("after") or "")))
    for c in changes or []:
        label = str(c.get("label") or "")
        if suppress_qty and label in ("تعداد", "موجودی"):
            continue
        key = (_CHANGE_LABEL_ALIASES.get(label, label),
               str(c.get("before") or ""), str(c.get("after") or ""))
        if key in seen:
            continue
        seen.add(key)
        existing.append(c)
    if existing:
        row["changes"] = existing


def _record_warehouse_events(payload, events, username):
    """Fill missing CRUD events, enriching (not duplicating) client part events.

    payload["logs"] holds only this save's new rows (v3.7.0), so every
    row in it is fresh by construction. v3.8.14: a stock in/out row keeps
    its own meaning — the audit qty change becomes qtyBefore/qtyAfter/
    delta balance fields instead of a red-struck «تعداد: old ← new» chip,
    and client/server duplicate changes are merged by normalised label.
    """
    fresh = list(payload.get("logs") or [])
    timestamp = server_now().isoformat() + "Z"
    for event in events:
        action_type, label, details, key, ident, item = event[:6]
        old_item = event[6] if len(event) > 6 else None
        changes = event[7] if len(event) > 7 else []
        action = action_type.rsplit("_", 1)[1]
        compatible = {action, "in", "out"} if key == "parts" and action == "edit" else {action}
        matches = [row for row in fresh if row.get("action") in compatible and (
            (key == "parts" and str(row.get("partId")) == ident)
            or (row.get("entityType") == key and str(row.get("entityId")) == ident))]
        qty, qty_before, qty_after, delta = (None, None, None, None)
        if key == "parts":
            qty, qty_before, qty_after, delta = _log_qty_fields(
                old_item, item, action)
        if matches:
            row = matches[-1]
            row.update(user=username, ts=timestamp, entityType=key, entityId=ident)
            if not row.get("actionType"):
                row["actionType"] = action_type
            if key == "parts":
                part = item if isinstance(item, dict) else {}
                if part.get("stockCode") and not row.get("stockCode"):
                    row["stockCode"] = part["stockCode"]
                for field, value in (("qtyBefore", qty_before),
                                     ("qtyAfter", qty_after), ("delta", delta)):
                    if value is not None and row.get(field) is None:
                        row[field] = value
            is_stock_move = row.get("action") in ("in", "out")
            _merge_log_changes(row, changes, suppress_qty=is_stock_move)
            # Append detail lines the client did not already write. The
            # identity line and (for stock moves) the qty chip are noise:
            # identity is its own column, balance is qtyBefore/qtyAfter.
            base = str(row.get("details") or "").strip("\n")
            seen = set()
            for line in base.replace("\r\n", "\n").split("\n"):
                for seg in line.split("؛"):
                    seg = seg.strip()
                    if seg:
                        seen.add(re.sub(r"^(منبع|تعداد):", "تأمین‌کننده:", seg)
                                 if seg.startswith("منبع:") else seg)
            add_lines = []
            for line in str(details or "").split("\n"):
                line = line.strip()
                if not line or line in seen:
                    continue
                if re.match(r"^(قطعه|پروژه|پالت|گروه پالت|گروه|دسته):\s*", line) \
                        and "←" not in line:
                    continue
                if is_stock_move and re.match(r"^(تعداد|موجودی):", line):
                    continue
                if line.startswith("منبع:") and any(
                        x.startswith("تأمین‌کننده:") for x in seen):
                    continue
                add_lines.append(line)
            row["details"] = "\n".join(part for part in (base, "\n".join(add_lines)) if part)
        else:
            part = item if isinstance(item, dict) else {}
            payload["logs"].append({
                "id": secrets.token_urlsafe(18), "ts": timestamp, "user": username,
                "action": action, "actionType": action_type,
                "entityType": key, "entityId": ident,
                "partId": part.get("id") if key == "parts" else None,
                "partName": part.get("name") or part.get("code") or ident,
                "stockCode": part.get("stockCode") or "",
                "details": label + " — " + details,
                "changes": changes,
                "eventStatus": ("cancelled" if action_type.endswith("_cancel")
                                else ""),
                "note": "", "qty": qty, "qtyBefore": qty_before,
                "qtyAfter": qty_after, "delta": delta,
                # v3.8.42: server-generated add rows (bulk import)
                # carry the purchase identity too, or part history
                # and supplier proposals saw a blank supplier.
                "source": (part.get("source") or "")
                if key == "parts" else "",
                "supplier": (part.get("source") or "")
                if key == "parts" else "",
                "buyDate": (part.get("buyDate") or "")
                if key == "parts" else "",
                "price": part.get("price") if key == "parts" else None,
                "purchaseLink": (part.get("imgLink2")
                                 or part.get("imgLink") or "")
                if key == "parts" else "",
            })


def _enrich_client_log_rows(log_rows, old_payload, new_payload, merged=False):
    """Stamp stock code / balance / type onto client-appended rows.

    The client sends qty but (older clients) no balance; the audit diff
    covers edits, this covers rows with no audit counterpart and gives
    every part row its stock code even after the part is deleted.
    """
    old_parts = {str(p["id"]): p for p in old_payload.get("parts", []) or []
                 if isinstance(p, dict) and p.get("id") is not None}
    new_parts = {str(p["id"]): p for p in new_payload.get("parts", []) or []
                 if isinstance(p, dict) and p.get("id") is not None}
    per_part = {}
    _merged_log_balance = {}
    for row in log_rows or []:
        if isinstance(row, dict) and row.get("partId") is not None:
            per_part[str(row["partId"])] = per_part.get(str(row["partId"]), 0) + 1
    for row in log_rows or []:
        if not isinstance(row, dict):
            continue
        action = str(row.get("action") or "")
        if row.get("partId") is not None:
            pid = str(row["partId"])
            part = new_parts.get(pid) or old_parts.get(pid) or {}
            if not row.get("entityType"):
                row["entityType"] = "parts"
                row["entityId"] = pid
            if not row.get("actionType") and action in ("in", "out", "add", "edit", "delete"):
                row["actionType"] = "part_" + action
            if part.get("stockCode") and not row.get("stockCode"):
                row["stockCode"] = part["stockCode"]
            if merged and action in ("in", "out") and _is_num(row.get("delta")):
                # The client's balances were computed from its base,
                # which another editor has since moved. Recompute the
                # running balance from the CURRENT qty so warehouse
                # history never shows a balance that never existed.
                running = _merged_log_balance.setdefault(
                    pid, float((old_parts.get(pid) or {}).get("qty") or 0))
                row["qtyBefore"] = running
                running = running + float(row["delta"])
                row["qtyAfter"] = running
                _merged_log_balance[pid] = running
            # Balance from old/new only when this save touched the part
            # once; sequential moves carry their own client balance.
            elif per_part.get(pid) == 1 and row.get("qtyBefore") is None:
                _q, before, after, delta = _log_qty_fields(
                    old_parts.get(pid), new_parts.get(pid),
                    action if action in ("add", "delete") else "edit")
                if before is not None:
                    row["qtyBefore"] = before
                if after is not None:
                    row["qtyAfter"] = after
                if delta is not None and row.get("delta") is None:
                    row["delta"] = delta
        elif action in ("add", "delete") and not row.get("actionType"):
            label = str(row.get("partName") or "")
            if label.startswith("افزودن گروهی"):
                row["actionType"] = "part_add"
            elif label.startswith("حذف گروهی"):
                row["actionType"] = "part_delete"
            elif label.startswith("حذف گروه «"):
                row["actionType"] = "category_delete"
                row["entityType"] = "tree"


def _validate_stock_in_dates(old_payload: dict, payload: dict, log_rows):
    """Reject stock-in/out calendar dates in the future (v3.8.12 + item 2).

    The forms cap their calendars at today, but the API must not trust
    the client: an appended «in» log row carrying a future buyDate, an
    appended «out» log row carrying a future exitDate, or a part whose
    buyDate moves into the future in the same save as its stock-in
    (older clients send no buyDate on the log), is refused. A legacy
    future buyDate that this save does not touch stays grandfathered,
    and backup restores never reach here.
    """
    # Calendar dates in the UI are Tehran dates; server_now() is naive UTC,
    # so compare against Tehran's date (not UTC's) around midnight.
    today = (server_now() + TEHRAN_OFFSET).date().isoformat()
    stock_in_part_ids = set()
    for row in log_rows or []:
        if not isinstance(row, dict):
            continue
        action = row.get("action")
        if action == "out":
            raw = row.get("exitDate")
            if raw:
                iso = _parts_export_normalize_date(raw)
                if not iso:
                    raise HTTPException(
                        status_code=400,
                        detail="تاریخ خروج موجودی نامعتبر است")
                if iso > today:
                    raise HTTPException(
                        status_code=400,
                        detail="تاریخ خروج نمی‌تواند در آینده باشد")
            continue
        if action != "in":
            continue
        if row.get("partId") is not None:
            stock_in_part_ids.add(str(row["partId"]))
        raw = row.get("buyDate")
        if raw:
            iso = _parts_export_normalize_date(raw)
            if not iso:
                raise HTTPException(
                    status_code=400,
                    detail="تاریخ خرید ورود موجودی نامعتبر است")
            if iso > today:
                raise HTTPException(
                    status_code=400,
                    detail="تاریخ خرید نمی‌تواند در آینده باشد")
    old_parts = {str(p["id"]): p for p in (old_payload.get("parts") or [])
                 if isinstance(p, dict) and p.get("id") is not None}
    parts = payload.get("parts")
    for part in parts if isinstance(parts, list) else []:
        if not isinstance(part, dict) or part.get("id") is None:
            continue
        pid = str(part["id"])
        iso = _parts_export_normalize_date(part.get("buyDate"))
        if not iso or iso <= today:
            continue
        old = old_parts.get(pid) or {}
        old_iso = _parts_export_normalize_date(old.get("buyDate"))
        qty_up = False
        try:
            qty_up = float(part.get("qty") or 0) > float(old.get("qty") or 0)
        except (TypeError, ValueError):
            qty_up = False
        if pid in stock_in_part_ids or iso != old_iso:
            raise HTTPException(
                status_code=400,
                detail="تاریخ خرید نمی‌تواند در آینده باشد")


def _parse_state_log_ops(payload: dict, is_admin: bool):
    """Parse this save's warehouse-log operation.

    Returns (mode, rows, dropped): mode is "append" (normal save, only
    new rows), "replace" (backup restore — admin only, it rewrites the
    whole history), or "none". A plain `logs` array from an older client
    is treated as appends of rows the server does not have yet (dedupe
    on insert), never as a wipe; an empty one is a no-op.
    """
    append = payload.pop("logsAppend", None)
    replace = payload.pop("logsReplace", None)
    if isinstance(replace, list):
        if not is_admin:
            raise HTTPException(
                status_code=403,
                detail="بازیابی تاریخچهٔ انبار فقط برای ادمین است")
        rows = [row for row in replace if isinstance(row, dict)]
        return "replace", rows, 0
    if isinstance(append, list):
        rows = [row for row in append if isinstance(row, dict)]
        dropped = max(0, len(rows) - 5000)
        return "append", rows[:5000], dropped
    if isinstance(payload.get("logs"), list) and payload["logs"]:
        rows = [row for row in payload["logs"] if isinstance(row, dict)]
        dropped = max(0, len(rows) - 5000)
        return "legacy", rows[:5000], dropped
    return "none", [], 0


_KNOWN_BACKUP_VERSIONS = (1, 2, 3, 4)


def _validate_backup_meta(meta):
    """Reject a restore file that is not an inventory backup.

    Only enforced when `_meta` is present: files written before `_meta`
    existed restore fine. `backupVersion` must be one this server knows.
    """
    if meta is None:
        return
    if not isinstance(meta, dict):
        raise HTTPException(status_code=400, detail="قالب فایل پشتیبان نامعتبر است")
    app = meta.get("app")
    if app is not None and app != "inventory":
        raise HTTPException(status_code=400, detail="این فایل پشتیبان انبار نیست")
    version = meta.get("backupVersion")
    if version is not None and version not in _KNOWN_BACKUP_VERSIONS:
        raise HTTPException(status_code=400, detail="نسخهٔ فایل پشتیبان پشتیبانی نمی‌شود")


_STATE_LIST_KEYS = ("tree", "parts", "logs", "pallets", "palGroups", "projects",
                    "prjItems", "reservations", "batches", "prjGroups", "aggOrders")
_STATE_ID_KEYS = ("parts", "projects", "pallets")
_STATE_QTY_KEYS = ("parts", "prjItems", "reservations", "batches")


def _check_state_ids_unique(payload: dict, old_payload: dict):
    """Reject ids duplicated for the first time (v88 A8).

    The live database already carries duplicated part ids (12 identical
    `test-part-activity` rows), so a blanket rejection would brick every
    save. Only an id whose count in the new payload exceeds its count in
    the stored state is rejected — pre-existing duplicates are
    grandfathered, new ones are not.
    """
    for key in _STATE_ID_KEYS:
        old_counts = {}
        for row in (old_payload.get(key) or []):
            if isinstance(row, dict) and row.get("id") is not None:
                ident = str(row["id"])
                old_counts[ident] = old_counts.get(ident, 0) + 1
        new_counts = {}
        for row in (payload.get(key) or []):
            if isinstance(row, dict) and row.get("id") is not None:
                ident = str(row["id"])
                new_counts[ident] = new_counts.get(ident, 0) + 1
        for ident, count in new_counts.items():
            # A single occurrence is never a duplicate, however new the id
            # is; only an id occurring more often than the stored state
            # already does is a NEW duplicate.
            if count > 1 and count > old_counts.get(ident, 0):
                raise HTTPException(
                    status_code=400,
                    detail=f"شناسهٔ تکراری در {key}: «{ident}»")


def _validate_state_payload(payload: dict, old_payload: dict | None = None):
    """Reject a malformed state save before anything is stored.

    Every known collection must arrive as a list of objects (v88 A1: a
    missing collection is rejected, never treated as "delete everything");
    a part, project or pallet must carry a usable id; quantities must be
    real numbers. No float anywhere in the payload may be NaN or infinite
    (v88 A2): such a value would be stored and then break every later
    GET /api/state. Duplicate ids are rejected only when they are new
    relative to the stored state (v88 A8, see _check_state_ids_unique).
    Keys outside the known collections are left alone (older clients may
    carry extras), and a quantity may simply be absent. PBS (v60) fields
    are optional but type-checked when present: a prjItems row may nest
    under an assembly row (parentId, kind) and a project may sit under a
    project or a BOM node (pbsParent).
    """
    for key in _STATE_LIST_KEYS:
        if key not in payload:
            raise HTTPException(
                status_code=400,
                detail=f"ساختار داده‌های انبار نامعتبر است (مجموعهٔ {key} ارسال نشده است)")
        rows = payload[key]
        if not isinstance(rows, list):
            raise HTTPException(status_code=400, detail=f"ساختار داده‌های انبار نامعتبر است ({key})")
        for row in rows:
            if not isinstance(row, dict):
                raise HTTPException(status_code=400, detail=f"ساختار داده‌های انبار نامعتبر است ({key})")
            if key in _STATE_ID_KEYS:
                ident = row.get("id")
                if (isinstance(ident, bool) or not isinstance(ident, (str, int))
                        or (isinstance(ident, str) and not ident.strip())):
                    raise HTTPException(status_code=400, detail="شناسهٔ قطعه، پروژه یا پالت نامعتبر است")
            if key in _STATE_QTY_KEYS and row.get("qty") is not None:
                qty = row.get("qty")
                if isinstance(qty, bool) or not isinstance(qty, (int, float)):
                    raise HTTPException(status_code=400, detail="مقدار باید عدد باشد")
            if key == "prjItems":
                parent_id = row.get("parentId")
                if parent_id is not None and (isinstance(parent_id, bool)
                                              or not isinstance(parent_id, str)):
                    raise HTTPException(status_code=400, detail="والد ردیف پروژه نامعتبر است")
                kind = row.get("kind")
                if kind is not None and kind not in ("assembly", "part"):
                    raise HTTPException(status_code=400, detail="نوع ردیف پروژه نامعتبر است")
            if key == "projects":
                pbs_parent = row.get("pbsParent")
                if pbs_parent is not None:
                    if (not isinstance(pbs_parent, dict)
                            or pbs_parent.get("type") not in ("project", "node")
                            or not isinstance(pbs_parent.get("id"), str)
                            or not pbs_parent.get("id").strip()):
                        raise HTTPException(status_code=400, detail="والد PBS پروژه نامعتبر است")
                    # v90 W8 — a direct-link quantity, when present, must be an integer >= 1.
                    # A missing (or null) qty is a legacy link and stays valid.
                    if pbs_parent.get("qty") is not None:
                        _pq = pbs_parent.get("qty")
                        if (isinstance(_pq, bool) or not isinstance(_pq, (int, float))
                                or _pq < 1 or int(_pq) != _pq):
                            raise HTTPException(status_code=400, detail="تعداد زیرشاخه باید عدد صحیح حداقل 1 باشد")
    if _contains_nonfinite(payload):
        raise HTTPException(status_code=400, detail="مقدار عددی نامعتبر است (NaN یا بی‌نهایت)")
    if old_payload is not None:
        _check_state_ids_unique(payload, old_payload)


# ==== v3.8.20 parallel editing: 3-way merge for PATCH /api/state ====
# The global edit lock is gone. A patch now carries, for every row or
# value it changes, the BASE it was computed from. Inside the save
# transaction the server merges base -> theirs against base -> current:
#   * only they changed it        -> take theirs
#   * only current changed it     -> keep current
#   * both changed it the same    -> keep it (idempotent)
#   * both changed it differently -> field-level merge; a field both
#     sides changed differently is a 409 conflict, never a silent
#     overwrite. The one numeric exception is a proven stock movement:
#     parts.qty whose delta is exactly the sum of the patch's own
#     stock in/out log rows merges as a delta against current qty and
#     is revalidated (never negative, never below active reservations).
# Full PUT keeps exact-version CAS (restore/import/legacy clients).

_MISSING = object()


def _merge_conflict(what):
    raise HTTPException(
        status_code=409,
        detail=("تعارض ویرایش هم‌زمان: «%s» هم‌زمان توسط کاربر دیگری "
                "تغییر کرده است؛ ذخیره انجام نشد تا داده‌ای گم نشود. "
                "صفحه تازه شد؛ تغییرتان را روی دادهٔ جدید دوباره اعمال کنید."
                % what))


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) \
        and math.isfinite(float(v))


def _merge_value(base, theirs, current, what):
    """3-way merge of one JSON value; returns the merged value."""
    if theirs == base:
        return current
    if current == base or current == theirs:
        return theirs
    if isinstance(base, dict) and isinstance(theirs, dict) \
            and isinstance(current, dict):
        out = {}
        for key in set(base) | set(theirs) | set(current):
            b = base.get(key, _MISSING)
            t = theirs.get(key, _MISSING)
            c = current.get(key, _MISSING)
            if t == b:
                if c is not _MISSING:
                    out[key] = c
            elif c == b or c == t:
                if t is not _MISSING:
                    out[key] = t
            elif b is not _MISSING and t is not _MISSING \
                    and c is not _MISSING:
                out[key] = _merge_value(b, t, c, what)
            else:
                _merge_conflict(what)
        return out
    _merge_conflict(what)


def _row_label(collection, row):
    if isinstance(row, dict):
        for key in ("name", "stockCode", "code", "title"):
            if row.get(key):
                return str(row[key])[:60]
        if row.get("id") is not None:
            return "%s %s" % (collection, row["id"])
    return collection


def _stock_delta_for(log_rows, part_id):
    """Sum of proven stock in/out deltas for one part in this patch.

    Only log rows the stock in/out flows write (action in/out with a
    numeric delta, or qty with the action sign) count as proof. Any
    other row touching the part makes the proof void (None)."""
    total = 0.0
    found = False
    for row in log_rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("partId") or "") != str(part_id):
            continue
        action = str(row.get("action") or "")
        if action not in ("in", "out"):
            continue
        delta = row.get("delta")
        if not _is_num(delta):
            qty = row.get("qty")
            if not _is_num(qty):
                return None
            delta = float(qty) if action == "in" else -float(qty)
        total += float(delta)
        found = True
    return total if found else None


def _merge_collection(collection, current_rows, ops, log_rows):
    """Merge one collection's patch ops into the current rows."""
    if not isinstance(ops, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    upsert = ops.get("upsert") or []
    delete = ops.get("delete") or []
    base_map = ops.get("base") or {}
    order = ops.get("order")
    base_order = ops.get("baseOrder")
    if not isinstance(upsert, list) or not isinstance(delete, list) \
            or not isinstance(base_map, dict) \
            or (order is not None and not isinstance(order, list)) \
            or (base_order is not None and not isinstance(base_order, list)):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    rows = [r for r in (current_rows or []) if isinstance(r, dict)]
    index = {}
    for i, row in enumerate(rows):
        if row.get("id") is not None:
            index.setdefault(str(row["id"]), i)
    # Deletes first (a delete+recreate of one id in one patch is a
    # replace; the upsert below then sees it as new).
    for ident in delete:
        ident = str(ident)
        if ident not in index:
            continue  # already gone: delete-vs-delete is fine
        current = rows[index[ident]]
        base = base_map.get(ident, _MISSING)
        if base is _MISSING:
            # Legacy patch without base: only safe when nothing else
            # changed since the client's version — the caller checks
            # that; here a missing base means exact-version path.
            rows[index[ident]] = None
            continue
        if current != base:
            _merge_conflict(_row_label(collection, current))
        rows[index[ident]] = None
    rows = [r for r in rows if r is not None]
    index = {}
    for i, row in enumerate(rows):
        if row.get("id") is not None:
            index.setdefault(str(row["id"]), i)
    for row in upsert:
        if not isinstance(row, dict) or row.get("id") is None:
            raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        ident = str(row["id"])
        base = base_map.get(ident, _MISSING)
        if ident not in index:
            if base is not _MISSING and base is not None:
                # They edited a row that current no longer has:
                # delete-vs-edit, never resurrect silently.
                _merge_conflict(_row_label(collection, row))
            index[ident] = len(rows)
            rows.append(row)
            continue
        current = rows[index[ident]]
        if base is _MISSING:
            rows[index[ident]] = row  # exact-version legacy path
            continue
        if base is None:
            # They created this id; current already has it.
            if current == row:
                continue
            _merge_conflict(_row_label(collection, row))
        if current == base:
            rows[index[ident]] = row
            continue
        if current == row and not (
                collection == "parts"
                and _is_num(base.get("qty")) and _is_num(row.get("qty"))
                and float(row["qty"]) != float(base["qty"])
                and _stock_delta_for(log_rows, ident) is not None):
            rows[index[ident]] = row
            continue
        # NOTE: current == row with a proven stock movement is NOT a
        # no-op: two users deducting the same quantity from the same
        # base produce identical rows, but they are two movements
        # (a retry carries the same opId and is replayed earlier).
        # The qty field below delta-merges them.
        # Both sides changed the row: merge field by field, with the
        # proven stock-delta exception for parts.qty.
        merged = {}
        for key in set(base) | set(row) | set(current):
            b = base.get(key, _MISSING)
            t = row.get(key, _MISSING)
            c = current.get(key, _MISSING)
            if t == b:
                if c is not _MISSING:
                    merged[key] = c
                continue
            if collection == "parts" and key == "qty" \
                    and _is_num(b) and _is_num(t) and _is_num(c) \
                    and float(c) != float(b):
                proof = _stock_delta_for(log_rows, ident)
                if proof is not None and abs((float(t) - float(b)) - proof) < 1e-9:
                    merged[key] = float(c) + proof
                    continue
                if c != t:
                    _merge_conflict(_row_label(collection, current))
            if collection == "parts" and key in ("source", "buyDate") \
                    and c != b and c != t:
                # Two concurrent stock-ins from different suppliers:
                # with a proven qty movement the later arrival wins
                # source/buyDate instead of a wholesale 409 (A21).
                proof = _stock_delta_for(log_rows, ident)
                if proof is not None and _is_num(base.get("qty")) \
                        and _is_num(row.get("qty")) and abs(
                            (float(row["qty"]) - float(base["qty"]))
                            - proof) < 1e-9:
                    if t is not _MISSING:
                        merged[key] = t
                    continue
            if key == "updatedAt" and c != b and c != t:
                if t is not _MISSING:
                    merged[key] = t
                continue
            if collection == "batches" and key in (
                    "serials", "retiredSerials", "logs") \
                    and isinstance(b, list) and isinstance(t, list) \
                    and isinstance(c, list):
                # Append-merge: both sides only added entries (serials
                # for different units, batch log lines) — union them.
                def _entry_key(e):
                    if isinstance(e, dict) and e.get("serial"):
                        return "sn:" + _serial_norm(e["serial"])
                    if isinstance(e, dict) and e.get("id") is not None:
                        return "id:" + str(e["id"])
                    return "raw:" + json.dumps(e, sort_keys=True,
                                                default=str)
                bmap = {_entry_key(e): e for e in b}
                tmap = {_entry_key(e): e for e in t}
                cmap = {_entry_key(e): e for e in c}
                if set(bmap) <= set(tmap) and set(bmap) <= set(cmap) \
                        and all(tmap[k] == bmap[k] for k in bmap) \
                        and all(cmap[k] == bmap[k] for k in bmap) \
                        and all(tmap[k] == cmap[k]
                                for k in set(tmap) & set(cmap)):
                    merged[key] = list(t) + [e for k, e in cmap.items()
                                             if k not in tmap]
                    continue
            if c == b or c == t:
                if t is not _MISSING:
                    merged[key] = t
                continue
            if b is not _MISSING and t is not _MISSING and c is not _MISSING:
                merged[key] = _merge_value(b, t, c,
                                           _row_label(collection, current))
                continue
            _merge_conflict(_row_label(collection, current))
        rows[index[ident]] = merged
    if order is not None:
        wanted = [str(x) for x in order]
        current_ids = [str(r["id"]) for r in rows if r.get("id") is not None]
        if base_order is not None:
            base_ids = [str(x) for x in base_order]
            # Did current reorder relative to base (ignoring rows the
            # other side added/removed)? If both reordered the shared
            # rows differently, that is a conflict; if only they did,
            # apply their order and keep new rows where they are.
            shared = [i for i in base_ids if i in current_ids and i in wanted]
            cur_shared = [i for i in current_ids if i in shared]
            want_shared = [i for i in wanted if i in shared]
            if cur_shared != shared and want_shared != shared \
                    and cur_shared != want_shared:
                _merge_conflict("ترتیب ردیف‌ها")
            if want_shared == shared:
                return rows  # they did not reorder; keep current order
        rank = {ident: i for i, ident in enumerate(wanted)}
        rows.sort(key=lambda r: rank.get(
            str(r.get("id")) if isinstance(r, dict) else "", len(wanted)))
    return rows


def _apply_state_patch_merged(old_payload: dict, patch: dict) -> dict:
    """3-way merge a partial patch into the CURRENT stored payload."""
    if not isinstance(patch, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    if isinstance(patch.get("logsReplace"), list):
        raise HTTPException(
            status_code=409,
            detail="بازیابی تاریخچه باید با نسخهٔ دقیق انجام شود؛ صفحه را بازخوانی کنید")
    # Intent guards (A10): the client states which related rows its
    # change was computed against (BOM rows for a reserve, the
    # reservation set for a cancel/release/deduct, ...). If another
    # editor changed that set meanwhile, this is a conflict, not a
    # silent merge of two incompatible intents.
    for guard in patch.get("guards") or []:
        if not isinstance(guard, dict):
            raise HTTPException(status_code=400,
                                detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        coll = guard.get("c")
        match = guard.get("match") or {}
        base_rows = guard.get("rows") or {}
        if coll not in _STATE_LIST_KEYS or not isinstance(match, dict) \
                or not isinstance(base_rows, dict):
            raise HTTPException(status_code=400,
                                detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        current = {str(r["id"]): r for r in _rows(old_payload, coll)
                   if r.get("id") is not None
                   and all(str(r.get(k) or "") == str(v or "")
                           for k, v in match.items())}
        if guard.get("qtyNotDecreased"):
            for ident, base_row in base_rows.items():
                cur = current.get(str(ident))
                if cur is None or (_num_or_none(cur.get("qty")) or 0) \
                        < (_num_or_none((base_row or {}).get("qty")) or 0) - 1e-9:
                    _merge_conflict("موجودی قطعه")
            continue
        if set(current) != {str(k) for k in base_rows}:
            _merge_conflict("دادهٔ مرتبط")
        fields = guard.get("fields")
        for ident, base_row in base_rows.items():
            cur = current[str(ident)]
            if fields:
                if any(cur.get(f) != (base_row or {}).get(f)
                       for f in fields):
                    _merge_conflict("دادهٔ مرتبط")
            elif cur != base_row:
                _merge_conflict("دادهٔ مرتبط")
    payload = json.loads(json.dumps(old_payload))
    log_rows = patch.get("logsAppend") if isinstance(
        patch.get("logsAppend"), list) else []
    collections = patch.get("collections") or {}
    if not isinstance(collections, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    for key, ops in collections.items():
        if key not in _STATE_LIST_KEYS or key == "logs":
            raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        payload[key] = _merge_collection(key, payload.get(key), ops, log_rows)
    values = patch.get("values") or {}
    values_base = patch.get("valuesBase") or {}
    if not isinstance(values, dict) or not isinstance(values_base, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    for key, value in values.items():
        if key in _STATE_LIST_KEYS or key in ("logsAppend", "logsReplace",
                                               "valuesBase", "deleteKeysBase",
                                               "opId", "baseVersion"):
            raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        if key not in values_base:
            payload[key] = value  # exact-version legacy path
            continue
        base = values_base[key]
        current = payload.get(key, _MISSING)
        if current is _MISSING:
            if base is not None:
                _merge_conflict(key)
            payload[key] = value
        else:
            payload[key] = _merge_value(base, value, current, key)
    delete_keys_base = patch.get("deleteKeysBase") or {}
    if not isinstance(delete_keys_base, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    for key in patch.get("deleteKeys") or []:
        if key in _STATE_LIST_KEYS:
            continue
        if key not in payload:
            continue
        if key in delete_keys_base and payload.get(key) != delete_keys_base[key]:
            _merge_conflict(key)
        payload.pop(key, None)
    if isinstance(patch.get("logsAppend"), list):
        payload["logsAppend"] = patch["logsAppend"]
    return payload


def _patch_has_bases(patch) -> bool:
    """True when every changed row/value carries its base (mergeable)."""
    if not isinstance(patch, dict):
        return False
    collections = patch.get("collections") or {}
    if not isinstance(collections, dict):
        return False
    for ops in collections.values():
        if not isinstance(ops, dict):
            return False
        base_map = ops.get("base")
        if not isinstance(base_map, dict):
            return False
        for row in ops.get("upsert") or []:
            if not isinstance(row, dict) or str(row.get("id")) not in base_map:
                return False
        for ident in ops.get("delete") or []:
            if str(ident) not in base_map:
                return False
        if ops.get("order") is not None and not isinstance(
                ops.get("baseOrder"), list):
            return False
    values = patch.get("values") or {}
    values_base = patch.get("valuesBase") or {}
    if not isinstance(values, dict) or not isinstance(values_base, dict):
        return False
    if any(k not in values_base for k in values):
        return False
    delete_base = patch.get("deleteKeysBase") or {}
    if not isinstance(delete_base, dict):
        return False
    if any(k not in delete_base for k in (patch.get("deleteKeys") or [])):
        return False
    return True


def _check_stock_invariants(old_payload, new_payload):
    """Never store negative stock or over-reservation introduced now.

    Legacy violations are grandfathered (only a NEW or WORSENED
    violation is rejected), mirroring the uniqueness checks, so an
    old database can always still save unrelated edits."""
    def violations(payload):
        out = {}
        reserved = {}
        for r in payload.get("reservations") or []:
            if isinstance(r, dict) and r.get("status") != "pending":
                try:
                    reserved[str(r.get("partId"))] = \
                        reserved.get(str(r.get("partId")), 0.0) \
                        + float(r.get("qty") or 0)
                except (TypeError, ValueError):
                    pass
        for part in payload.get("parts") or []:
            if not isinstance(part, dict) or part.get("id") is None:
                continue
            try:
                qty = float(part.get("qty") or 0)
            except (TypeError, ValueError):
                continue
            ident = str(part["id"])
            if qty < -1e-9:
                out[ident] = ("neg", -qty)
            over = reserved.get(ident, 0.0) - qty
            if over > 1e-9:
                out[ident] = ("over", over)
        return out
    old_v = violations(old_payload)
    for ident, (kind, amount) in violations(new_payload).items():
        old = old_v.get(ident)
        if old and old[0] == kind and amount <= old[1] + 1e-9:
            continue
        part = next((x for x in new_payload.get("parts") or []
                     if isinstance(x, dict) and str(x.get("id")) == ident),
                    {})
        name = str(part.get("name") or part.get("stockCode") or ident)
        if kind == "neg":
            raise HTTPException(
                status_code=409,
                detail=("موجودی قطعهٔ «%s» نمی‌تواند منفی شود؛ "
                        "موجودی فعلی را بررسی کنید و دوباره تلاش کنید" % name))
        raise HTTPException(
            status_code=409,
            detail=("رزروهای فعال قطعهٔ «%s» از موجودی آن بیشتر می‌شود؛ "
                    "موجودی قابل دسترس کافی نیست" % name))


def _check_hierarchy_cycles(payload):
    """Reject parent cycles in tree/projects/prjItems (merge safety).

    Two concurrent moves (A under B, B under A) each look fine alone;
    the merged result must not contain a cycle."""
    item_owner = {str(r["id"]): str(r.get("prjId"))
                  for r in _rows(payload, "prjItems")
                  if r.get("id") is not None}
    for key in ("tree", "projects", "prjItems", "palGroups", "prjGroups"):
        parent = {}
        for row in payload.get(key) or []:
            if not isinstance(row, dict) or row.get("id") is None:
                continue
            pid = row.get("parentId")
            if key == "projects":
                pp = row.get("pbsParent")
                if isinstance(pp, dict) and pp.get("type") == "project":
                    pid = pp.get("id")
                elif isinstance(pp, dict) and pp.get("type") == "node":
                    # A node parent means: child of the project that
                    # owns that BOM row (audit A3 node cycle).
                    pid = item_owner.get(str(pp.get("id")))
                else:
                    pid = None
            if pid is not None:
                parent[str(row["id"])] = str(pid)
        for start in parent:
            seen = set()
            node = start
            while node in parent:
                if node in seen:
                    raise HTTPException(
                        status_code=409,
                        detail="جابه‌جایی هم‌زمان، چرخه در ساختار درختی می‌سازد؛ صفحه تازه شد، دوباره تلاش کنید")
                seen.add(node)
                node = parent[node]


def _begin_state_save(db, user, x_state_version, x_edit_token,
                      allow_merge=False):
    """Shared guards for full and partial state saves (v3.8.2)."""
    if not (user.is_admin or user.can_edit):
        raise HTTPException(status_code=403, detail="حساب شما اجازهٔ ویرایش ندارد؛ از ادمین درخواست کنید")
    require_clock_ok(db)
    # Keep the lock check and state write in one SQLite write transaction.
    # This prevents the reaper/release endpoint changing the lock between them.
    db.execute(text("BEGIN IMMEDIATE"))
    current_user = check_edit_permission(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    if x_state_version != str(state.version) and not allow_merge:
        raise HTTPException(status_code=409, detail="State version conflict; reload before editing")
    if allow_merge:
        # A merge base from the future is not a base at all.
        try:
            base_version = int(x_state_version)
        except (TypeError, ValueError):
            raise HTTPException(status_code=409, detail="State version conflict; reload before editing")
        if base_version > state.version:
            raise HTTPException(status_code=409, detail="State version conflict; reload before editing")
    try:
        old_payload = json.loads(state.data)
    except (TypeError, ValueError):
        old_payload = {}
    if not isinstance(old_payload, dict):
        old_payload = {}
    _merge_state_collections(db, old_payload)
    return current_user, state, old_payload


@app.put("/api/state")
def set_state(payload: dict, response: Response, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
              x_state_version: Optional[str] = Header(None), x_edit_token: Optional[str] = Header(None)):
    current_user, state, old_payload = _begin_state_save(
        db, user, x_state_version, x_edit_token)
    return _apply_state_save(db, user, current_user, state,
                             old_payload, payload, response)


def _apply_state_save(db, user, current_user, state, old_payload,
                      payload, response, op_id="", op_kind="state",
                      merged=False, op_payload=None):
    """Validate and store a complete state payload.

    Full PUT and partial PATCH both end here, so permissions,
    validation, audit diff, log handling and live-sync scopes can
    never drift apart between the two paths.
    """
    # A backup restore rewrites the whole warehouse through `logsReplace`:
    # remember it before _merge_state_logs pops the key.
    is_restore = isinstance(payload.get("logsReplace"), list)
    _op_hash = _op_payload_hash(op_payload)
    _check_top_level_keys(old_payload, payload, is_restore,
                          bool(current_user.is_admin))
    log_mode, log_rows, dropped_logs = _parse_state_log_ops(
        payload, bool(current_user.is_admin))
    if not is_restore:
        # Date errors first: a future exitDate must say so, not be
        # masked by the log/qty consistency check (A5 ordering).
        _validate_stock_in_dates(old_payload, payload, log_rows)
    if log_mode in ("append", "legacy") and not is_restore:
        # Plain `logs` is the legacy history-sync path: an admin may
        # import historical rows (they could logsReplace anyway);
        # everyone else's rows are verified like logsAppend (A5).
        if not (log_mode == "legacy"
                and bool(current_user.is_admin)):
            log_rows = _check_client_log_rows(
                current_user, old_payload, payload, log_rows)
    _check_state_permissions(current_user, old_payload, payload, log_rows)
    # Client-appended rows are stamped with the authenticated actor: a
    # save must not forge who did what. (Restore rows keep their
    # original actors — they are history being brought back.)
    if log_mode == "append" or (log_mode == "legacy"
                                 and not current_user.is_admin):
        # v3.8.42: stamp actor AND time — unmatched client rows kept
        # their client ts, so history could be backdated/forged.
        _stamp_ts = server_now().isoformat() + "Z"
        for row in log_rows:
            if isinstance(row, dict):
                row["user"] = user.username
                row["ts"] = _stamp_ts
    payload["logs"] = log_rows if log_mode in ("append", "legacy") else []
    _validate_backup_meta(payload.get("_meta"))
    _validate_state_payload(payload, old_payload)
    _check_pallet_names_unique(old_payload, payload)
    _check_sibling_names_unique(old_payload, payload)
    _check_project_names_unique(old_payload, payload)
    _check_stock_codes_unique(old_payload, payload)
    if not is_restore:
        _check_board_serials_unique(old_payload, payload)
    _check_stock_code_not_in_own_subtree_bom(old_payload, payload)
    _check_project_delete_open_orders(old_payload, payload)
    if not is_restore:
        _check_state_integrity(old_payload, payload)
        _check_batch_transitions(old_payload, payload, log_rows)
        _check_serial_details(old_payload, payload)
        _check_delete_open_refs(db, old_payload, payload)
        _check_stock_invariants(old_payload, payload)
        _check_hierarchy_cycles(payload)
        # A stock-in through the state patch fulfils pending
        # reservations exactly like the qty endpoint does (A18).
        _old_qty = {str(x.get("id")): _num_or_none(x.get("qty")) or 0
                    for x in _rows(old_payload, "parts")}
        for _part in _rows(payload, "parts"):
            if (_num_or_none(_part.get("qty")) or 0) \
                    > _old_qty.get(str(_part.get("id")), 0) + 1e-9:
                _fulfil_pending_reservations(payload, str(_part.get("id")))
    _canonicalize_part_sources(db, payload)
    if is_restore:
        # v88 A15: a restore that changes the warehouse used to fabricate
        # one synthetic audit event per changed entity (~1,000 on a real
        # restore). Record a single restore event instead of the diff —
        # but only when the restore actually changes something:
        # logsReplace is also the plain log-replacement path, and a save
        # whose content is unchanged must store exactly the rows it
        # carried, not an extra marker row (the log API tests pin that).
        audit_events = _inventory_audit_diff(old_payload, payload, with_identity=True)
        if audit_events:
            log_rows.append({
                "id": secrets.token_urlsafe(18),
                "ts": server_now().isoformat() + "Z", "user": user.username,
                "action": "restore", "actionType": "state_restore",
                "entityType": None, "entityId": None,
                "partId": None, "partName": "بازیابی پشتیبان",
                "details": "بازیابی پشتیبان — وضعیت انبار از فایل پشتیبان جایگزین شد",
                "note": "", "qty": None, "eventStatus": "completed",
            })
    else:
        _enrich_client_log_rows(log_rows, old_payload, payload, merged=merged)
        audit_events = _inventory_audit_diff(old_payload, payload, with_identity=True)
        _record_warehouse_events(payload, audit_events, user.username)
    # Bound push-only lists before storing, so no client can grow state forever.
    trim_state_payload(payload)
    # Validate the stored blob BEFORE any DB write (log insert, orphan
    # prune, collection store): a rejected save must leave no event and
    # no side effect behind, not rely on session rollback alone.
    _probe = dict(payload)
    _probe["logs"] = []
    for _coll in _STATE_COLLECTIONS:
        _probe[_coll] = []
    try:
        _probe_raw = json.dumps(_probe, allow_nan=False)
    except ValueError:
        raise HTTPException(status_code=400, detail="مقدار عددی نامعتبر است (NaN یا بی‌نهایت)")
    if len(_probe_raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    # v71: part deletes go through the state save, so prune the image rows
    # whose part no longer exists in the saved payload — the image table
    # must never keep orphans for deleted parts.
    pruned_image_shas = []
    if isinstance(payload.get("parts"), list):
        pruned_image_shas = _prune_orphan_part_images(
            db, {str(p.get("id")) for p in payload["parts"]
                 if isinstance(p, dict) and p.get("id") is not None})
        # v3.5.0 Stage A: same for substitute rows — a deleted part must
        # not leave substitute pairs behind.
        _prune_orphan_part_substitutes(
            db, {str(p.get("id")) for p in payload["parts"]
                 if isinstance(p, dict) and p.get("id") is not None})
    # Warehouse logs go to their table in this same transaction; the
    # stored blob carries an empty list from now on.
    if log_mode == "replace":
        _replace_warehouse_logs(db, log_rows)
    elif payload.get("logs"):  # client appends + server audit events
        _insert_warehouse_logs(db, payload["logs"], dedupe=True)
    # Live-sync delta/scopes must be computed on the COMPLETE payload:
    # _store_state_collections empties batches/reservations/aggOrders
    # in place, and computing afterwards told every other client that
    # all of those rows were deleted (audit A1 phantom deletions).
    changed_scopes = _state_changed_scopes(
        old_payload, payload, is_restore,
        log_changed=bool(payload.get("logs")) or log_mode == "replace")
    state_changes = None if is_restore else _compute_state_changes(
        old_payload, payload)
    payload["logs"] = []
    _store_state_collections(db, payload)
    try:
        raw = json.dumps(payload, allow_nan=False)
    except ValueError:
        # Belt-and-braces behind _validate_state_payload: a non-finite
        # float must never be stored (it would brick GET /api/state).
        raise HTTPException(status_code=400, detail="مقدار عددی نامعتبر است (NaN یا بی‌نهایت)")
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")

    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    # Only the warehouse list records data changes (payload["logs"]); repeating
    # them in the user-activity trail made that list unreadable.
    version = state.version
    result = {"msg": "state updated", "version": version,
              "logsDropped": dropped_logs, "merged": bool(merged)}
    _op_record(db, op_id, user.username, op_kind, result, payload_hash=_op_hash)
    db.commit()
    if pruned_image_shas:
        _media_gc(db, pruned_image_shas)
    _record_state_rev(
        version, user.username, scopes=changed_scopes, full=is_restore,
        changes=state_changes)
    response.headers["X-State-Version"] = str(version)
    if merged:
        response.headers["X-State-Merged"] = "1"
    return result


def _apply_state_patch(old_payload: dict, patch: dict) -> dict:
    """Build the complete new payload from a partial patch (v3.8.2).

    patch = {"collections": {key: {"upsert": [rows], "delete": [ids],
             "order": [ids]}}, "values": {key: value},
             "deleteKeys": [keys], "logsAppend": [...],
             "logsReplace": [...]}
    Anything malformed raises 400; the result still goes through the
    full _apply_state_save validation, so a patch can never smuggle
    in a state a full save would reject.
    """
    if not isinstance(patch, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    payload = json.loads(json.dumps(old_payload))
    collections = patch.get("collections") or {}
    if not isinstance(collections, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    for key, ops in collections.items():
        if key not in _STATE_LIST_KEYS or key == "logs" \
                or not isinstance(ops, dict):
            raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        rows = payload.get(key)
        if not isinstance(rows, list):
            rows = []
        by_id = {}
        for row in rows:
            if isinstance(row, dict) and row.get("id") is not None:
                by_id.setdefault(str(row["id"]), row)
        delete = ops.get("delete") or []
        upsert = ops.get("upsert") or []
        order = ops.get("order")
        if not isinstance(delete, list) or not isinstance(upsert, list) \
                or (order is not None and not isinstance(order, list)):
            raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        delete_ids = {str(x) for x in delete}
        rows = [r for r in rows
                if not (isinstance(r, dict)
                        and str(r.get("id")) in delete_ids)]
        index = {str(r["id"]): i for i, r in enumerate(rows)
                 if isinstance(r, dict) and r.get("id") is not None}
        for row in upsert:
            if not isinstance(row, dict) or row.get("id") is None:
                raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
            ident = str(row["id"])
            if ident in index:
                rows[index[ident]] = row
            else:
                index[ident] = len(rows)
                rows.append(row)
        if order is not None:
            wanted = [str(x) for x in order]
            rank = {ident: i for i, ident in enumerate(wanted)}
            rows.sort(key=lambda r: rank.get(
                str(r.get("id")) if isinstance(r, dict) else "",
                len(wanted)))
        payload[key] = rows
    values = patch.get("values") or {}
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
    for key, value in values.items():
        if key in _STATE_LIST_KEYS or key in ("logsAppend", "logsReplace"):
            raise HTTPException(status_code=400, detail="ساختار ذخیرهٔ جزئی نامعتبر است")
        payload[key] = value
    for key in patch.get("deleteKeys") or []:
        if key not in _STATE_LIST_KEYS:
            payload.pop(key, None)
    for key in ("logsAppend", "logsReplace"):
        if isinstance(patch.get(key), list):
            payload[key] = patch[key]
    return payload


@app.patch("/api/state")
def patch_state(patch: dict, response: Response, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
                x_state_version: Optional[str] = Header(None), x_edit_token: Optional[str] = Header(None)):
    """Partial save: only changed rows travel over the wire.

    v3.8.20: a patch carrying bases (every changed row/value) is
    3-way merged against the current stored state inside the save
    transaction, so parallel editors no longer 409 on each other's
    unrelated work and never silently overwrite each other. A legacy
    patch without bases keeps exact-version CAS. An opId makes a
    retried save return the recorded result instead of applying
    twice. Same permissions, validation and audit as PUT, computed
    merged-vs-current."""
    mergeable = _patch_has_bases(patch) \
        and isinstance((patch or {}).get("baseVersion"), (str, int)) \
        and str((patch or {}).get("baseVersion")).isdigit() \
        and not isinstance((patch or {}).get("logsReplace"), list)
    current_user, state, old_payload = _begin_state_save(
        db, user, x_state_version, x_edit_token, allow_merge=mergeable)
    op_id = _clean_op_id((patch or {}).get("opId"))
    seen = _op_seen(db, op_id, user.username, "state_patch", payload={k: v for k, v in (patch or {}).items() if k != "opId"})
    if seen is not None:
        db.rollback()
        response.headers["X-State-Version"] = str(seen.get("version")
                                                   or state.version)
        return seen
    merged = mergeable and x_state_version != str(state.version)
    if mergeable:
        payload = _apply_state_patch_merged(old_payload, patch)
    else:
        payload = _apply_state_patch(old_payload, patch)
    return _apply_state_save(
        db, user, current_user, state, old_payload, payload, response,
        op_id=op_id, op_kind="state_patch", merged=merged,
        op_payload={k: v for k, v in (patch or {}).items()
                    if k != "opId"})


# ==== v3.8.23 audit fixes: integrity / domain / transitions / logs ====
# Every check below is new-or-worsened only: a violation that already
# exists unchanged in the stored state is grandfathered (the same
# pattern as the uniqueness checks), so a legacy database can always
# still save unrelated edits, while this save may not introduce or
# worsen a violation. Backup restores never reach here.
_STATE_VALUE_KEYS = frozenset({"boardsCategorySeeded"})
_MAX_QTY = 1000000000.0
_BATCH_STATUSES = ("wait", "done", "canc")
_RSV_STATUSES = ("active", "pending")


def _rows(payload, key):
    return [r for r in (payload.get(key) or []) if isinstance(r, dict)]


def _id_set(payload, key):
    return {str(r["id"]) for r in _rows(payload, key)
            if r.get("id") is not None}


def _num_or_none(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _state_violations(payload):
    """Set of (kind, identity...) violation tuples in one payload."""
    out = set()
    parts = _rows(payload, "parts")
    projects = _rows(payload, "projects")
    pallets = _rows(payload, "pallets")
    tree = _rows(payload, "tree")
    pal_groups = _rows(payload, "palGroups")
    prj_groups = _rows(payload, "prjGroups")
    items = _rows(payload, "prjItems")
    rsvs = _rows(payload, "reservations")
    batches = _rows(payload, "batches")
    aggs = _rows(payload, "aggOrders")
    part_ids = _id_set(payload, "parts")
    prj_ids = _id_set(payload, "projects")
    pallet_ids = _id_set(payload, "pallets")
    tree_ids = _id_set(payload, "tree")
    pal_group_ids = _id_set(payload, "palGroups")
    prj_group_ids = _id_set(payload, "prjGroups")
    item_by_id = {str(r["id"]): r for r in items if r.get("id") is not None}

    # Duplicate ids in every collection (count in identity: worsening
    # an existing duplicate is a new violation).
    for key in _STATE_LIST_KEYS:
        if key == "logs":
            continue
        counts = {}
        for r in _rows(payload, key):
            if r.get("id") is not None:
                counts[str(r["id"])] = counts.get(str(r["id"]), 0) + 1
            else:
                out.add(("noid", key, json.dumps(r, sort_keys=True,
                                                 default=str)[:200]))
        for ident, n in counts.items():
            if n > 1:
                out.add(("dupid", key, ident, n))

    def ref(kind, row, field, valid, required=False):
        v = row.get(field)
        if v is None or v == "":
            if required:
                out.add((kind, str(row.get("id")), ""))
            return
        if str(v) not in valid:
            out.add((kind, str(row.get("id")), str(v)))

    for p in parts:
        ref("part-pallet", p, "palletId", pallet_ids)
        ref("part-location", p, "locationId", tree_ids)
        q = _num_or_none(p.get("qty")) if p.get("qty") is not None else None
        if p.get("qty") is not None and (q is None or abs(q) > _MAX_QTY):
            out.add(("part-qty", str(p.get("id")), str(p.get("qty"))))
        price = p.get("price")
        if price is not None:
            pv = _num_or_none(price)
            if pv is None or pv < 0 or pv > 1e15:
                out.add(("part-price", str(p.get("id")), str(price)))
    # projectRef: prj:<project> exists and is unique; grp:<group> exists.
    ref_counts = {}
    for p in parts:
        r = p.get("projectRef")
        if r is None or r == "":
            continue
        if not isinstance(r, str) or ":" not in r:
            out.add(("part-projectref", str(p.get("id")), str(r)))
            continue
        kind, _, target = r.partition(":")
        if kind == "prj":
            if target not in prj_ids:
                out.add(("part-projectref", str(p.get("id")), r))
            ref_counts[r] = ref_counts.get(r, 0) + 1
        elif kind == "grp":
            if target not in prj_group_ids:
                out.add(("part-projectref", str(p.get("id")), r))
        else:
            out.add(("part-projectref", str(p.get("id")), r))
    for r, n in ref_counts.items():
        if n > 1:
            out.add(("projectref-dup", r, n))

    for pal in pallets:
        ref("pallet-group", pal, "groupId", pal_group_ids)
    # singlePart pallets: at most one distinct stock code inside.
    codes_by_pallet = {}
    for p in parts:
        if p.get("palletId"):
            code = str(p.get("stockCode") or "").strip().casefold()
            codes_by_pallet.setdefault(str(p["palletId"]), set()).add(
                code or ("id:" + str(p.get("id"))))
    for pal in pallets:
        if pal.get("singlePart"):
            codes = codes_by_pallet.get(str(pal.get("id")), set())
            if len(codes) > 1:
                out.add(("singlepart", str(pal.get("id")), len(codes)))
    for key, rows, valid in (("tree", tree, tree_ids),
                             ("palGroups", pal_groups, pal_group_ids),
                             ("prjGroups", prj_groups, prj_group_ids)):
        for r in rows:
            ref(key + "-parent", r, "parentId", valid)
    for pr in projects:
        ref("project-group", pr, "groupId", prj_group_ids)
        pp = pr.get("pbsParent")
        if isinstance(pp, dict):
            if pp.get("type") == "project" and str(pp.get("id")) not in prj_ids:
                out.add(("pbs-parent", str(pr.get("id")), str(pp.get("id"))))
            elif pp.get("type") == "node" and str(pp.get("id")) not in item_by_id:
                out.add(("pbs-parent", str(pr.get("id")), str(pp.get("id"))))
    for it in items:
        ref("item-prj", it, "prjId", prj_ids, required=True)
        # Manual/assembly/legacy name-only BOM rows legitimately have
        # no partId; a partId that IS present must exist (A2).
        if it.get("partId"):
            ref("item-part", it, "partId", part_ids)
        elif not (it.get("manual") or it.get("kind") == "assembly"
                  or it.get("name")):
            out.add(("item-part", str(it.get("id")), ""))
        parent_id = it.get("parentId")
        if parent_id:
            parent = item_by_id.get(str(parent_id))
            if parent is None or str(parent.get("prjId")) != str(it.get("prjId")):
                out.add(("item-parent", str(it.get("id")), str(parent_id)))
        q = _num_or_none(it.get("qty")) if it.get("qty") is not None else None
        if it.get("qty") is not None and (
                q is None or q < 1 or int(q) != q or q > _MAX_QTY):
            out.add(("item-qty", str(it.get("id")), str(it.get("qty"))))
    batch_keys = {(str(b.get("prjId")), str(b.get("code") or ""))
                  for b in batches}
    for r in rsvs:
        ref("rsv-prj", r, "prjId", prj_ids, required=True)
        ref("rsv-part", r, "partId", part_ids, required=True)
        if (str(r.get("prjId")), str(r.get("prodCode") or "")) not in batch_keys:
            out.add(("rsv-batch", str(r.get("id")),
                     str(r.get("prjId")), str(r.get("prodCode") or "")))
        q = _num_or_none(r.get("qty")) if r.get("qty") is not None else None
        if q is None or q <= 0 or q > _MAX_QTY:
            out.add(("rsv-qty", str(r.get("id")), str(r.get("qty"))))
        if r.get("status") not in _RSV_STATUSES:
            out.add(("rsv-status", str(r.get("id")), str(r.get("status"))))
    code_counts = {}
    for b in batches:
        ref("batch-prj", b, "prjId", prj_ids, required=True)
        code = str(b.get("code") or "").strip()
        if not code:
            out.add(("batch-code", str(b.get("id")), ""))
        else:
            norm = _serial_norm(code)
            code_counts[norm] = code_counts.get(norm, 0) + 1
        q = _num_or_none(b.get("qty")) if b.get("qty") is not None else None
        if q is None or q < 1 or int(q) != q or q > _MAX_QTY:
            out.add(("batch-qty", str(b.get("id")), str(b.get("qty"))))
        if b.get("status") not in _BATCH_STATUSES:
            out.add(("batch-status", str(b.get("id")), str(b.get("status"))))
    for norm, n in code_counts.items():
        if n > 1:
            out.add(("prodcode-dup", norm, n))
    agg_code_counts = {}
    for a in aggs:
        code = str(a.get("code") or "").strip()
        if code:
            norm = _serial_norm(code)
            agg_code_counts[norm] = agg_code_counts.get(norm, 0) + 1
        if a.get("status") not in _BATCH_STATUSES:
            out.add(("agg-status", str(a.get("id")), str(a.get("status"))))
        agg_items = a.get("items")
        if agg_items is not None and not isinstance(agg_items, list):
            out.add(("agg-items", str(a.get("id")), "shape"))
            continue
        for it in agg_items or []:
            if not isinstance(it, dict):
                out.add(("agg-items", str(a.get("id")), "shape"))
                continue
            if str(it.get("prjId")) not in prj_ids:
                out.add(("agg-item-prj", str(a.get("id")),
                         str(it.get("prjId"))))
            q = _num_or_none(it.get("qty")) if it.get("qty") is not None else None
            if q is None or q < 1 or int(q) != q or q > _MAX_QTY:
                out.add(("agg-item-qty", str(a.get("id")),
                         str(it.get("prjId")), str(it.get("qty"))))
            done = it.get("done")
            if done is not None:
                dv = _num_or_none(done)
                if dv is None or dv < 0 or (q is not None and dv > q):
                    out.add(("agg-item-done", str(a.get("id")),
                             str(it.get("prjId")), str(done)))
    for norm, n in agg_code_counts.items():
        if n > 1:
            out.add(("aggcode-dup", norm, n))
    return out


_VIOLATION_MESSAGES = {
    "dupid": "شناسهٔ تکراری در داده‌ها ثبت نمی‌شود",
    "noid": "ردیف بدون شناسه ثبت نمی‌شود",
    "part-pallet": "پالت انتخاب‌شده برای قطعه وجود ندارد",
    "part-location": "گروه انتخاب‌شده برای قطعه وجود ندارد",
    "part-qty": "مقدار موجودی قطعه معتبر نیست",
    "part-price": "قیمت قطعه معتبر نیست",
    "part-projectref": "پروژهٔ مرتبط قطعه وجود ندارد",
    "projectref-dup": "این پروژه قبلاً کد انبار یک قطعهٔ دیگر است",
    "pallet-group": "گروه پالت وجود ندارد",
    "singlepart": "این پالت فقط یک کد انبار می‌پذیرد",
    "tree-parent": "گروه والد وجود ندارد",
    "palGroups-parent": "گروه والد پالت وجود ندارد",
    "prjGroups-parent": "گروه والد پروژه وجود ندارد",
    "project-group": "گروه پروژه وجود ندارد",
    "pbs-parent": "والد زیرشاخه وجود ندارد",
    "item-prj": "پروژهٔ ردیف BOM وجود ندارد",
    "item-part": "قطعهٔ ردیف BOM وجود ندارد",
    "item-parent": "والد ردیف BOM در همان پروژه وجود ندارد",
    "item-qty": "تعداد در BOM باید عدد صحیح حداقل 1 باشد",
    "rsv-prj": "پروژهٔ رزرو وجود ندارد",
    "rsv-part": "قطعهٔ رزرو وجود ندارد",
    "rsv-batch": "سفارش تولید این رزرو وجود ندارد",
    "rsv-qty": "تعداد رزرو باید بیشتر از صفر باشد",
    "rsv-status": "وضعیت رزرو معتبر نیست",
    "batch-prj": "پروژهٔ سفارش تولید وجود ندارد",
    "batch-code": "کد تولید الزامی است",
    "batch-qty": "تعداد سفارش تولید باید عدد صحیح حداقل 1 باشد",
    "batch-status": "وضعیت سفارش تولید معتبر نیست",
    "prodcode-dup": "این کد تولید قبلاً استفاده شده است — کد جدیدی وارد کنید",
    "agg-status": "وضعیت سفارش تجمیعی معتبر نیست",
    "agg-items": "ساختار سفارش تجمیعی معتبر نیست",
    "agg-item-prj": "پروژهٔ سفارش تجمیعی وجود ندارد",
    "agg-item-qty": "تعداد سفارش تجمیعی باید عدد صحیح حداقل 1 باشد",
    "agg-item-done": "تعداد انجام‌شدهٔ سفارش تجمیعی معتبر نیست",
    "aggcode-dup": "کد سفارش تجمیعی تکراری است",
}


def _check_state_integrity(old_payload, new_payload):
    """Referential integrity + domain rules on the merged result.

    Covers delete-vs-create-child races for free: the merged payload
    is what is checked, inside BEGIN IMMEDIATE, so an orphan created
    by either side of a race is a new violation and conflicts."""
    old_violations = _state_violations(old_payload)
    new_violations = _state_violations(new_payload) - old_violations
    # Count-carrying violations (duplicate ids / duplicate codes):
    # shrinking a legacy duplicate is an improvement, not a new
    # violation; only a count above the old count is new.
    def _counted(v):
        return v[0] in ("dupid", "prodcode-dup", "aggcode-dup") \
            and isinstance(v[-1], int)
    old_counts = {}
    for v in old_violations:
        if _counted(v):
            old_counts[v[:-1]] = max(old_counts.get(v[:-1], 0), v[-1])
    new_violations = {v for v in new_violations
                      if not _counted(v)
                      or v[-1] > old_counts.get(v[:-1], 0)}
    if new_violations:
        kind = sorted(new_violations, key=lambda v: str(v))[0][0]
        raise HTTPException(
            status_code=400,
            detail=_VIOLATION_MESSAGES.get(
                kind, "داده‌های ارسالی با ساختار انبار سازگار نیست"))
    # Deleting a non-empty pallet / category / group orphans its
    # children, which the reference checks above already reject; a
    # deleted project/part with BOM rows, reservations or batches is
    # the same orphan shape. Nothing extra needed here.


def _check_batch_transitions(old_payload, new_payload, log_rows):
    """Production-order state machine on the merged result (A10).

    wait -> done/canc and canc -> wait (reopen) are the only moves;
    done is terminal. A reservation may only be created/increased
    for an open (wait) order, and an order may not close while it
    still holds reservations (release/consume them in the same save,
    as the UI does). A brand-new done order is the direct-consume
    flow and needs stock-out proof in the same save."""
    old_batches = {str(b["id"]): b for b in _rows(old_payload, "batches")
                   if b.get("id") is not None}
    new_batches = {str(b["id"]): b for b in _rows(new_payload, "batches")
                   if b.get("id") is not None}
    allowed = {("wait", "done"), ("wait", "canc"), ("canc", "wait")}
    out_proof = any(isinstance(r, dict) and r.get("action") == "out"
                    for r in (log_rows or []))
    for bid, nb in new_batches.items():
        ob = old_batches.get(bid)
        if ob is None:
            if nb.get("status") == "done" and not out_proof:
                raise HTTPException(
                    status_code=400,
                    detail="سفارش تکمیل‌شدهٔ جدید بدون کسر موجودی ثبت نمی‌شود")
            if nb.get("status") == "canc":
                raise HTTPException(
                    status_code=400,
                    detail="سفارش لغوشدهٔ جدید ثبت نمی‌شود")
            continue
        os_, ns = ob.get("status"), nb.get("status")
        if os_ != ns and os_ in _BATCH_STATUSES and ns in _BATCH_STATUSES \
                and (os_, ns) not in allowed:
            raise HTTPException(
                status_code=409,
                detail="تغییر وضعیت سفارش تولید از «%s» به «%s» مجاز نیست"
                       % (os_, ns))
    # Reservations only for open orders: created or increased rows.
    old_rsv = {str(r["id"]): r for r in _rows(old_payload, "reservations")
               if r.get("id") is not None}
    batch_by_key = {(str(b.get("prjId")), str(b.get("code") or "")): b
                    for b in new_batches.values()}
    for r in _rows(new_payload, "reservations"):
        batch = batch_by_key.get((str(r.get("prjId")),
                                  str(r.get("prodCode") or "")))
        if batch is None:
            continue  # orphan: integrity check reports it
        if batch.get("status") == "wait":
            continue
        prev = old_rsv.get(str(r.get("id")))
        if prev is None or (_num_or_none(r.get("qty")) or 0) \
                > (_num_or_none(prev.get("qty")) or 0) + 1e-9 \
                or str(prev.get("prodCode") or "") != str(r.get("prodCode") or ""):
            raise HTTPException(
                status_code=409,
                detail="برای سفارش بسته‌شده رزرو ثبت نمی‌شود؛ صفحه تازه شد، دوباره تلاش کنید")
    # Closing an order that still holds reservations (newly closed).
    rsv_keys = {(str(r.get("prjId")), str(r.get("prodCode") or ""))
                for r in _rows(new_payload, "reservations")}
    for bid, nb in new_batches.items():
        ob = old_batches.get(bid)
        if ob is not None and ob.get("status") == "wait" \
                and nb.get("status") in ("done", "canc") \
                and (str(nb.get("prjId")), str(nb.get("code") or "")) in rsv_keys:
            raise HTTPException(
                status_code=409,
                detail="این سفارش هنوز رزرو دارد؛ اول قطعات را کسر یا رزروها را آزاد کنید")


def _check_serial_details(old_payload, new_payload):
    """Serial identity rules beyond global uniqueness (A11).

    A serial row (by norm) may not move to another batch, change its
    part or unit; correction is retire + new. New serials must name
    an existing part, and active serials per part may not exceed
    batch qty x per-unit need of that stocked branch (per-unit from
    the PBS walk multiplier of the part's projectRef branch; when it
    cannot be derived, qty x BOM-row qty of the assembly row)."""
    def entries(payload):
        out = {}
        for b in _rows(payload, "batches"):
            for kind in ("serials", "retiredSerials"):
                for row in b.get(kind) or []:
                    if isinstance(row, dict) and row.get("serial"):
                        out.setdefault(_serial_norm(row["serial"]), []).append(
                            (str(b.get("id")), kind, row))
        return out
    old_e, new_e = entries(old_payload), entries(new_payload)
    part_ids = _id_set(new_payload, "parts")
    for norm, rows in new_e.items():
        for bid, kind, row in rows:
            prev = old_e.get(norm)
            if prev:
                pbid, _pkind, prow = prev[0]
                if pbid != bid:
                    raise HTTPException(
                        status_code=400,
                        detail="سریال نامبر به سفارش دیگری منتقل نمی‌شود")
                if str(prow.get("partId") or "") != str(row.get("partId") or "") \
                        or str(prow.get("unit") or "") != str(row.get("unit") or ""):
                    raise HTTPException(
                        status_code=400,
                        detail="مشخصات سریال نامبر تغییر نمی‌کند؛ برای اصلاح، سریال قبلی را بازنشسته و سریال جدید ثبت کنید")
            elif str(row.get("partId") or "") not in part_ids:
                raise HTTPException(
                    status_code=400,
                    detail="قطعهٔ سریال نامبر در انبار وجود ندارد")
    # Count cap per (batch, part): qty x per-unit.
    per_unit = {}
    ref_of_part = {}
    for p in _rows(new_payload, "parts"):
        ref = p.get("projectRef")
        if isinstance(ref, str) and ref.startswith("prj:"):
            ref_of_part[str(p.get("id"))] = ref[4:]
    # Per-unit need of a stocked branch inside a project: assembly row
    # qty, or direct-link qty, defaulting to 1.
    def branch_per_unit(prj_id, part_id):
        for it in _rows(new_payload, "prjItems"):
            if str(it.get("prjId")) == str(prj_id) \
                    and str(it.get("partId") or "") == str(part_id) \
                    and it.get("kind") == "assembly":
                q = _num_or_none(it.get("qty"))
                return int(q) if q and q >= 1 else 1
        sub_id = ref_of_part.get(str(part_id))
        for pr in _rows(new_payload, "projects"):
            if str(pr.get("id")) == str(sub_id):
                pp = pr.get("pbsParent")
                if isinstance(pp, dict) and pp.get("type") == "project" \
                        and str(pp.get("id")) == str(prj_id):
                    q = _num_or_none(pp.get("qty"))
                    return int(q) if q and q >= 1 else 1
        return 1
    old_counts = {}
    for b in _rows(old_payload, "batches"):
        for row in b.get("serials") or []:
            if isinstance(row, dict):
                k = (str(b.get("id")), str(row.get("partId") or ""))
                old_counts[k] = old_counts.get(k, 0) + 1
    for b in _rows(new_payload, "batches"):
        counts = {}
        for row in b.get("serials") or []:
            if isinstance(row, dict):
                k = str(row.get("partId") or "")
                counts[k] = counts.get(k, 0) + 1
        bq = _num_or_none(b.get("qty")) or 0
        for part_id, n in counts.items():
            cap = bq * branch_per_unit(b.get("prjId"), part_id)
            if n > cap and n > old_counts.get((str(b.get("id")), part_id), 0):
                raise HTTPException(
                    status_code=400,
                    detail="تعداد سریال‌ها از تعداد بردهای سفارش بیشتر است")
    # Changing another order's code onto an existing serial: the
    # uniqueness check grandfathered by (batch, norm); a code change
    # that creates the collision is new even when the serial is old.
    old_codes = {str(b["id"]): _serial_norm(b.get("code"))
                 for b in _rows(old_payload, "batches")
                 if b.get("id") is not None}
    serial_owner = {}
    for norm, rows in new_e.items():
        serial_owner[norm] = rows[0][0]
    for b in _rows(new_payload, "batches"):
        bid = str(b.get("id"))
        norm = _serial_norm(b.get("code"))
        owner = serial_owner.get(norm)
        if owner is not None and owner != bid \
                and old_codes.get(bid) != norm:
            raise HTTPException(
                status_code=400,
                detail="کد تولید با سریال نامبر یک سفارش دیگر یکسان است")


_LOG_ACTION_PERMS = {
    # action -> permission keys, any of which may append such a row
    "in": ("stock_io", "warehouse_full"),
    "out": ("stock_io", "warehouse_full", "project_orders"),
    "add": ("warehouse_full",),
    "delete": ("warehouse_full",),
    "edit": ("warehouse_full", "stock_io", "project_orders",
             "projects_full"),
}


def _check_client_log_rows(current_user, old_payload, new_payload, log_rows):
    """Client log rows must describe what this save actually did (A5).

    Stock in/out rows: qty/delta/sign must match the part's real qty
    change in this same save (summed per part). Rows claiming events
    the save did not perform (entity add/delete/edit with no matching
    diff, purchase/vendor/request kinds the server writes itself)
    are dropped, not stored — the server audit diff regenerates the
    true event. Permission per action is enforced for non-admins."""
    if not log_rows:
        return log_rows
    is_admin = bool(getattr(current_user, "is_admin", False))
    perms = _user_permissions(current_user) if not is_admin else {}
    old_parts = {str(p["id"]): p for p in _rows(old_payload, "parts")
                 if p.get("id") is not None}
    new_parts = {str(p["id"]): p for p in _rows(new_payload, "parts")
                 if p.get("id") is not None}
    # Real qty change per part.
    real_delta = {}
    for pid in set(old_parts) | set(new_parts):
        oq = _num_or_none((old_parts.get(pid) or {}).get("qty")) or 0.0
        nq = _num_or_none((new_parts.get(pid) or {}).get("qty")) or 0.0
        if pid not in old_parts:
            real_delta[pid] = nq
        elif pid not in new_parts:
            real_delta[pid] = -oq
        else:
            real_delta[pid] = nq - oq
    # Claimed stock movement per part from in/out rows.
    claimed = {}
    for row in log_rows:
        if not isinstance(row, dict):
            continue
        action = str(row.get("action") or "")
        if action in ("in", "out") and row.get("partId") is not None:
            pid = str(row["partId"])
            delta = _num_or_none(row.get("delta"))
            qty = _num_or_none(row.get("qty"))
            if delta is None and qty is not None:
                delta = qty if action == "in" else -qty
            if delta is None or qty is None or qty <= 0 \
                    or abs(abs(delta) - qty) > 1e-9 \
                    or (action == "in") != (delta > 0):
                raise HTTPException(
                    status_code=400,
                    detail="رکورد ورود/خروج با تغییر موجودی سازگار نیست")
            claimed[pid] = claimed.get(pid, 0.0) + delta
    for pid, total in claimed.items():
        if abs(total - real_delta.get(pid, 0.0)) <= 1e-9:
            continue
        # A part created and stocked out in one save: the row's own
        # qtyBefore->qtyAfter chain ending at the saved qty proves
        # the movement even though the part is new in this save.
        rows_pid = [r for r in log_rows if isinstance(r, dict)
                    and str(r.get("partId")) == pid
                    and r.get("action") in ("in", "out")]
        new_qty = _num_or_none((new_parts.get(pid) or {}).get("qty"))
        chain_ok = bool(rows_pid) and new_qty is not None and all(
            _num_or_none(r.get("qtyBefore")) is not None
            and _num_or_none(r.get("qtyAfter")) is not None
            and abs((_num_or_none(r.get("qtyAfter"))
                     - _num_or_none(r.get("qtyBefore")))
                    - (_num_or_none(r.get("delta")) or 0.0)) <= 1e-9
            for r in rows_pid) and abs(
                _num_or_none(rows_pid[-1].get("qtyAfter"))
                - new_qty) <= 1e-9
        if not chain_ok:
            raise HTTPException(
                status_code=400,
                detail="رکورد ورود/خروج با تغییر موجودی این ذخیره سازگار نیست")
    kept = []
    for row in log_rows:
        if not isinstance(row, dict):
            continue
        action = str(row.get("action") or "")
        action_type = str(row.get("actionType") or "")
        # Server-written kinds can never arrive from a client.
        if action_type.startswith(("purchase_", "vendor_", "part_request",
                                   "supply_request", "stocktake",
                                   "state_restore", "log_import")) \
                or action in ("part_request", "supply_request",
                              "restore"):
            continue
        if not is_admin and action in _LOG_ACTION_PERMS:
            if not any(perms.get(k) for k in _LOG_ACTION_PERMS[action]):
                raise HTTPException(
                    status_code=403,
                    detail="شما دسترسی ثبت این رویداد انبار را ندارید")
        # Entity events must match a real diff of that entity.
        entity_type = str(row.get("entityType") or "")
        entity_id = str(row.get("entityId") or "")
        if action in ("add", "delete") and entity_type in _STATE_LIST_KEYS \
                and entity_id:
            was = entity_id in _id_set(old_payload, entity_type)
            now = entity_id in _id_set(new_payload, entity_type)
            if action == "add" and (was or not now):
                continue
            if action == "delete" and (now or not was):
                continue
        # v3.8.42: in/out rows without partId cannot be verified
        # against a qty change — they used to stay appendable and
        # surface in part history by name, i.e. forgeable purchases.
        if not is_admin and action in ("in", "out") \
                and row.get("partId") is None:
            continue
        # Edit rows must match a real diff of that entity; a no-diff
        # edit row is a phantom spec-change entry (or forged).
        if action == "edit":
            _eid = str(row.get("partId") or entity_id or "")
            _etype = entity_type or ("parts" if row.get("partId") else "")
            if _etype in _STATE_LIST_KEYS and _eid:
                _old_e = next((r for r in _rows(old_payload, _etype)
                               if str(r.get("id")) == _eid), None)
                _new_e = next((r for r in _rows(new_payload, _etype)
                               if str(r.get("id")) == _eid), None)
                if _old_e is not None and _new_e is not None:
                    _skip = {"mouser", "lastStocktakeAt", "createdAt",
                             "updatedAt"}
                    _o = {k: v for k, v in _old_e.items()
                          if k not in _skip}
                    _n = {k: v for k, v in _new_e.items()
                          if k not in _skip}
                    if _o == _n:
                        continue
        kept.append(row)
    return kept


def _check_top_level_keys(old_payload, new_payload, is_restore,
                          is_admin=False):
    """Whitelist top-level state keys (A6): a save may not invent
    settings. Keys already stored (legacy/future backup) may stay;
    restores may carry them in."""
    if is_restore or is_admin:
        # Admins may carry future settings keys; the escape was
        # non-admin roles inventing settings (A6).
        return
    allowed = set(_STATE_LIST_KEYS) | set(_STATE_VALUE_KEYS) \
        | {"_meta", "logsAppend", "logsReplace"}
    for key in new_payload:
        if key in allowed or key in old_payload:
            continue
        raise HTTPException(
            status_code=400,
            detail="کلید ناشناخته در داده‌های انبار: «%s»" % key)
    seeded = new_payload.get("boardsCategorySeeded")
    if seeded is not None and not isinstance(seeded, bool):
        raise HTTPException(status_code=400,
                            detail="مقدار boardsCategorySeeded نامعتبر است")



def _check_delete_open_refs(db, old_payload, new_payload):
    """Deleting a part with an open purchase order, or a part/project
    with an open stock/supply request, orphans that work (A2)."""
    old_parts = _id_set(old_payload, "parts")
    new_parts = _id_set(new_payload, "parts")
    deleted_parts = old_parts - new_parts
    if deleted_parts:
        open_po = db.query(PurchaseOrder.id).filter(
            PurchaseOrder.part_id.in_(list(deleted_parts)),
            PurchaseOrder.status == "ordered").first()
        if open_po:
            raise HTTPException(
                status_code=400,
                detail="این قطعه سفارش خرید باز دارد؛ اول سفارش را ببندید یا لغو کنید")
    deleted_projects = _id_set(old_payload, "projects") \
        - _id_set(new_payload, "projects")
    if deleted_parts or deleted_projects:
        q = db.query(StockRequest.id).filter(
            StockRequest.status.in_(
                ("pending", "awaiting_approval", "added_to_purchase",
                 "ordered")))
        if deleted_parts:
            if q.filter(StockRequest.part_id.in_(
                    list(deleted_parts))).first():
                raise HTTPException(
                    status_code=400,
                    detail="برای این قطعه درخواست باز وجود دارد؛ اول درخواست را تعیین تکلیف کنید")
        if deleted_projects:
            if q.filter(StockRequest.project_id.in_(
                    list(deleted_projects))).first():
                raise HTTPException(
                    status_code=400,
                    detail="برای این پروژه درخواست باز وجود دارد؛ اول درخواست را تعیین تکلیف کنید")


def _check_project_delete_open_orders(old_payload: dict, new_payload: dict):
    """Reject a save that deletes a project while it still has an open order.

    Deleting such a project orphans its orders: the order page needs the
    project, so an orphaned order can neither be completed nor deleted.
    Only projects removed by THIS save are checked, and only against orders
    that are still in the new payload with a non-terminal status
    (anything but "done" / "canc"). The frontend blocks the delete first;
    this is defense in depth for API-level writes.
    """
    old_ids = {
        str(p["id"])
        for p in (old_payload.get("projects") or [])
        if isinstance(p, dict) and p.get("id") is not None
    }
    new_ids = {
        str(p["id"])
        for p in (new_payload.get("projects") or [])
        if isinstance(p, dict) and p.get("id") is not None
    }
    deleted = old_ids - new_ids
    if not deleted:
        return
    open_orders = {}
    for b in (new_payload.get("batches") or []):
        if not isinstance(b, dict):
            continue
        if str(b.get("prjId")) in deleted and b.get("status") not in ("done", "canc"):
            open_orders.setdefault(str(b.get("prjId")), []).append(str(b.get("code") or "?"))
    if not open_orders:
        return
    names = {
        str(p["id"]): str(p.get("name") or "")
        for p in (old_payload.get("projects") or [])
        if isinstance(p, dict) and p.get("id") is not None
    }
    first = next(iter(open_orders))
    codes = "، ".join(open_orders[first])
    raise HTTPException(
        status_code=400,
        detail=(
            f"پروژه «{names.get(first, '')}» سفارش باز دارد ({codes})؛ "
            "اول سفارش‌ها را تکمیل یا لغو کنید، بعد پروژه را حذف کنید"
        ),
    )

def _pallet_name_norm(name) -> str:
    """Pallet-name comparison: trimmed, single spaces, case-insensitive."""
    return " ".join(str(name or "").split()).casefold()

def _check_pallet_names_unique(old_payload: dict, new_payload: dict):
    """Reject a save that introduces a duplicate pallet name.

    Only names that are new or changed relative to the stored state are
    checked, so a warehouse that already has a duplicate (written before
    this rule existed) can still save — the UI offers a one-click merge
    for those instead of blocking every save.
    """
    old_names = {}
    for p in (old_payload.get("pallets") or []):
        if isinstance(p, dict) and p.get("id") is not None:
            old_names[str(p["id"])] = _pallet_name_norm(p.get("name"))
    by_name = {}
    for p in (new_payload.get("pallets") or []):
        if not isinstance(p, dict):
            continue
        name = _pallet_name_norm(p.get("name"))
        if not name:
            continue
        pid = str(p.get("id"))
        other = by_name.get(name)
        if other is not None and other != pid:
            if old_names.get(pid) != name or old_names.get(other) != name:
                raise HTTPException(
                    status_code=400,
                    detail=f"نام پالت «{str(p.get('name') or '').strip()}» تکراری است — نام پالت‌ها باید یکتا باشد")
        by_name[name] = pid

def _check_stock_codes_unique(old_payload: dict, new_payload: dict):
    """Reject a save that introduces a duplicate part stock code.

    Same new/changed-only pattern as the pallet-name check, so a warehouse
    that already has a duplicate (written before this rule existed) can
    still save. Empty codes are skipped: a part without a code is not a
    duplicate of another part without one.
    """
    # Codes compare case-insensitively (like pallet names): "V59-A" and
    # "v59-a" are the same code on the shelf.
    old_codes = {}
    for p in (old_payload.get("parts") or []):
        if isinstance(p, dict) and p.get("id") is not None:
            code = str(p.get("stockCode") or "").strip().casefold()
            if code:
                old_codes[str(p["id"])] = code
    by_code = {}
    for p in (new_payload.get("parts") or []):
        if not isinstance(p, dict):
            continue
        display = str(p.get("stockCode") or "").strip()
        code = display.casefold()
        if not code:
            continue
        pid = str(p.get("id"))
        other = by_code.get(code)
        if other is not None and other != pid:
            if old_codes.get(pid) != code or old_codes.get(other) != code:
                raise HTTPException(
                    status_code=400,
                    detail=f"کد انبار «{display}» تکراری است — کد انبار قطعه‌ها باید یکتا باشد")
        by_code[code] = pid


_SERIAL_NORM_TRANS = str.maketrans({
    **{chr(0x6F0 + i): str(i) for i in range(10)},   # Persian digits
    **{chr(0x660 + i): str(i) for i in range(10)},   # Arabic digits
    "\u064a": "\u06cc", "\u0649": "\u06cc",          # Arabic yeh -> Persian
    "\u0643": "\u06a9",                              # Arabic kaf -> Persian
    "\u200c": "",                                    # ZWNJ is not identity
})


def _serial_norm(value) -> str:
    """Board-serial comparison: trimmed, single spaces, case-insensitive,
    Persian/Arabic digits and letters folded to one form."""
    return " ".join(str(value or "").translate(_SERIAL_NORM_TRANS).split()).casefold()


def _batch_serial_entries(payload: dict):
    """Yield (batch_id, batch_code, kind, display, norm) for every board
    serial in a payload; kind is 'serials' or 'retiredSerials'.
    Raises 400 on a malformed serial list/entry."""
    for b in (payload.get("batches") or []):
        if not isinstance(b, dict):
            continue
        for kind in ("serials", "retiredSerials"):
            rows = b.get(kind)
            if rows is None:
                continue
            if not isinstance(rows, list):
                raise HTTPException(
                    status_code=400,
                    detail="ساختار سریال نامبرهای سفارش تولید نامعتبر است")
            for row in rows:
                if not isinstance(row, dict):
                    raise HTTPException(
                        status_code=400,
                        detail="ساختار سریال نامبرهای سفارش تولید نامعتبر است")
                display = str(row.get("serial") or "").strip()
                if not display or len(display) > 64:
                    raise HTTPException(
                        status_code=400,
                        detail="سریال نامبر برد نمی‌تواند خالی یا بلندتر از 64 نویسه باشد")
                yield (str(b.get("id")), str(b.get("code") or ""), kind,
                       display, _serial_norm(display))


def _check_board_serials_unique(old_payload: dict, new_payload: dict):
    """Item 11: a board serial is globally unique, forever.

    Rules enforced on every non-restore state save (the save already runs
    under BEGIN IMMEDIATE + state-version check, so this is race-safe):
    - no two board serials (active or retired, any order, any board)
      may be equal after normalisation;
    - a serial may equal its OWN order's production code, never another
      order's code;
    - a serial that was ever issued can never disappear: correcting or
      removing one moves it to the order's retiredSerials, and cancelling
      an order does not free its serials. Deleting an order that carries
      serials is therefore rejected too.
    Duplicates that already existed in the stored state (written before
    this rule) are grandfathered, same pattern as stock codes, so an old
    database can still save; only new/changed collisions are rejected.
    Backup restores never reach here (see _apply_state_save)."""
    old_entries = list(_batch_serial_entries(old_payload))
    new_entries = list(_batch_serial_entries(new_payload))
    old_norms = {norm for *_x, norm in old_entries}
    new_norms = {norm for *_x, norm in new_entries}
    vanished = old_norms - new_norms
    if vanished:
        gone = next(d for *_x, d, n in old_entries if n in vanished)
        raise HTTPException(
            status_code=400,
            detail=(f"سریال نامبر «{gone}» قبلاً صادر شده است و حذف نمی‌شود؛ "
                    "برای اصلاح، سریال قبلی باید در فهرست سریال‌های بازنشستهٔ "
                    "همان سفارش بماند تا هیچ‌وقت دوباره استفاده نشود"))
    old_counts = {}
    for *_x, norm in old_entries:
        old_counts[norm] = old_counts.get(norm, 0) + 1
    new_counts = {}
    for *_x, norm in new_entries:
        new_counts[norm] = new_counts.get(norm, 0) + 1
    for _bid, _code, _kind, display, norm in new_entries:
        if new_counts[norm] > 1 and new_counts[norm] > old_counts.get(norm, 0):
            raise HTTPException(
                status_code=400,
                detail=(f"سریال نامبر «{display}» تکراری است — سریال هر برد "
                        "باید در همهٔ سفارش‌های تولید یکتا باشد"))
    # Serial vs other orders' production codes (own code is allowed).
    code_owner = {}
    for b in (new_payload.get("batches") or []):
        if isinstance(b, dict) and b.get("code"):
            code_owner.setdefault(_serial_norm(b.get("code")), str(b.get("id")))
    old_pairs = {(bid, norm) for bid, _c, _k, _d, norm in old_entries}
    for bid, _code, _kind, display, norm in new_entries:
        owner = code_owner.get(norm)
        if owner is not None and owner != bid and (bid, norm) not in old_pairs:
            raise HTTPException(
                status_code=400,
                detail=(f"سریال نامبر «{display}» با کد تولید یک سفارش دیگر "
                        "یکسان است — سریال برد فقط می‌تواند با کد تولید "
                        "سفارش خودش یکسان باشد"))


def _check_stock_code_not_in_own_subtree_bom(old_payload: dict, new_payload: dict):
    """Reject a save that links a part as the stock code of a sub-branch
    whose own subtree BOM already contains that part (v69).

    A product can never be one of its own constituent parts: the blocked
    set is the sub-branch's own leaf BOM rows plus every descendant
    sub-branch's leaf BOM rows. Assembly rows are sub-branches, not parts
    (their partId is the branch's own stock code), so only non-assembly
    rows with a partId count. Only links that are new or changed relative
    to the stored state are checked, so a warehouse that already has such
    a link (written before this rule existed) can still save — the UI
    warns about it instead of blocking every save.
    """
    old_refs = {}
    for p in (old_payload.get("parts") or []):
        if isinstance(p, dict) and p.get("id") is not None:
            old_refs[str(p["id"])] = p.get("projectRef")
    # Parent project of each sub-project: pbsParent type 'project' names it
    # directly; type 'node' names the BOM row that links to it.
    row_owner = {}
    for row in (new_payload.get("prjItems") or []):
        if isinstance(row, dict) and row.get("id") is not None:
            row_owner[str(row["id"])] = row.get("prjId")
    parent_of = {}
    for pr in (new_payload.get("projects") or []):
        if not isinstance(pr, dict) or pr.get("id") is None:
            continue
        pp = pr.get("pbsParent")
        if not isinstance(pp, dict):
            continue
        if pp.get("type") == "project":
            parent_of[str(pr["id"])] = str(pp.get("id"))
        elif pp.get("type") == "node":
            owner = row_owner.get(str(pp.get("id")))
            if owner is not None:
                parent_of[str(pr["id"])] = str(owner)
    children = {}
    for child, parent in parent_of.items():
        children.setdefault(parent, []).append(child)

    def subtree_ids(root):
        out = {root}
        stack = [root]
        while stack:
            cur = stack.pop()
            for kid in children.get(cur, []):
                if kid not in out:
                    out.add(kid)
                    stack.append(kid)
        return out

    leaf_by_project = {}
    for row in (new_payload.get("prjItems") or []):
        if not isinstance(row, dict):
            continue
        if row.get("kind") == "assembly" or not row.get("partId"):
            continue
        leaf_by_project.setdefault(str(row.get("prjId")), set()).add(str(row["partId"]))

    names = {
        str(pr["id"]): str(pr.get("name") or "")
        for pr in (new_payload.get("projects") or [])
        if isinstance(pr, dict) and pr.get("id") is not None
    }
    for p in (new_payload.get("parts") or []):
        if not isinstance(p, dict):
            continue
        ref = p.get("projectRef")
        if not isinstance(ref, str) or not ref.startswith("prj:"):
            continue
        pid = str(p.get("id"))
        if old_refs.get(pid) == ref:
            continue  # Grandfathered link: not new or changed.
        parts_in_subtree = set()
        for proj_id in subtree_ids(ref[4:]):
            parts_in_subtree |= leaf_by_project.get(proj_id, set())
        if pid in parts_in_subtree:
            code = str(p.get("stockCode") or p.get("name") or "")
            raise HTTPException(
                status_code=400,
                detail=f"قطعه «{code}» جزو BOM زیرشاخهٔ «{names.get(ref[4:], '')}» است و نمی‌تواند کد انبار خود آن باشد")

    # v88 — the reverse direction: a new/changed leaf BOM row must not
    # introduce a part that is the stock code of the row's own project or
    # of any ancestor branch. (Linking the part as the stock code was
    # already rejected above; adding it as a leaf row inside its own BOM
    # was not.) Only new/changed rows are checked, so a warehouse that
    # already has such a row (written before this rule existed) can still
    # save — the UI warns about it instead of blocking every save.
    stock_code_of = {}
    for p in (new_payload.get("parts") or []):
        if not isinstance(p, dict):
            continue
        ref = p.get("projectRef")
        if isinstance(ref, str) and ref.startswith("prj:") and p.get("id") is not None:
            stock_code_of[ref[4:]] = str(p["id"])
    old_leaf_rows = {}
    for row in (old_payload.get("prjItems") or []):
        if not isinstance(row, dict) or row.get("id") is None:
            continue
        if row.get("kind") == "assembly" or not row.get("partId"):
            continue
        old_leaf_rows[str(row["id"])] = str(row["partId"])
    part_codes = {
        str(p["id"]): str(p.get("stockCode") or p.get("name") or "")
        for p in (new_payload.get("parts") or [])
        if isinstance(p, dict) and p.get("id") is not None
    }
    for row in (new_payload.get("prjItems") or []):
        if not isinstance(row, dict):
            continue
        if row.get("kind") == "assembly" or not row.get("partId"):
            continue
        pid = str(row["partId"])
        row_id = str(row["id"]) if row.get("id") is not None else None
        if row_id is not None and old_leaf_rows.get(row_id) == pid:
            continue  # Unchanged row: grandfathered.
        prj_id = str(row.get("prjId")) if row.get("prjId") is not None else None
        owner = None
        cur = prj_id
        seen = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            if stock_code_of.get(cur) == pid:
                owner = cur
                break
            cur = parent_of.get(cur)
        if owner is not None:
            raise HTTPException(
                status_code=400,
                detail=f"قطعه «{part_codes.get(pid, pid)}» کد انبار پروژهٔ «{names.get(owner, '')}» است و نمی‌تواند جزو BOM همان پروژه باشد")


def _check_sibling_names_unique(old_payload: dict, new_payload: dict):
    """Reject a save that creates two sibling categories/groups with the same name.

    The same name under a DIFFERENT parent is fine (e.g. "x" under A and
    "x" under B are unrelated). Only siblings (same parentId) must differ.
    Applies to the parts tree ("tree"), pallet groups ("palGroups") and
    project groups ("prjGroups").
    Only names that are new or changed relative to the stored state are
    checked, so a warehouse that already has a duplicate (written before
    this rule existed) can still save. Pre-existing duplicates are NOT
    offered a one-click merge: the UI has merge buttons for the parts
    tree and pallet groups, but the project-group merge function
    (mergeDuplicatePrjGroups) has no call site, so a duplicate project
    group has to be renamed by hand.
    """
    def _norm(name):
        return " ".join(str(name or "").split()).casefold()

    for key, label in (("tree", "گروه"), ("palGroups", "گروه پالت"), ("prjGroups", "گروه پروژه")):
        old_nodes = {}
        for n in (old_payload.get(key) or []):
            if isinstance(n, dict) and n.get("id") is not None:
                old_nodes[str(n["id"])] = (_norm(n.get("name")), n.get("parentId"))
        by_parent = {}
        for n in (new_payload.get(key) or []):
            if not isinstance(n, dict) or n.get("id") is None:
                continue
            nm = _norm(n.get("name"))
            if not nm:
                continue
            by_parent.setdefault(n.get("parentId"), {}).setdefault(nm, []).append(n)
        for parent, names in by_parent.items():
            for nm, nodes in names.items():
                if len(nodes) < 2:
                    continue
                changed = False
                for n in nodes:
                    old = old_nodes.get(str(n["id"]))
                    if old is None or old != (nm, parent):
                        changed = True
                        break
                if changed:
                    raise HTTPException(
                        status_code=400,
                        detail=f"نام {label} «{str(nodes[0].get('name') or '').strip()}» در این گروه تکراری است — نام زیرگروه‌ها در یک گروه باید یکتا باشد")


_PROJECT_NAME_LETTERS = {"ي": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه",
                         "أ": "ا", "إ": "ا", "آ": "ا", "ؤ": "و",
                         "ئ": "ی", "ٱ": "ا"}
_PROJECT_NAME_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "0123456789" * 2)


def _project_name_norm(name) -> str:
    """Project-name comparison (v63): mirror of the frontend searchNorm.

    Arabic ي/ك (and friends) fold to Persian, ZWNJ/ZWJ and other format
    chars, tatweel and diacritics are dropped, Persian/Arabic digits fold
    to Latin, whitespace collapses, case folds.
    """
    out = []
    for ch in str(name or ""):
        if ch in _PROJECT_NAME_LETTERS:
            out.append(_PROJECT_NAME_LETTERS[ch])
            continue
        code = ord(ch)
        if (0x200B <= code <= 0x200F or code == 0x0640
                or 0x064B <= code <= 0x065F or 0x06D6 <= code <= 0x06ED):
            continue
        out.append(ch)
    return " ".join("".join(out).translate(_PROJECT_NAME_DIGITS).split()).casefold()


def _project_level_key(project: dict, row_owner: dict | None = None) -> str:
    """Same-level key (v63, fixed): 'root' for a top-level project, else
    the PARENT PROJECT — resolved through pbsParent (type 'project' →
    that id; type 'node' → the project owning that BOM row, i.e. the
    prjId of the row with that id). Two sub-projects under the same
    parent project are the same level even when their pbsParent node
    row ids differ (each sub-branch has its own incoming row). A node
    row that cannot be resolved (orphan) keeps its literal node key."""
    parent = project.get("pbsParent") if isinstance(project, dict) else None
    if not parent:
        return "root"
    ptype = parent.get("type")
    pid = parent.get("id")
    if ptype == "project":
        return f"project:{pid}"
    if ptype == "node":
        owner = (row_owner or {}).get(str(pid)) if pid is not None else None
        if owner:
            return f"project:{owner}"
        return f"node:{pid}"
    return f"{ptype}:{pid}"


def _check_project_names_unique(old_payload: dict, new_payload: dict):
    """Reject a save that introduces a duplicate project name at the same
    level (v63, item C).

    Same new/changed-only pattern as the pallet/stock-code checks, so a
    warehouse that already has a duplicate (written before this rule)
    can still save. The same name under a DIFFERENT parent is fine
    (e.g. a top-level "برد Main" and one under "الکترونیک" are
    different levels). Comparison is normalized (_project_name_norm).
    A project's level is its PARENT PROJECT (see _project_level_key):
    two node-linked sub-projects of one parent project are the same
    level even when their incoming rows differ.
    """
    # Row id -> owning project, from both payloads (the new payload is
    # authoritative for structure; the old one covers rows it removed).
    row_owner = {}
    for payload in (old_payload, new_payload):
        for row in (payload.get("prjItems") or []):
            if (isinstance(row, dict) and row.get("id") is not None
                    and row.get("prjId") is not None):
                row_owner[str(row["id"])] = str(row["prjId"])
    old_names = {}
    for p in (old_payload.get("projects") or []):
        if isinstance(p, dict) and p.get("id") is not None:
            old_names[str(p["id"])] = (_project_name_norm(p.get("name")),
                                       _project_level_key(p, row_owner))
    by_level = {}
    for p in (new_payload.get("projects") or []):
        if not isinstance(p, dict) or p.get("id") is None:
            continue
        name = _project_name_norm(p.get("name"))
        if not name:
            continue
        key = _project_level_key(p, row_owner)
        pid = str(p.get("id"))
        others = by_level.setdefault(key, {}).setdefault(name, [])
        for other in others:
            if other != pid and (old_names.get(pid) != (name, key)
                                 or old_names.get(other) != (name, key)):
                raise HTTPException(
                    status_code=400,
                    detail=(f"نام پروژه «{str(p.get('name') or '').strip()}» "
                            "در این سطح تکراری است — نام پروژه‌ها در یک سطح "
                            "باید یکتا باشد"))
        if pid not in others:
            others.append(pid)


def _items_map(rows):
    out = {}
    for row in (rows or []):
        if isinstance(row, dict) and row.get("id") is not None:
            out[str(row.get("id"))] = row
    return out


def _fulfil_pending_only_rsv_change(old_rsvs, new_rsvs) -> bool:
    """True when reservation changes only activate pending rows.

    Identity is preserved: an existing row keeps id/prjId/partId/
    prodCode/createdAt/purpose/note; the only new row allowed is the
    active split twin fulfilPending creates, carrying the source
    pending row's createdAt/purpose. Rewriting a reservation's
    identity through this exception is not fulfilment (audit A6)."""
    def _group(rows):
        buckets = {}
        for r in (rows or []):
            if not isinstance(r, dict):
                continue
            key = (str(r.get("prjId") or ""), str(r.get("partId") or ""),
                   str(r.get("prodCode") or ""))
            buckets.setdefault(key, []).append(r)
        return buckets
    old_b, new_b = _group(old_rsvs), _group(new_rsvs)
    if set(old_b.keys()) != set(new_b.keys()):
        return False
    ident = ("prjId", "partId", "prodCode", "createdAt", "purpose", "note")
    for key, olds in old_b.items():
        news = new_b[key]
        def totals(rows):
            act = sum(_num_or_none(r.get("qty")) or 0 for r in rows
                      if r.get("status") != "pending")
            pen = sum(_num_or_none(r.get("qty")) or 0 for r in rows
                      if r.get("status") == "pending")
            return act, pen
        oa, op = totals(olds)
        na, np_ = totals(news)
        if abs((oa + op) - (na + np_)) > 1e-6 or np_ > op + 1e-6 \
                or na + 1e-6 < oa:
            return False
        old_by_id = {str(r.get("id")): r for r in olds}
        for r in news:
            prev = old_by_id.get(str(r.get("id")))
            if prev is not None:
                if any(str(prev.get(f) or "") != str(r.get(f) or "")
                       for f in ident):
                    return False
                if prev.get("status") == "active" \
                        and r.get("status") != "active":
                    return False
                if r.get("status") not in _RSV_STATUSES:
                    return False
            else:
                # Split twin: active, born from a pending row here.
                if r.get("status") != "active":
                    return False
                if not any(o.get("status") == "pending"
                           and str(o.get("createdAt") or "")
                           == str(r.get("createdAt") or "")
                           and str(o.get("purpose") or "")
                           == str(r.get("purpose") or "")
                           and str(r.get("note") or "")
                           in ("", str(o.get("note") or ""))
                           for o in olds):
                    return False
        new_ids = {str(r.get("id")) for r in news}
        for r in olds:
            if str(r.get("id")) not in new_ids \
                    and r.get("status") != "pending":
                return False  # only a merged-away pending row may vanish
    return True


def _check_state_permissions(current_user: User, old_payload: dict, new_payload: dict, log_rows=None):
    """Enforce granular per-section permissions on PUT /api/state diffs."""
    if getattr(current_user, "is_admin", False):
        return
    perms = _user_permissions(current_user)
    if perms.get("read_only"):
        raise HTTPException(status_code=403, detail="حساب شما فقط خواندنی است و اجازهٔ ویرایش ندارد")

    p_io = bool(perms.get("stock_io"))
    p_wh = bool(perms.get("warehouse_full"))
    p_ord = bool(perms.get("project_orders"))
    p_prj = bool(perms.get("projects_full"))

    # 0. Top-level values/settings: only the seeded flag may flip
    #    false->true for an editor; nothing else is writable (A6).
    value_keys = (set(old_payload) | set(new_payload)) \
        - set(_STATE_LIST_KEYS) - {"logsAppend", "logsReplace"}
    for key in value_keys:
        if old_payload.get(key) == new_payload.get(key):
            continue
        if key == "boardsCategorySeeded" \
                and not old_payload.get(key) \
                and new_payload.get(key) is True:
            continue
        raise HTTPException(
            status_code=403,
            detail="شما دسترسی تغییر تنظیمات انبار را ندارید")

    # 1. Categories, pallet groups, and pallets require full warehouse access.
    for key, label in (("tree", "دسته‌بندی قطعات"),
                       ("palGroups", "گروه‌های پالت"),
                       ("pallets", "پالت‌ها")):
        if (old_payload.get(key) or []) != (new_payload.get(key) or []):
            if not p_wh:
                raise HTTPException(
                    status_code=403,
                    detail=f"شما دسترسی لازم برای تغییر {label} را ندارید")

    # 2. Projects, project groups, and BOM/PBS require full project access.
    for key, label in (("prjGroups", "گروه‌های پروژه"),
                       ("projects", "پروژه‌ها"),
                       ("prjItems", "فهرست قطعات پروژه (BOM)")):
        if (old_payload.get(key) or []) != (new_payload.get(key) or []):
            if not p_prj:
                raise HTTPException(
                    status_code=403,
                    detail=f"شما دسترسی لازم برای تغییر {label} را ندارید")

    # 3. Orders & aggregated orders require project order permission.
    if (old_payload.get("aggOrders") or []) != (new_payload.get("aggOrders") or []):
        if not p_ord:
            raise HTTPException(
                status_code=403,
                detail="شما دسترسی لازم برای ثبت یا ویرایش سفارش تجمیعی را ندارید")
    if (old_payload.get("batches") or []) != (new_payload.get("batches") or []):
        if not p_ord:
            raise HTTPException(
                status_code=403,
                detail="شما دسترسی لازم برای سفارش‌گذاری یا ویرایش سفارشات پروژه را ندارید")

    # 4. Reservations require order permission (except pending->active auto-fulfil on stock-in).
    old_rsv = old_payload.get("reservations") or []
    new_rsv = new_payload.get("reservations") or []
    if old_rsv != new_rsv and not p_ord:
        if not (p_io and _fulfil_pending_only_rsv_change(old_rsv, new_rsv)):
            raise HTTPException(
                status_code=403,
                detail="شما دسترسی لازم برای تغییر رزروهای پروژه را ندارید")

    # 5. Parts: full warehouse access allows CRUD; stock_io allows qty/stock-in metadata;
    #    project_orders allows qty deduction during order consumption.
    old_parts = _items_map(old_payload.get("parts"))
    new_parts = _items_map(new_payload.get("parts"))
    if old_parts != new_parts and not p_wh:
        if set(old_parts.keys()) != set(new_parts.keys()):
            raise HTTPException(
                status_code=403,
                detail="شما دسترسی افزودن یا حذف قطعه را ندارید — نیاز به دسترسی کامل بخش انبار دارید")
        if p_io:
            # No price: a stock-in no longer sets the part price
            # (v3.8.12), so a standalone price edit is not stock I/O.
            allowed_part_fields = {"qty", "source", "buyDate", "updatedAt"}
        elif p_ord:
            allowed_part_fields = {"qty", "updatedAt"}
        else:
            allowed_part_fields = set()
        for pid, op in old_parts.items():
            np = new_parts[pid]
            if op == np:
                continue
            changed = {k for k in (set(op.keys()) | set(np.keys())) if op.get(k) != np.get(k)}
            if not changed.issubset(allowed_part_fields):
                raise HTTPException(
                    status_code=403,
                    detail="شما دسترسی ویرایش مشخصات قطعه را ندارید")
            oq = _num_or_none(op.get("qty")) or 0.0
            nq = _num_or_none(np.get("qty")) or 0.0
            if not p_io and p_ord and nq > oq + 1e-9:
                # Project orders may only deduct stock quantity, never increase stock.
                raise HTTPException(
                    status_code=403,
                    detail="ثبت ورود موجودی نیازمند دسترسی ورود و خروجی قطعه است")
            if abs(nq - oq) > 1e-9:
                # A qty move needs its in/out log row in this save;
                # project_orders additionally needs consume context
                # (a reservation released into consumption, or an
                # order completing) — a bare deduction is stock I/O.
                want = "in" if nq > oq else "out"
                proof = [r for r in (log_rows or [])
                         if isinstance(r, dict)
                         and r.get("action") == want
                         and str(r.get("partId")) == str(pid)]
                if not proof:
                    raise HTTPException(
                        status_code=403,
                        detail="تغییر موجودی بدون رکورد ورود/خروج ثبت نمی‌شود")
                if not p_io and p_ord:
                    old_rsv_qty = sum(
                        _num_or_none(r.get("qty")) or 0
                        for r in _rows(old_payload, "reservations")
                        if str(r.get("partId")) == str(pid))
                    new_rsv_qty = sum(
                        _num_or_none(r.get("qty")) or 0
                        for r in _rows(new_payload, "reservations")
                        if str(r.get("partId")) == str(pid))
                    old_b = {str(b.get("id")): b
                             for b in _rows(old_payload, "batches")}
                    completing = any(
                        b.get("status") == "done" and (
                            str(b.get("id")) not in old_b
                            or old_b[str(b.get("id"))].get("status") != "done")
                        for b in _rows(new_payload, "batches"))
                    if old_rsv_qty - new_rsv_qty < (oq - nq) - 1e-9 \
                            and not completing:
                        raise HTTPException(
                            status_code=403,
                            detail="کسر موجودی سفارش تولید باید با مصرف رزرو همان سفارش همراه باشد")
            if p_io and not p_wh and (
                    op.get("source") != np.get("source")
                    or op.get("buyDate") != np.get("buyDate")) \
                    and nq <= oq + 1e-9:
                raise HTTPException(
                    status_code=403,
                    detail="تأمین‌کننده و تاریخ خرید فقط همراه ورود موجودی تغییر می‌کند")

    # 6. Reordering rows is an edit of that section (A6): the parts
    #    map comparison above cannot see order, so check it directly.
    if not p_wh:
        old_order = [str(p.get("id")) for p in _rows(old_payload, "parts")]
        new_order = [str(p.get("id")) for p in _rows(new_payload, "parts")]
        common = set(old_order) & set(new_order)
        if [i for i in old_order if i in common] \
                != [i for i in new_order if i in common]:
            raise HTTPException(
                status_code=403,
                detail="شما دسترسی تغییر ترتیب قطعات را ندارید")


def check_edit_permission(db: Session, username: str) -> User:
    # Called after BEGIN IMMEDIATE: revocation cannot race this write.
    current = db.query(User).filter_by(username=username).first()
    if not current:
        raise HTTPException(status_code=403, detail="حساب شما اجازهٔ ویرایش ندارد")
    perms = _user_permissions(current)
    if not current.is_admin and perms.get("read_only"):
        raise HTTPException(status_code=403, detail="حساب شما فقط خواندنی است و اجازهٔ ویرایش ندارد")
    return current


def check_permission(db: Session, username: str, perm_key: str) -> User:
    current = check_edit_permission(db, username)
    if current.is_admin:
        return current
    perms = _user_permissions(current)
    if not perms.get(perm_key):
        title = _PERM_TITLES.get(perm_key, perm_key)
        raise HTTPException(
            status_code=403,
            detail=f"حساب شما دسترسی «{title}» را ندارد")
    return current


def _require_admin_fresh(db, username):
    """Re-read admin rights inside the write transaction (v3.8.20).

    require_admin/user.is_admin come from the session snapshot; a just
    revoked admin must not land an in-flight purchase/vendor write.
    Call only after BEGIN IMMEDIATE so revocation cannot race it."""
    current = db.query(User).filter_by(username=username).first()
    if not current or not current.is_admin:
        raise HTTPException(status_code=403,
                            detail="فقط ادمین می‌تواند این کار را انجام دهد")
    return current


def _finite_number(value, label, lo=None, hi=None, integer=False):
    """Strict bounded number from a request body (audit A9).

    Rejects bool, NaN/Infinity (numeric or string form) and values
    outside [lo, hi] BEFORE anything is stored — a poisoned row used
    to 500 the whole purchase section afterwards."""
    if isinstance(value, bool) or value is None:
        raise HTTPException(status_code=400, detail=label)
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=label)
    if not math.isfinite(f):
        raise HTTPException(status_code=400, detail=label)
    if integer and int(f) != f:
        raise HTTPException(status_code=400, detail=label)
    if lo is not None and f < lo:
        raise HTTPException(status_code=400, detail=label)
    if hi is not None and f > hi:
        raise HTTPException(status_code=400, detail=label)
    return f


def _op_payload_hash(payload):
    if payload is None:
        return None
    try:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                         default=str)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean_op_id(value) -> str:
    """Bound an idempotency key; anything else means 'no key'."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > 128:
        return ""
    if not all(c.isalnum() or c in "._~-" for c in value):
        return ""
    return value


def _op_seen(db, op_id, username, kind, payload=None):
    """Recorded result dict for an already-applied mutation, else None."""
    if not op_id:
        return None
    row = db.query(MutationOp).filter(MutationOp.op_id == op_id).first()
    if not row:
        return None
    if row.username != username or row.kind != kind:
        raise HTTPException(
            status_code=409,
            detail="شناسهٔ عملیات تکراری است؛ صفحه را بازخوانی کنید و دوباره تلاش کنید")
    try:
        result = json.loads(row.result_json or "{}")
    except (TypeError, ValueError):
        result = {}
    # Same op id, different payload: not a retry — a collision the
    # caller must hear about instead of silently replaying (A20).
    want_hash = _op_payload_hash(payload)
    if want_hash and isinstance(result, dict) \
            and result.get("_payloadHash") \
            and result["_payloadHash"] != want_hash:
        raise HTTPException(
            status_code=409,
            detail="شناسهٔ عملیات با محتوای دیگری قبلاً استفاده شده است؛ صفحه را بازخوانی کنید")
    if isinstance(result, dict):
        result = {k: v for k, v in result.items()
                  if k != "_payloadHash"}
    if isinstance(result, dict):
        result = dict(result)
        result["idempotentReplay"] = True
        return result
    return {"ok": True, "idempotentReplay": True}


def _op_record(db, op_id, username, kind, result, payload=None, payload_hash=None):
    if not op_id:
        return
    stored = dict(result) if isinstance(result, dict) else {"ok": True}
    payload_hash = payload_hash or _op_payload_hash(payload)
    if payload_hash:
        stored["_payloadHash"] = payload_hash
    db.add(MutationOp(op_id=op_id, username=username, kind=kind,
                      result_json=json.dumps(stored, ensure_ascii=False),
                      created_at=datetime.utcnow()))


def _op_begin(db, payload, username, kind):
    op_id = _clean_op_id((payload or {}).get("opId"))
    op_payload = {k: v for k, v in (payload or {}).items()
                  if k != "opId"}
    seen = _op_seen(db, op_id, username, kind, payload=op_payload)
    return op_id, op_payload, seen


def _maintenance_lock_row(db):
    """Active exclusive-maintenance row (restore), or None."""
    now = datetime.utcnow()
    row = (db.query(Lock).filter(Lock.resource == "maintenance")
           .order_by(Lock.id.desc()).first())
    if row and row.expires_at and row.expires_at > now:
        return row
    return None


def _check_no_maintenance(db, username, token):
    """Block ordinary writes while a restore holds maintenance.

    The restore owner (same user + edit token) passes, so its own
    multi-call JSON restore flow still works. Callers must already be
    inside BEGIN IMMEDIATE: the check and the write are then atomic
    against the restore acquiring maintenance."""
    row = _maintenance_lock_row(db)
    if row and not (row.user == username and token and row.token == token):
        raise HTTPException(
            status_code=423,
            detail="بازیابی پشتیبان در حال انجام است؛ چند لحظه دیگر دوباره تلاش کنید")


def _acquire_maintenance(db, username, token, hours=2):
    """Take exclusive maintenance (restore) inside a write txn.

    The row's token is the owner's edit token, so the owner's own
    restore calls pass _check_no_maintenance and everyone else's
    writes are refused 423 until release/expiry. Re-acquiring as the
    same owner just extends it."""
    now = datetime.utcnow()
    for stale in db.query(Lock).filter(Lock.resource == "maintenance").all():
        if not stale.expires_at or stale.expires_at <= now:
            db.delete(stale)
    db.flush()
    row = _maintenance_lock_row(db)
    if row:
        if row.user == username and token and row.token == token:
            row.expires_at = now + timedelta(hours=hours)
            return row
        raise HTTPException(
            status_code=423,
            detail="بازیابی پشتیبان دیگری در حال انجام است؛ چند لحظه دیگر دوباره تلاش کنید")
    row = Lock(resource="maintenance", user=username, token=token or "",
               expires_at=now + timedelta(hours=hours))
    db.add(row)
    db.flush()
    return row


def _maintenance_ownership(db, username, token):
    """Restore endpoints require maintenance ownership (A14).

    Inside BEGIN IMMEDIATE: another owner's maintenance refuses;
    the owner passes (returns None); with no maintenance active the
    caller acquires it and must release the returned token before
    commit, so a direct restore call is still exclusive."""
    row = _maintenance_lock_row(db)
    if row:
        if row.user == username and token and row.token == token:
            return None
        raise HTTPException(
            status_code=423,
            detail="بازیابی پشتیبان دیگری در حال انجام است؛ چند لحظه دیگر دوباره تلاش کنید")
    acquired = token or secrets.token_urlsafe(18)
    _acquire_maintenance(db, username, acquired)
    return acquired


def _release_maintenance(db, username, token):
    db.query(Lock).filter(Lock.resource == "maintenance",
                          Lock.user == username,
                          Lock.token == (token or "")).delete(
                              synchronize_session=False)


def owned_lock(db: Session, resource: str, username: str, token: Optional[str]):
    """Validate a per-tab edit capability token (v3.8.20).

    Many users/tabs may hold edit rows at once; the token must belong
    to this user and be unexpired. Exclusion is provided by each
    write transaction + merge/CAS checks, not by this row."""
    if not token:
        raise HTTPException(status_code=409, detail="Edit session expired or not owned; acquire a new lock and reload")
    lock = (db.query(Lock)
            .filter(Lock.resource == resource, Lock.user == username,
                    Lock.token == token)
            .first())
    if (not lock or not lock.expires_at
            or lock.expires_at <= datetime.utcnow()):
        raise HTTPException(status_code=409, detail="Edit session expired or not owned; acquire a new lock and reload")
    return lock


# A32: the lock resource is a path parameter, but only "edit" is ever
# enforced or used — the frontend calls /api/lock/edit (acquire, renew,
# release) and nothing else (verified by grepping app/frontend). An
# arbitrary resource used to create a Lock row for any name; unknown
# resources are 404 before any DB write.
_LOCK_RESOURCES = frozenset({"edit"})


def _require_known_lock_resource(resource: str):
    if resource not in _LOCK_RESOURCES:
        raise HTTPException(status_code=404, detail="منبع قفل نامشخص است")


@app.post("/api/lock/{resource}")
def acquire_lock(resource: str, db: Session = Depends(get_db),
                 user: AuthUser = Depends(require_session),
                 x_device_id: Optional[str] = Header(None),
                 x_tab_id: Optional[str] = Header(None)):
    """Enter edit mode (v3.8.20: per-tab capability, never exclusive).

    Every user/tab gets its own token row; parallel editing is made
    safe by transactional endpoints and the 3-way state merge, so
    nobody is told "locked by another user" any more. Re-acquiring
    from the same tab returns the same token (v88 lesson: replacing
    it killed that tab's session); a legacy client without a tab id
    reuses its user's newest row, as before."""
    _require_known_lock_resource(resource)
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    current_user = check_edit_permission(db, user.username)
    _check_no_maintenance(db, user.username, None)
    now = datetime.utcnow()
    device_id = _clean_client_id(x_device_id) or getattr(user, "device_id", "") or ""
    tab_id = _clean_client_id(x_tab_id) or getattr(user, "tab_id", "") or ""
    # Sweep expired rows for this resource (reaper also does this).
    for stale in (db.query(Lock).filter(Lock.resource == resource).all()):
        if not stale.expires_at or stale.expires_at <= now:
            db.delete(stale)
    db.flush()
    mine = (db.query(Lock)
            .filter(Lock.resource == resource, Lock.user == user.username)
            .order_by(Lock.id.desc()).all())
    existing = None
    if tab_id:
        existing = next((r for r in mine if (r.tab_id or "") == tab_id), None)
    elif mine:
        existing = mine[0]
    perms = _user_permissions(current_user)
    if existing:
        if device_id and not existing.device_id:
            existing.device_id = device_id
        if tab_id and not existing.tab_id:
            existing.tab_id = tab_id
        result = {"msg": "locked", "resource": resource, "user": user.username,
                  "expires_at": existing.expires_at.isoformat(),
                  "token": existing.token,
                  "can_edit": bool(current_user.is_admin or not perms.get("read_only", True)),
                  "permissions": perms}
        db.commit()
        return result
    lock = Lock(resource=resource, user=user.username,
                token=secrets.token_urlsafe(32),
                device_id=device_id, tab_id=tab_id,
                expires_at=now + timedelta(seconds=LOCK_TTL))
    db.add(lock)
    detail = ("ورود به حالت ویرایش (اجازهٔ تغییر داده‌ها)" if resource == "edit"
              else f"قفل «{resource}» گرفته شد")
    if tab_id:
        detail += " — تب: " + tab_id[:12]
    db.add(Log(user=user.username, action_type="lock_acquire", details=detail))
    result = {"msg": "locked", "resource": resource, "user": user.username,
              "expires_at": lock.expires_at.isoformat(), "token": lock.token,
              "can_edit": bool(current_user.is_admin or not perms.get("read_only", True)),
              "permissions": perms}
    db.commit()
    prune_history(db)
    return result


@app.post("/api/lock/{resource}/renew")
def renew_lock(resource: str, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
               x_edit_token: Optional[str] = Header(None)):
    _require_known_lock_resource(resource)
    db.execute(text("BEGIN IMMEDIATE"))
    check_edit_permission(db, user.username)
    lock = owned_lock(db, resource, user.username, x_edit_token)
    lock.expires_at = datetime.utcnow() + timedelta(seconds=LOCK_TTL)
    result = {"msg": "renewed", "expires_at": lock.expires_at.isoformat()}
    db.commit()
    return result

# ==== User management (admin only) ====
# (require_admin lives near require_session above: the license endpoints
# need it as a default argument at definition time.)

# ==== GitHub Releases updater (admin only) ====
UPDATE_CACHE_SECONDS = 600
UPDATE_MAX_ASSET_BYTES = 200 * 1024 * 1024
_UPDATE_CACHE = {}
_UPDATE_CACHE_LOCK = threading.Lock()
_UPDATE_STOP = threading.Event()
_UPDATE_DIR = os.path.join(os.path.dirname(APP_DIR), "_updates")
_VERSION_FILE = os.path.join(APP_DIR, "version.json")


def _local_version_info():
    try:
        with open(_VERSION_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return {"version": str(data.get("version") or "0.0.0"),
                "label": str(data.get("label") or ""),
                "backupVersion": int(data.get("backupVersion") or 0),
                "shell": int(data.get("shell") or 0)}
    except Exception:
        return {"version": "0.0.0", "label": "", "backupVersion": 0, "shell": 0}


def _ver_tuple(value):
    text = re.sub(r"^v", "", str(value or "").strip().lower())
    nums = [int(x) for x in re.findall(r"\d+", text)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _parse_repo_url(value):
    text = str(value or "").strip().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    m = re.fullmatch(r"(?:https://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/.*)?", text)
    if not m:
        raise HTTPException(status_code=400,
                            detail="لینک معتبر گیتهاب بدهید، مثل https://github.com/owner/repo")
    return m.group(1), m.group(2)


def _repo_identity(value):
    """owner/repo of a link, lowercased; None when it is empty or invalid."""
    try:
        owner, repo = _parse_repo_url(value)
    except HTTPException:
        return None
    return (owner + "/" + repo).lower()


def _clear_latest_release(row):
    """Forget the release GitHub reports for the configured repo."""
    row.latest_version = ""
    row.latest_tag = ""
    row.latest_name = ""
    row.latest_notes = ""
    row.latest_asset = ""
    row.latest_size = 0
    row.latest_published = ""


def _delete_stale_prepared_bat(row):
    """Delete the install-<tag>.bat of a prepared installer being cleared.

    v89 (A19 residual): clearing the prepared state must also remove the
    installer script itself from _updates/, or it stays downloadable by
    exact tag via /api/update/script/{tag}. Only the one file the app
    itself writes for this tag is touched: the name is rebuilt from the
    cleared prepared_tag through _safe_tag (the same derivation
    prepare_update uses), so a stored prepared_file can never smuggle a
    path or a different name in, and no glob over the directory is ever
    used — the downloaded zip and every other file stay untouched.
    Best-effort: a missing file or a delete failure is logged and never
    fails the update check.
    """
    tag = (getattr(row, "prepared_tag", "") or "").strip()
    if not tag:
        return
    name = "install-%s.bat" % _safe_tag(tag)
    stored = (getattr(row, "prepared_file", "") or "").strip()
    if stored and stored != name:
        # The stored file name does not match the tag it claims to belong
        # to: leave it alone rather than guessing which file is stale.
        return
    try:
        os.remove(os.path.join(_UPDATE_DIR, name))
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"[update] could not delete stale installer {name}: {exc!r}")


def _reset_update_result(row, status=""):
    """Drop every stored result of an earlier check.

    Called when the repo link changes: the badge, the prepared installer and
    the auto-check timer all describe the old repo and must start over.
    """
    row.last_check_at = None
    row.last_status = status
    row.last_error = ""
    _clear_latest_release(row)
    row.last_notified_tag = ""
    _delete_stale_prepared_bat(row)
    row.prepared_tag = ""
    row.prepared_file = ""


_UPDATE_HTTP_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "Inventory-Update-Check/1.0",
    "Cache-Control": "no-cache"}

# Returned by _http_get for HTTP 304: the caller already holds the answer.
_NOT_MODIFIED = object()

# A release manifest / release JSON is small; never hold more than this in
# memory for one GET (the asset download streams to disk separately).
_HTTP_GET_MAX_BYTES = 10 * 1024 * 1024


class _CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-check every redirect hop against the update allow-list.

    GitHub release downloads legitimately redirect (github.com ->
    objects.githubusercontent.com), so redirects cannot be refused outright;
    each hop must still land on a GitHub host or the request is refused.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed_update_url(newurl):
            raise urllib.error.HTTPError(
                newurl, 403, "redirect to untrusted host blocked", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_open(url, timeout=12, headers=None):
    """Open a GET request — the one place the updater touches the network.

    The redirect handler re-checks every hop against the allow-list; the
    final URL is checked again here, so a response that arrives from a
    non-GitHub host by any other path is refused too. A response that never
    redirected keeps its requested URL, so api.github.com still works even
    though it is not on the download allow-list.
    """
    merged = dict(_UPDATE_HTTP_HEADERS)
    merged.update(headers or {})
    opener = urllib.request.build_opener(_CheckedRedirectHandler())
    resp = opener.open(urllib.request.Request(url, headers=merged),
                       timeout=timeout)
    geturl = getattr(resp, "geturl", None)
    final = geturl() if callable(geturl) else None
    if final and str(final) != str(url) and not _allowed_update_url(final):
        try:
            resp.close()
        except Exception:
            pass
        raise urllib.error.HTTPError(final, 403, "redirect to untrusted host blocked", {}, None)
    return resp


def _http_get(url, timeout=12, headers=None, meta=None):
    """GET a URL as bytes, or _NOT_MODIFIED on HTTP 304.

    `meta`, when given, receives the response `etag` / `modified` so the next
    check can ask GitHub whether the release changed at all.
    """
    try:
        resp = _http_open(url, timeout=timeout, headers=headers)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return _NOT_MODIFIED
        raise
    with resp:
        hdrs = getattr(resp, "headers", None)
        if meta is not None and hdrs is not None:
            meta["etag"] = hdrs.get("ETag") or ""
            meta["modified"] = hdrs.get("Last-Modified") or ""
        if getattr(resp, "status", None) == 304:
            return _NOT_MODIFIED
        data = resp.read(_HTTP_GET_MAX_BYTES + 1)
        if len(data) > _HTTP_GET_MAX_BYTES:
            raise HTTPException(status_code=413, detail="پاسخ دریافتی بیش از حد مجاز است (حداکثر 10 مگابایت)")
        return data


_UPDATE_HOSTS = ("github.com",)
_UPDATE_HOST_SUFFIXES = (".githubusercontent.com",)


def _allowed_update_url(url):
    """Only GitHub may be asked for a release file or its manifest.

    The URL comes from JSON a third party controls, so it is checked before
    a single byte is requested.
    """
    try:
        parts = urllib.parse.urlparse(str(url or ""))
    except Exception:
        return False
    if parts.scheme != "https" or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host in _UPDATE_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in _UPDATE_HOST_SUFFIXES)


def _remove_quiet(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _http_download(url, dest, max_bytes, timeout=60):
    """Stream a URL straight to disk, never holding more than one chunk.

    Returns the bytes written. Raises HTTPException 413 when the file is
    (or claims to be) bigger than `max_bytes`; a partial file is removed.
    """
    try:
        resp = _http_open(url, timeout=timeout)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="دانلود ممکن نشد: " + str(exc)[:200])
    total = 0
    too_big = False
    with resp:
        hdrs = getattr(resp, "headers", None)
        declared = hdrs.get("Content-Length") if hdrs else None
        try:
            declared = int(declared) if declared not in (None, "") else None
        except (TypeError, ValueError):
            declared = None
        if declared is not None and declared > max_bytes:
            raise HTTPException(status_code=413, detail="حجم فایل آپدیت بیش از حد مجاز است")
        try:
            with open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        too_big = True
                        break
                    fh.write(chunk)
        except HTTPException:
            _remove_quiet(dest)
            raise
        except Exception as exc:
            _remove_quiet(dest)
            raise HTTPException(status_code=502, detail="دانلود ممکن نشد: " + str(exc)[:200])
    if too_big:
        _remove_quiet(dest)
        raise HTTPException(status_code=413, detail="حجم فایل آپدیت بیش از حد مجاز است")
    return total


def _update_config_row(db, create=True):
    row = db.query(UpdateConfig).filter(UpdateConfig.id == 1).first()
    if row is None and create:
        row = UpdateConfig(id=1)
        db.add(row)
        db.commit()
    return row


def _update_config_payload(db):
    row = _update_config_row(db)
    local = _local_version_info()
    with _UPDATE_CACHE_LOCK:
        _cached_info = (_UPDATE_CACHE.get((row.repo_url or "").lower()) or {}).get("info") or {}
    _cached_sha = str(_cached_info.get("sha256") or "").strip().lower()
    return {
        "repoUrl": row.repo_url or "",
        "enabled": bool(row.enabled),
        "intervalMinutes": int(row.interval_minutes or 60),
        "currentVersion": local["version"],
        "currentLabel": local["label"],
        "lastCheckAt": row.last_check_at.isoformat() + "Z" if row.last_check_at else "",
        "lastStatus": row.last_status or "",
        "lastError": row.last_error or "",
        "latestVersion": row.latest_version or "",
        "latestTag": row.latest_tag or "",
        "latestName": row.latest_name or "",
        "latestNotes": row.latest_notes or "",
        "latestAsset": row.latest_asset or "",
        "latestSize": int(row.latest_size or 0),
        "latestPublished": row.latest_published or "",
        "checksumVerified": bool(re.fullmatch(r"[0-9a-f]{64}", _cached_sha)),
        "available": bool(row.latest_version and
                          _ver_tuple(row.latest_version) > _ver_tuple(local["version"])),
        "preparedTag": row.prepared_tag or "",
        "preparedFile": row.prepared_file or "",
    }


def _update_history_payload(db):
    rows = (db.query(UpdateHistory).order_by(UpdateHistory.created_at.desc(),
                                              UpdateHistory.id.desc()).limit(50).all())
    return [{"id": r.id,
             "at": r.created_at.isoformat() + "Z" if r.created_at else "",
             "actor": r.actor or "", "fromVersion": r.from_version or "",
             "toVersion": r.to_version or "", "tag": r.tag or "",
             "status": r.status or "", "details": r.details or ""} for r in rows]


def _add_update_history(db, actor, to_version, tag, status, details):
    local = _local_version_info()["version"]
    db.add(UpdateHistory(actor=actor or "", from_version=local, to_version=to_version or "",
                         tag=tag or "", status=status or "", details=details or ""))
    rows = db.query(UpdateHistory).order_by(UpdateHistory.id.desc()).all()
    for extra in rows[50:]:
        db.delete(extra)


def _pick_release_asset(release):
    assets = [a for a in (release or {}).get("assets", []) if isinstance(a, dict)]
    zips = [a for a in assets if str(a.get("name") or "").lower().endswith(".zip")
            and "sha256sums" not in str(a.get("name") or "").lower()]
    zips.sort(key=lambda a: (0 if "inventory" in str(a.get("name") or "").lower() else 1,
                             str(a.get("name") or "")))
    return zips[0] if zips else None


def _release_info(release, repo):
    tag = str(release.get("tag_name") or "").strip()
    version = tag
    asset = _pick_release_asset(release)
    sha = ""
    manifest_error = ""
    manifest = next((a for a in release.get("assets", [])
                     if str(a.get("name") or "").lower() in ("update-manifest.json", "version.json")), None)
    if manifest:
        try:
            url = str(manifest.get("browser_download_url") or "")
            if not _allowed_update_url(url):
                raise ValueError("untrusted manifest url")
            meta = json.loads(_http_get(url).decode("utf-8"))
            version = str(meta.get("version") or meta.get("tag") or version)
            wanted = str(meta.get("asset") or "")
            if wanted:
                asset = next((a for a in release.get("assets", [])
                              if str(a.get("name") or "") == wanted), asset)
            sha = str(meta.get("sha256") or "")
        except Exception as exc:
            # A18: a manifest that cannot be fetched or parsed must NOT
            # fail silently (sha256="" used to report "available" with
            # checksumVerified:false, and prepare then failed closed
            # with a 400 that never said the manifest was unreadable).
            # Record the reason; the check still reports the release,
            # and last_error + the prepare error surface it.
            if isinstance(exc, HTTPException):
                detail = getattr(exc, "detail", "") or str(exc)
            else:
                detail = str(exc)
            manifest_error = ("manifest خوانده نشد: " + str(detail)[:200])
    return {"version": version, "tag": tag or version,
            "name": str(release.get("name") or tag),
            "notes": str(release.get("body") or "")[:4000],
            "asset": str(asset.get("name") or "") if asset else "",
            "assetUrl": str(asset.get("browser_download_url") or "") if asset else "",
            "size": int(asset.get("size") or 0) if asset else 0,
            "published": str(release.get("published_at") or ""),
            "sha256": sha,
            "manifest_error": manifest_error,
            "repo": repo}


def _supersede_prepared(row, latest_tag):
    """Drop a prepared installer that is not for `latest_tag`.

    v3.8.34: skipping a release pinned the updater to it — the prepared
    3.8.32 installer survived the check that found 3.8.33, and the UI
    then offered only re-downloading the old script. A prepared
    installer is only valid for the exact release it was built for;
    any other latest tag (newer release, or none) supersedes it.
    """
    prepared = (getattr(row, "prepared_tag", "") or "").strip()
    if not prepared:
        return
    if latest_tag and prepared == _safe_tag(latest_tag):
        return
    _delete_stale_prepared_bat(row)
    row.prepared_tag = ""
    row.prepared_file = ""


def _perform_update_check(db, force=False, actor="system"):
    """Never raises to the caller: offline / bad repo / an oversized
    reply is a stored status (A17: _http_get raises HTTPException 413
    for a >10 MB release document, so the old `except HTTPException:
    raise` let POST /api/update/check 413)."""
    row = _update_config_row(db)
    if not row.repo_url:
        row.last_status = "not_configured"
        row.last_error = ""
        db.commit()
        return _update_config_payload(db)
    key = row.repo_url.lower()
    now = time.time()
    with _UPDATE_CACHE_LOCK:
        cached = _UPDATE_CACHE.get(key) or {}
    if not force and cached and (now - cached.get("at", 0)) < UPDATE_CACHE_SECONDS:
        return _update_config_payload(db)
    # Ask GitHub only whether the release moved; an unchanged ETag answers
    # from the stored result instead of resending the whole release.
    cond = {}
    # v3.8.34: a forced (manual) check must read the release GitHub
    # reports *now*, never a conditional 304 against the release seen
    # last time — skipping a version must move on to the newest one.
    # The auto-check keeps the ETag shortcut.
    if not force and cached.get("etag"):
        cond["If-None-Match"] = cached["etag"]
    if not force and cached.get("modified"):
        cond["If-Modified-Since"] = cached["modified"]
    meta = {}
    try:
        owner, repo = _parse_repo_url(row.repo_url)
        raw = _http_get("https://api.github.com/repos/%s/%s/releases/latest" % (owner, repo),
                        headers=cond, meta=meta)
        if raw is _NOT_MODIFIED:
            with _UPDATE_CACHE_LOCK:
                if key in _UPDATE_CACHE:
                    _UPDATE_CACHE[key]["at"] = now
            row.last_check_at = server_now()
            row.last_status = ("available" if row.latest_version and
                               _ver_tuple(row.latest_version) > _ver_tuple(_local_version_info()["version"])
                               else "current")
            # The release is unchanged (304), so the manifest verdict
            # from the last full fetch still stands: keep its error
            # instead of reporting a clean check (A18).
            row.last_error = str(((cached.get("info") or {}).get("manifest_error") or ""))
            # A19 + v3.8.34: a prepared installer for anything but the
            # stored latest release is stale (installed version caught
            # up, or a newer release superseded the prepared one).
            _supersede_prepared(
                row, row.latest_tag if row.last_status == "available" else "")
            db.commit()
            return _update_config_payload(db)
        release = json.loads(raw.decode("utf-8"))
        info = _release_info(release, owner + "/" + repo)
    except HTTPException as exc:
        # A17: an oversized release document (413 from _http_get) is a
        # failed check, not a failed request: store it like any other
        # fetch failure instead of re-raising it to the endpoint.
        row.last_status = "offline"
        detail = getattr(exc, "detail", "") or str(exc)
        row.last_error = str(detail)[:300]
        row.last_check_at = server_now()
        db.commit()
        return _update_config_payload(db)
    except urllib.error.HTTPError as exc:
        # The request did reach GitHub, so this is not a connectivity
        # problem: a link with no release (or a wrong/private repo) must not
        # be reported to the admin as "could not connect".
        row.last_status = ("no_releases" if exc.code == 404 else
                           "rate_limited" if exc.code in (403, 429) else "offline")
        row.last_error = str(exc)[:300]
        if exc.code == 404:
            # No release anymore: the previously seen one must stop showing
            # as "available". The already prepared installer stays local.
            _clear_latest_release(row)
        row.last_check_at = server_now()
        db.commit()
        return _update_config_payload(db)
    except Exception as exc:
        row.last_status = "offline"
        row.last_error = str(exc)[:300]
        row.last_check_at = server_now()
        db.commit()
        return _update_config_payload(db)
    with _UPDATE_CACHE_LOCK:
        _UPDATE_CACHE[key] = {"at": now, "info": info,
                              "etag": meta.get("etag", ""),
                              "modified": meta.get("modified", "")}
    newer = _ver_tuple(info["version"]) > _ver_tuple(_local_version_info()["version"])
    row.last_check_at = server_now()
    row.last_status = "available" if newer else "current"
    # A18: surface an unreadable manifest in last_error instead of
    # reporting a clean check with checksumVerified:false.
    row.last_error = str(info.get("manifest_error") or "")
    row.latest_version = info["version"] if newer else ""
    row.latest_tag = info["tag"] if newer else ""
    row.latest_name = info["name"] if newer else ""
    row.latest_notes = info["notes"] if newer else ""
    row.latest_asset = info["asset"] if newer else ""
    row.latest_size = info["size"] if newer else 0
    row.latest_published = info["published"] if newer else ""
    # A19 + v3.8.34: a prepared installer survives only while it is for
    # the exact release GitHub now reports as latest. Installed version
    # catching up clears it, and so does a newer release superseding a
    # skipped one (prepared 3.8.32, latest now 3.8.33).
    _supersede_prepared(row, info["tag"] if newer else "")
    if newer and info["tag"] and row.last_notified_tag != info["tag"]:
        row.last_notified_tag = info["tag"]
        _add_update_history(db, actor, info["version"], info["tag"], "available",
                            "نسخهٔ جدید موجود است: " + info["version"])
    db.commit()
    return _update_config_payload(db)


def _should_auto_check(row, now):
    """True when the configured interval has elapsed since the last check."""
    last = getattr(row, "last_check_at", None)
    if not last:
        return True
    minutes = max(60, min(int(getattr(row, "interval_minutes", 0) or 60), 1440))
    return (now - last).total_seconds() >= minutes * 60


def _update_loop():
    while not _UPDATE_STOP.wait(60):
        if "pytest" in sys.modules:
            continue
        try:
            with SessionLocal() as db:
                row = _update_config_row(db)
                if row.enabled and row.repo_url and _should_auto_check(row, server_now()):
                    _perform_update_check(db, force=False, actor="system")
        except Exception:
            pass


def _safe_tag(tag):
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(tag or "update"))[:80]


def _verify_digest(path, expected):
    # Fail closed: a missing or malformed checksum never verifies. Callers
    # must refuse the install instead of trusting an unsigned release.
    expected = (expected or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected


@app.get("/api/version")
def get_local_version(user: AuthUser = Depends(require_session)):
    return _local_version_info()


@app.get("/api/update/config")
def get_update_config(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    return _update_config_payload(db)


@app.put("/api/update/config")
def set_update_config(payload: dict, db: Session = Depends(get_db),
                      admin: AuthUser = Depends(require_admin)):
    payload = payload or {}
    raw = str(payload.get("repoUrl") or "").strip()
    if raw:
        _parse_repo_url(raw)  # validate before writing; 400 on a bad link
    try:
        minutes = int(payload.get("intervalMinutes") or 60)
    except (TypeError, ValueError):
        minutes = 60
    row = _update_config_row(db)
    if not raw or _repo_identity(raw) != _repo_identity(row.repo_url):
        # A different repo (or none at all) makes every stored result about
        # the old one wrong: the badge, the prepared installer and the
        # auto-check timer all have to start over.
        _reset_update_result(row, status="not_configured" if not raw else "")
        with _UPDATE_CACHE_LOCK:
            _UPDATE_CACHE.pop(str(row.repo_url or "").lower(), None)
    row.repo_url = raw
    row.enabled = bool(payload.get("enabled", True))
    row.interval_minutes = max(60, min(minutes, 1440))
    row.updated_at = server_now()
    row.updated_by = admin.username
    db.commit()
    return _update_config_payload(db)


@app.post("/api/update/check")
def check_update(force: int = 0, db: Session = Depends(get_db),
                 admin: AuthUser = Depends(require_admin)):
    return _perform_update_check(db, force=bool(force), actor=admin.username)


@app.get("/api/update/status")
def update_status(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    return _update_config_payload(db)


@app.get("/api/update/history")
def update_history(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    return {"rows": _update_history_payload(db)}


@app.post("/api/update/prepare")
def prepare_update(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Download + verify the release asset and create the one-click installer."""
    require_clock_ok(db)
    # A35: a fresh check, not the cached one — a release published inside
    # the 10-minute cache window otherwise yields 409 "no new version".
    status = _perform_update_check(db, force=True, actor=admin.username)
    if not status.get("available"):
        raise HTTPException(status_code=409, detail="نسخهٔ جدیدی برای نصب وجود ندارد")
    key = status["repoUrl"].lower()
    with _UPDATE_CACHE_LOCK:
        info = (_UPDATE_CACHE.get(key) or {}).get("info") or {}
    if not info.get("assetUrl"):
        raise HTTPException(status_code=400, detail="در این ریلیز فایل زیپی برای نصب پیدا نشد")
    asset_url = str(info.get("assetUrl") or "")
    if not _allowed_update_url(asset_url):
        raise HTTPException(status_code=400,
                            detail="آدرس دانلود فایل آپدیت از دامنهٔ رسمی گیتهاب نیست")
    # Fail closed on the checksum: a release without a valid published
    # SHA-256 is never downloaded, let alone installed.
    sha = str(info.get("sha256") or status.get("sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        # A18: say WHY there is no usable checksum — most often the
        # release manifest could not be read (see lastError, or the
        # cached manifest error when the last check answered 304).
        detail = ("در ریلیز منتشرشده امضای SHA-256 معتبر وجود ندارد؛ برای امنیت، نصب بدون بررسی امضا انجام نمی‌شود")
        manifest_note = status.get("lastError") or info.get("manifest_error") or ""
        if manifest_note:
            detail += " — " + str(manifest_note)[:200]
        raise HTTPException(status_code=400, detail=detail)
    # The installer script must exist before any (up to 200 MB) download
    # starts, or a missing tools/ folder would leave an orphaned asset.
    installer_src = os.path.join(os.path.dirname(APP_DIR), "tools", "update", "installer.py")
    if not os.path.isfile(installer_src):
        raise HTTPException(status_code=500, detail="اسکریپت نصب در بسته یافت نشد")
    os.makedirs(_UPDATE_DIR, exist_ok=True)
    tag = _safe_tag(status.get("latestTag") or status.get("latestVersion"))
    # The asset name comes from third-party release JSON: strip it to the
    # same allow-list as tags before it is interpolated into the .bat file,
    # so a crafted name can neither escape the .bat quoting nor walk paths.
    filename = re.sub(r"[^A-Za-z0-9._-]", "_",
                      os.path.basename(str(info.get("asset") or ("release-" + tag + ".zip"))))[:100]
    # A hostile name such as "..\\..\\evil.zip" sanitizes to ".._.._evil.zip":
    # collapse any run of dots so ".." can never appear in the file name.
    filename = re.sub(r"\.{2,}", "_", filename).strip(".") or ("release-" + tag + ".zip")
    if not filename.lower().endswith(".zip"):
        filename += ".zip"
    target = os.path.join(_UPDATE_DIR, "%s-%s" % (tag, filename))
    bat = os.path.join(_UPDATE_DIR, "install-%s.bat" % tag)
    try:
        size = _http_download(asset_url, target, UPDATE_MAX_ASSET_BYTES, timeout=60)
        if not _verify_digest(target, sha):
            raise HTTPException(status_code=400, detail="بررسی SHA-256 فایل آپدیت ناموفق بود")
        py = sys.executable or "python"
        lines = [
            "@echo off",
            "chcp 65001 >nul",
            "title Inventory Update Installer",
            "echo Preparing inventory update %s..." % tag,
            'if exist "%s" (set "PY=%s") else (set "PY=python")' % (py, py),
            '"%%PY%%" "%s" "%s" "%s"' % (installer_src, target, tag),
            "if errorlevel 1 goto :failed",
            "echo.",
            "echo UPDATE DONE. Start the server with server.bat to launch the new version.",
            "goto :end",
            ":failed",
            "echo UPDATE FAILED. Your database and current files were backed up.",
            ":end",
            "echo.",
            "pause",
        ]
        with open(bat, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write("\n".join(lines) + "\n")
        row = _update_config_row(db)
        row.prepared_tag = tag
        row.prepared_file = os.path.basename(bat)
        _add_update_history(db, admin.username, status.get("latestVersion") or "",
                            status.get("latestTag") or "", "prepared",
                            "فایل آپدیت دانلود و اسکریپت نصب آماده شد: " + filename)
        db.commit()
    except Exception:
        # No orphaned download: any failure after the asset landed removes
        # it (and a half-written installer script) again.
        _remove_quiet(target)
        _remove_quiet(bat)
        raise
    return {"ok": True, "tag": tag, "script": os.path.basename(bat),
            "asset": filename, "size": size,
            "checksumVerified": bool(info.get("sha256")),
            "instructions": "اسکریپت نصب را دانلود، پنجرهٔ سرور را ببندید و اسکریپت را اجرا کنید."}


@app.get("/api/update/script/{tag}")
def download_update_script(tag: str, db: Session = Depends(get_db),
                           admin: AuthUser = Depends(require_admin)):
    # v3.8.34: only the currently prepared installer's script may be
    # downloaded; a superseded version's leftover .bat must not be
    # served by exact tag.
    row = _update_config_row(db)
    if _safe_tag(tag) != (row.prepared_tag or ""):
        raise HTTPException(status_code=404, detail="اسکریپت نصب پیدا نشد")
    path = os.path.join(_UPDATE_DIR, "install-%s.bat" % _safe_tag(tag))
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="اسکریپت نصب پیدا نشد")
    return FileResponse(path, filename=os.path.basename(path), media_type="application/octet-stream")

# ==== Server clock (visible to all, changeable by admin) ====
def _time_state_payload(db: Session):
    row = _load_time_offset(db)
    now_utc = server_now()
    return {
        "now_utc": now_utc.isoformat() + "Z",
        "now_tehran": (now_utc + TEHRAN_OFFSET).isoformat(),
        "offset_seconds": _TIME_OFFSET["seconds"],
        "source": row.source if row else "system",
        "synced_at": row.synced_at.isoformat() + "Z" if row and row.synced_at else None,
        "last_error": row.last_error if row and row.last_error else "",
        "provider": _get_saved_provider(db),
        "clock_source": _get_clock_source(db),
        "clock_ok": _is_clock_ok(db),
        "providers": [
            {"id": "ntp.time.ir", "label": "ntp.time.ir — ساعت رسمی ایران"},
            {"id": "timeapi.io", "label": "timeapi.io — جایگزین"},
        ],
    }

@app.get("/api/time")
def get_server_time(db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    return _time_state_payload(db)

# NOTE: a failed sync/manual set returns HTTP 200 with {"ok": false, ...}
# on purpose — the settings tab reads r.body.ok (and toasts on ok:false),
# and the test suite pins this shape, so a sync failure must not become a
# non-200 status. Only malformed requests (bad action/provider/date) are 400.
@app.post("/api/time")
def set_server_time(payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    action = ((payload or {}).get("action") or "").strip()
    if action == "sync":
        prefer = (((payload or {}).get("provider") or "").strip() or None)
        if prefer is not None and prefer not in TIME_PROVIDERS:
            raise HTTPException(status_code=400, detail="ارائه‌دهنده نامعتبر است")
        # A21: in admin-pc mode the admin PC owns the clock, so a manual
        # internet sync is refused instead of silently overwriting the
        # offset while clock_source stays "admin-pc" (the next auto-sync
        # skip and the stored offset would then disagree). To go back to
        # internet time, use action="internet", which switches the mode
        # explicitly. Returned as ok:false (HTTP 200) like any failed
        # sync, per the note above this endpoint.
        if _get_clock_source(db) == "admin-pc":
            state = _time_state_payload(db)
            return {"ok": False,
                    "message": ("هم‌گام‌سازی اینترنتی در حالت «ساعت کامپیوتر ادمین» غیرفعال است؛ "
                                "ساعت از کامپیوتر شما خوانده می‌شود. برای بازگشت به ساعت اینترنتی، "
                                "گزینهٔ «اینترنت» را انتخاب کنید."),
                    **state}
        if prefer:
            _save_provider(db, prefer)
        ok, msg = sync_time_from_internet(db, prefer=prefer or _get_saved_provider(db))
        state = _time_state_payload(db)
        if ok:
            log_action(db, admin.username, "server_time",
                       details=f"ساعت و تاریخ سرور از اینترنت هم‌گام شد ({state.get('source') or 'اینترنت'})")
        return {"ok": ok, "message": msg, **state}
    if action == "manual":
        ok, msg = set_manual_time(db, (payload or {}).get("tehran") or "")
        if ok:
            log_action(db, admin.username, "server_time",
                       details="تاریخ و ساعت سرور به صورت دستی تنظیم شد")
        return {"ok": ok, "message": msg, **_time_state_payload(db)}
    if action == "admin-pc":
        # Browser sends its own wall clock as UTC ISO; enabling this mode
        # hands clock ownership to the admin PC (periodic sync stops).
        ok, msg = set_admin_pc_time(db, (payload or {}).get("utc") or "")
        if ok:
            log_action(db, admin.username, "server_time",
                       details="ساعت سرور از کامپیوتر ادمین خوانده شد")
        return {"ok": ok, "message": msg, **_time_state_payload(db)}
    if action == "internet":
        # Switching back to internet mode resumes the periodic auto-sync.
        _save_clock_source(db, "internet")
        prefer = _get_saved_provider(db)
        ok, msg = sync_time_from_internet(db, prefer=prefer)
        state = _time_state_payload(db)
        if ok:
            log_action(db, admin.username, "server_time",
                       details=f"ساعت سرور به هم‌گام اینترنتی بازگشت ({state.get('source') or 'اینترنت'})")
        return {"ok": ok, "message": msg, **state}
    raise HTTPException(status_code=400, detail="عمل نامشخص است")

@app.get("/api/network")
def get_network_info(admin: AuthUser = Depends(require_admin)):
    """Login link info for the admin to share: configured port + LAN IPs."""
    ips = _get_lan_ips()
    port = _runtime_port()
    return {"port": port, "ips": ips,
            "urls": [f"http://{ip}:{port}" for ip in ips]}

@app.get("/api/users")
def list_users(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    cutoff = datetime.utcnow() - timedelta(seconds=SESSION_TTL)
    online_rows = db.query(UserSession).filter(UserSession.last_seen >= cutoff).all()
    online_by_user = {}
    for row in online_rows:
        online_by_user[row.username] = online_by_user.get(row.username, 0) + 1
    # v88: online_count counts distinct online users, not sessions.
    online_count = len(online_by_user)
    users = db.query(User).order_by(User.username).all()
    out = []
    for u in users:
        perms = _user_permissions(u)
        eff_edit = bool(u.is_admin or not perms.get("read_only", True))
        out.append({
            "username": u.username,
            "is_admin": u.is_admin,
            "can_edit": eff_edit,
            "permissions": perms,
            "permission_summary": _permissions_summary_fa(perms, u.is_admin),
            "approver": (getattr(u, "approver", None) or ""),
            "online": online_by_user.get(u.username, 0) > 0,
            "active_sessions": online_by_user.get(u.username, 0),
            "online_count": online_count,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        })
    return out


def _clean_approver_name(raw) -> Optional[str]:
    if raw is None:
        return None
    s = str(raw).strip()
    return s if s else None


def _validate_approver_assignment(db: Session, username: str, approver_name: Optional[str],
                                  is_target_admin: bool = False) -> Optional[str]:
    cleaned = _clean_approver_name(approver_name)
    if not cleaned:
        return None
    if is_target_admin:
        raise HTTPException(status_code=400, detail="ادمین نیازی به تاییدکننده ندارد")
    if cleaned == username:
        raise HTTPException(status_code=400, detail="کاربر نمی‌تواند تاییدکنندهٔ خودش باشد")
    target = db.query(User).filter(User.username == cleaned).first()
    if not target:
        raise HTTPException(status_code=400, detail=f"کاربر تاییدکننده «{cleaned}» پیدا نشد")
    visited = {username}
    cur = target
    hops = 0
    while cur is not None and hops < 50:
        if cur.username in visited:
            raise HTTPException(status_code=400, detail="زنجیرهٔ تاییدکننده نمی‌تواند حلقوی باشد (دور بین کاربران)")
        visited.add(cur.username)
        nxt = _clean_approver_name(getattr(cur, "approver", None))
        if not nxt:
            break
        cur = db.query(User).filter(User.username == nxt).first()
        hops += 1
    return cleaned


def _apply_user_permissions(u: User, raw_perms=None, legacy_can_edit=None) -> dict:
    if isinstance(raw_perms, dict) and raw_perms.get("admin"):
        raise HTTPException(status_code=400, detail="دسترسی ادمین فقط مخصوص ادمین است و قابل انتخاب نیست")
    perms = _normalize_permissions(raw_perms, is_admin=False, legacy_can_edit=legacy_can_edit)
    u.perm_stock_io = bool(perms["stock_io"])
    u.perm_warehouse_full = bool(perms["warehouse_full"])
    u.perm_project_orders = bool(perms["project_orders"])
    u.perm_projects_full = bool(perms["projects_full"])
    u.can_edit = not perms["read_only"]
    return perms


@app.post("/api/users")
def create_user(payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin),
                x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    raw_perms = payload.get("permissions")
    if raw_perms is not None and not isinstance(raw_perms, dict):
        raise HTTPException(status_code=400, detail="قالب سطوح دسترسی نامعتبر است")
    legacy_can_edit = bool(payload.get("can_edit", False)) if raw_perms is None else None
    if not username or not password:
        raise HTTPException(status_code=400, detail="نام کاربری و رمز الزامی است")
    # ':' is the Basic-auth username/password separator and control chars
    # break headers/inline handlers; Persian letters are fine (UTF-8 Basic).
    if ":" in username or any(ord(c) < 32 or ord(c) == 127 for c in username):
        raise HTTPException(status_code=400, detail="نام کاربری نمی‌تواند شامل «:» یا کاراکتر کنترلی باشد")
    _validate_new_password(password)
    # Hash BEFORE the write transaction: bcrypt takes ~250 ms and must
    # not hold the SQLite write lock against parallel editors.
    hashed = pwd_context.hash(password)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, admin.username)
    _check_no_maintenance(db, admin.username, x_edit_token)
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(status_code=409, detail="این نام کاربری قبلاً ثبت شده")
    approver_val = _validate_approver_assignment(db, username, payload.get("approver"), False)
    u = User(username=username, hashed_password=hashed, approver=approver_val)
    perms = _apply_user_permissions(u, raw_perms, legacy_can_edit)
    db.add(u)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=409, detail="این نام کاربری قبلاً ثبت شده")
    summary = _permissions_summary_fa(perms, False)
    if raw_perms is None:
        detail_msg = (f"حساب «{username}» ساخته شد — اجازهٔ ویرایش: "
                      f"{'دارد' if u.can_edit else 'ندارد'}")
    else:
        detail_msg = f"حساب «{username}» ساخته شد — سطح دسترسی: {summary}"
    if approver_val:
        detail_msg += f" — تاییدکننده: {approver_val}"
    log_action(db, admin.username, "user_create", details=detail_msg)
    return {"msg": "user created", "username": username, "can_edit": u.can_edit,
            "permissions": perms, "permission_summary": summary,
            "approver": approver_val or ""}


@app.patch("/api/users/{username}")
def update_user(username: str, payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin),
                x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    _pre_hashed = None
    if payload.get("password"):
        _validate_new_password(payload["password"])
        _pre_hashed = pwd_context.hash(payload["password"])
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, admin.username)
    _check_no_maintenance(db, admin.username, x_edit_token)
    u = db.query(User).filter(User.username == username).first()
    if not u:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد")
    events = []  # (action_type, Persian detail) in the order they happened
    if "permissions" in payload or "can_edit" in payload:
        if u.is_admin:
            raise HTTPException(status_code=400, detail="اجازهٔ ویرایش ادمین همیشه فعال است")
        raw_perms = payload.get("permissions")
        if "permissions" in payload and not isinstance(raw_perms, dict):
            raise HTTPException(status_code=400, detail="قالب سطوح دسترسی نامعتبر است")
        legacy_can_edit = bool(payload["can_edit"]) if ("can_edit" in payload and "permissions" not in payload) else None
        perms = _apply_user_permissions(u, raw_perms, legacy_can_edit)
        summary = _permissions_summary_fa(perms, False)
        if "permissions" not in payload:
            perm_detail = (f"اجازهٔ ویرایش برای «{username}» "
                           + ("فعال شد" if u.can_edit else "گرفته شد"))
        else:
            perm_detail = f"سطوح دسترسی «{username}» تغییر کرد: {summary}"
        events.append(("user_permission", perm_detail))
    if "approver" in payload:
        new_approver = _validate_approver_assignment(db, username, payload.get("approver"), bool(u.is_admin))
        old_approver = _clean_approver_name(getattr(u, "approver", None))
        if new_approver != old_approver:
            u.approver = new_approver
            # Keep untouched queued supply requests synced with updated initial approver
            untouched = (db.query(StockRequest)
                         .filter(StockRequest.requester == username,
                                 StockRequest.status == "awaiting_approval",
                                 StockRequest.approval_history == "[]")
                         .all())
            for req_row in untouched:
                effective = _effective_approver(db, new_approver, req_row.requester)
                if effective:
                    req_row.current_approver = effective
                else:
                    req_row.current_approver = None
                    req_row.status = "pending"
            app_msg = (f"تاییدکنندهٔ «{username}» به «{new_approver}» تغییر کرد"
                       if new_approver else f"تاییدکنندهٔ «{username}» حذف شد")
            events.append(("user_approver", app_msg))
    if "password" in payload and payload["password"]:
        u.hashed_password = _pre_hashed
        # An admin reset ends the user's sessions everywhere.
        db.query(UserSession).filter_by(username=username).delete(synchronize_session=False)
        events.append(("user_password", f"رمز عبور «{username}» توسط ادمین تغییر کرد"))
    if not events:
        raise HTTPException(status_code=400, detail="چیزی برای تغییر ارسال نشده")
    db.commit()
    for action_type, detail in events:
        log_action(db, admin.username, action_type, details=detail)
    perms_out = _user_permissions(u)
    return {"msg": "user updated", "username": username,
            "can_edit": bool(u.is_admin or not perms_out.get("read_only", True)),
            "permissions": perms_out,
            "permission_summary": _permissions_summary_fa(perms_out, u.is_admin),
            "approver": getattr(u, "approver", None) or ""}

@app.delete("/api/users/{username}")
def delete_user(username: str, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin),
                x_edit_token: Optional[str] = Header(None)):
    require_clock_ok(db)
    # BEGIN IMMEDIATE: two admins deleting each other / the last admin
    # serialize; the last-admin check below then sees the truth.
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, admin.username)
    _check_no_maintenance(db, admin.username, x_edit_token)
    u = db.query(User).filter(User.username == username).first()
    if not u:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد")
    if u.username == admin.username:
        raise HTTPException(status_code=400, detail="حساب ادمین فعلی حذف‌شدنی نیست")
    if u.is_admin:
        # only allow deleting an admin if another admin remains
        admins = db.query(User).filter(User.is_admin == True).all()
        if len(admins) <= 1:
            raise HTTPException(status_code=400, detail="آخرین ادمین حذف‌شدنی نیست")
    fallback_approver = _clean_approver_name(getattr(u, "approver", None))
    if fallback_approver == username:
        fallback_approver = None
    # Bridge subordinate approver links and waiting requests so nobody gets stranded
    for sub in db.query(User).filter(User.approver == username).all():
        sub.approver = None if (fallback_approver == sub.username) else fallback_approver
    for waiting in (db.query(StockRequest)
                    .filter(StockRequest.status == "awaiting_approval",
                            StockRequest.current_approver == username)
                    .all()):
        effective = _effective_approver(db, fallback_approver, waiting.requester)
        if effective:
            waiting.current_approver = effective
        else:
            waiting.current_approver = None
            waiting.status = "pending"
    # free any locks held by the deleted user
    db.query(Lock).filter(Lock.user == username).delete()
    db.query(UserSession).filter_by(username=username).delete(synchronize_session=False)
    db.delete(u)
    db.commit()
    log_action(db, admin.username, "user_delete", details=f"حساب «{username}» حذف شد")
    return {"msg": "user deleted", "username": username}

@app.put("/api/password")
def change_own_password(payload: dict, db: Session = Depends(get_db), auth_user: AuthUser = Depends(require_session),
                        x_session_id: Optional[str] = Header(None)):
    require_clock_ok(db)
    old = payload.get("old_password") or ""
    new = payload.get("new_password") or ""
    if not new:
        raise HTTPException(status_code=400, detail="رمز جدید خالی است")
    _validate_new_password(new)
    row = db.query(User).filter(User.username == auth_user.username).first()
    if not row:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد")
    try:
        old_ok = pwd_context.verify(old, row.hashed_password)
    except ValueError:
        old_ok = False
    if not old_ok:
        raise HTTPException(status_code=401, detail="رمز فعلی اشتباه است")
    row.hashed_password = pwd_context.hash(new)
    # A changed password ends every other device session; the session that
    # made this call stays alive so the user is not kicked out mid-flow.
    # v88: the current session is the one require_session just validated —
    # fall back to it when the header itself is missing or empty, so a
    # request without X-Session-Id can never delete every session
    # including the caller's own.
    current_sid = _normalize_session_id(x_session_id) or getattr(auth_user, "session_id", None)
    if current_sid:
        db.query(UserSession).filter(UserSession.username == auth_user.username,
                                     UserSession.id != current_sid).delete(synchronize_session=False)
    else:
        db.query(UserSession).filter_by(username=auth_user.username).delete(synchronize_session=False)
    db.commit()
    log_action(db, auth_user.username, "password_change",
               details="رمز عبور حساب کاربری خود تغییر کرد")
    return {"msg": "password changed"}


# Backup download/restore happens in the browser, so the client reports the
# finished action here. Only counts are sent — never the file itself.
BACKUP_AUDIT_FIELDS = (("parts", "قطعه"), ("pallets", "پالت"), ("projects", "پروژه"),
                       ("batches", "سفارش"), ("logs", "رویداد انبار"))


BACKUP_STATE_ID = 1


def _backup_state_payload(db: Session) -> dict:
    """When and by whom the newest backup was downloaded (empty = never)."""
    row = db.query(BackupState).filter_by(id=BACKUP_STATE_ID).first()
    stamp = row.last_at if row else None
    return {
        # Same "...Z" shape as /api/time so the browser reads it as UTC.
        "last_at": stamp.isoformat() + "Z" if stamp else "",
        "last_by": (row.last_by or "") if row else "",
    }


def _record_backup_download(db: Session, username: str):
    """Stamp the shared last-backup marker.

    The activity trail already records the download, but that list is
    admin-only; this one row is what the settings card shows to everyone.
    """
    row = db.query(BackupState).filter_by(id=BACKUP_STATE_ID).first()
    if not row:
        row = BackupState(id=BACKUP_STATE_ID)
        db.add(row)
    row.last_at = server_now()
    row.last_by = username or ""
    db.commit()
    return row


# ==== Automatic backup (v11) ====
BACKUP_CONFIG_ID = 1
AUTO_BACKUP_PREFIX = "inventory-auto-"
PRE_RESTORE_PREFIX = "inventory-pre-restore-"
AUTO_BACKUP_KEEP_DAYS = 30
AUTO_BACKUP_KEEP_MIN = 5
BACKUP_CHECK_SECONDS = 60

def _iso_z(dt):
    return dt.isoformat() + "Z" if dt else ""

def _get_backup_config(db: Session) -> BackupConfig:
    row = db.query(BackupConfig).filter_by(id=BACKUP_CONFIG_ID).first()
    if not row:
        row = BackupConfig(id=BACKUP_CONFIG_ID)
        db.add(row)
        db.commit()
    return row

def _backup_config_payload(db: Session) -> dict:
    cfg = _get_backup_config(db)
    return {
        "enabled": bool(cfg.enabled),
        "intervalHours": int(cfg.interval_hours or 24),
        "destDir": cfg.dest_dir or "",
        "lastAutoAt": _iso_z(cfg.last_auto_at),
        "lastAutoFile": cfg.last_auto_file or "",
        "lastAutoError": cfg.last_auto_error or "",
        "nextRunAt": _iso_z(cfg.next_run_at),
    }

def _backup_dest_error(dest: str) -> str:
    """Why this destination is not acceptable, or '' when it is fine.

    The destination must not be on the OS drive, so the backups survive a
    Windows reinstall. The OS drive is read from SystemDrive on Windows
    (usually C:); a path without a drive letter (a Linux path, a UNC share)
    is never the OS drive.
    """
    dest = (dest or "").strip()
    if not dest:
        return "محل ذخیره خالی است"
    m = re.match(r"^([A-Za-z]):", dest)
    if m:
        drive = m.group(1).upper()
        if os.name == "nt":
            system_drive = (os.environ.get("SystemDrive") or "C:").strip().upper().rstrip(":")
        else:
            system_drive = "C"
        if drive == system_drive:
            return "محل ذخیره نمی‌تواند در درایو سیستم عامل (C) باشد — درایو دیگری انتخاب کنید"
    return ""

def _backup_size_label(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"

# Every server-owned table that must survive a backup/restore. `locks` is
# deliberately excluded: an edit lock is tab-session state, and restoring one
# would leave the new server locked for a client that no longer exists.
# `history` travels as `serverHistory`; `app_state` travels as the state keys.
_SERVER_TABLE_SPECS = (
    ("users", User, ("id", "username", "hashed_password", "is_admin", "can_edit",
                     "perm_stock_io", "perm_warehouse_full", "perm_project_orders", "perm_projects_full",
                     "approver", "created_at")),
    ("user_sessions", UserSession, ("id", "username", "created_at", "last_seen",
                                    "device_id", "tab_id")),
    ("stock_requests", StockRequest,
     ("id", "part_id", "part_code", "part_name", "unit", "qty", "project_id", "project_name",
      "note", "requester", "created_at", "status", "kind", "approved_by", "approved_at",
      "rejected_by", "rejected_at", "canceled_by", "canceled_at", "completed_by", "completed_at",
      "current_approver", "approval_history", "is_unregistered", "item_mpn",
      "item_manufacturer", "item_value", "item_link", "similar_ack",
      "order_source", "suggested_supplier", "suggested_vendor_id",
      "suggested_link", "chosen_supplier", "chosen_vendor_id",
      "chosen_link", "chosen_source", "chosen_by", "chosen_at")),
    ("server_time", ServerTime,
     ("id", "offset_seconds", "source", "synced_at", "last_error", "provider", "clock_source", "clock_ok")),
    ("backup_config", BackupConfig,
     ("id", "enabled", "interval_hours", "dest_dir", "last_auto_at", "last_auto_file",
      "last_auto_error", "next_run_at")),
    ("backup_state", BackupState, ("id", "last_at", "last_by")),
    ("update_config", UpdateConfig,
     ("id", "repo_url", "enabled", "interval_minutes", "updated_at", "updated_by",
      "last_check_at", "last_status", "last_error", "latest_version", "latest_tag",
      "latest_name", "latest_notes", "latest_asset", "latest_size", "latest_published",
      "last_notified_tag", "prepared_tag", "prepared_file")),
    ("update_history", UpdateHistory,
     ("id", "created_at", "actor", "from_version", "to_version", "tag", "status", "details")),
    # v3.7.0: purchase history, vendors, substitutes and image metadata
    # travel in the backup too — before this a restore onto a new
    # machine silently lost every purchase order and vendor.
    ("purchase_orders", PurchaseOrder,
     ("id", "source_kind", "supply_request_id", "part_id", "part_code",
      "part_name", "unit", "qty_needed", "qty_ordered", "qty_received",
      "status", "link", "price", "order_date", "order_code", "source_ref",
      "requester", "project_name", "supplier", "vendor_id", "ordered_by",
      "ordered_at", "completed_by", "completed_at", "canceled_by",
      "canceled_at", "created_at", "search_text", "closed_short_zero",
      "is_unregistered", "item_mpn", "item_manufacturer", "item_value",
      "item_link", "similar_ack", "order_source",
      "suggested_supplier", "suggested_vendor_id", "suggested_link",
      "chosen_supplier", "chosen_vendor_id", "chosen_link",
      "chosen_source", "chosen_by", "chosen_at")),
    ("vendors", Vendor,
     ("id", "name", "norm_key", "website", "phone", "mobile",
      "contact_person", "address", "category_tags", "notes",
      "manual_lead_days", "created_by", "created_at", "updated_at")),
    ("part_substitutes", PartSubstitute,
     ("part_id", "substitute_id", "created_at")),
    # Metadata only: full image files travel in the zip backup under
    # media/parts/, thumbs are regenerated on restore.
    ("part_images", PartImage,
     ("part_id", "mime", "source_url", "file_name", "sha256", "size",
      "created_at", "updated_at")),
)
_INT_COLS = {"id", "interval_hours", "interval_minutes", "latest_size",
             "supply_request_id", "vendor_id", "size", "is_unregistered",
             "suggested_vendor_id", "chosen_vendor_id"}
# v88: stock_requests.qty is a float quantity — restore must accept 2.5
# as well as an int 3 from a backup made before the change.
_FLOAT_COLS = {"qty", "qty_needed", "qty_ordered", "qty_received",
               "price", "manual_lead_days", "offset_seconds"}
_BOOL_COLS = {"is_admin", "can_edit", "perm_stock_io", "perm_warehouse_full",
              "perm_project_orders", "perm_projects_full", "enabled", "clock_ok",
              # v3.8.42: missing here, restore turned it into text
              # "True"/"False" and corrupted every PO history flag.
              "closed_short_zero"}
_TS_COLS = {"created_at", "last_seen", "synced_at", "approved_at",
            "rejected_at", "canceled_at", "completed_at", "ordered_at", "chosen_at",
            "last_auto_at", "next_run_at", "last_at", "updated_at", "last_check_at"}
# part_images/part_substitutes carry ISO strings, not datetimes.
_STR_TS_TABLES = {"part_images", "part_substitutes"}


def _stamp_iso(value):
    return value.isoformat() + "Z" if isinstance(value, datetime) else value


def _server_tables_payload(db: Session) -> dict:
    """All critical server-side rows, in the same JSON file as the warehouse."""
    out = {}
    for name, model, columns in _SERVER_TABLE_SPECS:
        out[name] = [
            {c: _stamp_iso(getattr(row, c)) for c in columns}
            for row in db.query(model).all()
        ]
    return out


def _clean_server_table_row(name: str, columns, row: dict) -> dict:
    """Validate/coerce one server-table row from a backup file.

    Shared by the in-memory restore (PUT /api/backup/server-tables)
    and the streamed restore (v3.8.15), so both enforce identical
    rules: real booleans for flags, real numbers, parseable dates.
    """
    # A backup can carry ""/null for a column the live schema marks
    # NOT NULL (the snapshot DB itself stores latest_size='' as
    # text). Restoring that verbatim used to die on the constraint;
    # fall back to the column default instead.
    model = next((m for n, m, _c in _SERVER_TABLE_SPECS if n == name),
                 None)
    table_cols = model.__table__.columns if model is not None else {}

    def _empty_default(c):
        col = table_cols.get(c)
        if col is None or col.nullable:
            return None
        default = col.default
        if default is not None and getattr(default, "arg", None) is not None:
            arg = default.arg
            return arg() if callable(arg) else arg
        return 0 if c in _INT_COLS or c in _FLOAT_COLS else ""

    item = {}
    for c in columns:
        v = row.get(c)
        if c in _TS_COLS and name not in _STR_TS_TABLES:
            if v in (None, ""):
                item[c] = _empty_default(c)
            elif isinstance(v, (dict, list, bool)):
                raise HTTPException(status_code=400, detail=f"تاریخ {name}.{c} نامعتبر است")
            else:
                try:
                    item[c] = _parse_history_ts(v)
                except ValueError:
                    raise HTTPException(status_code=400, detail=f"تاریخ {name}.{c} نامعتبر است")
        elif c in _BOOL_COLS:
            # A JSON string "false" is truthy in Python: only a real
            # boolean may set an admin/permission flag.
            if v is None:
                item[c] = False
            elif isinstance(v, bool):
                item[c] = v
            else:
                raise HTTPException(status_code=400, detail=f"مقدار {name}.{c} باید true یا false باشد")
        elif c in _FLOAT_COLS:
            if v in (None, ""):
                item[c] = _empty_default(c)
            elif isinstance(v, bool) or not isinstance(v, (int, float)):
                raise HTTPException(status_code=400, detail=f"عدد {name}.{c} نامعتبر است")
            else:
                item[c] = float(v)
        elif c in _INT_COLS and not (name == "user_sessions" and c == "id"):
            if v in (None, ""):
                item[c] = _empty_default(c)
            elif isinstance(v, bool) or not isinstance(v, int):
                raise HTTPException(status_code=400, detail=f"عدد {name}.{c} نامعتبر است")
            else:
                item[c] = v
        else:
            if isinstance(v, (dict, list)):
                raise HTTPException(status_code=400, detail=f"مقدار {name}.{c} نامعتبر است")
            item[c] = _empty_default(c) if v is None else str(v)
    if name == "users":
        has_granular = any(c in row for c in ("perm_stock_io", "perm_warehouse_full", "perm_project_orders", "perm_projects_full"))
        if not has_granular and item.get("can_edit") and not item.get("is_admin"):
            for c in ("perm_stock_io", "perm_warehouse_full", "perm_project_orders", "perm_projects_full"):
                item[c] = True
        elif has_granular and not item.get("is_admin"):
            item["can_edit"] = bool(item.get("perm_stock_io") or item.get("perm_warehouse_full") or item.get("perm_project_orders") or item.get("perm_projects_full"))
    return item


def _restore_server_tables(db: Session, admin_username: str, tables: dict,
                           preserve_session_id: Optional[str] = None,
                           commit: bool = True) -> dict:
    """Validate then replace server-owned tables in one write transaction.

    A backup made by an older version has no `serverTables` key: missing
    tables are left untouched so an old file can still be restored safely.

    v88 A4: the caller's own session row is never replaced — restoring the
    backup's `user_sessions` used to delete it, so the next step of the
    restore (or any later call) failed with 401 mid-restore.
    v88 A34: a backup from a machine with a different admin name must still
    restore. Only a file with NO admin at all is refused; when the current
    admin is missing from the file, the current admin row is kept.
    """
    preserve_session_id = _normalize_session_id(preserve_session_id)
    if not isinstance(tables, dict):
        raise HTTPException(status_code=400, detail="قالب جداول سرور نامعتبر است")
    clean = {}
    for name, _model, columns in _SERVER_TABLE_SPECS:
        rows = tables.get(name)
        if rows is None:
            continue
        if not isinstance(rows, list):
            raise HTTPException(status_code=400, detail=f"جدول {name} نامعتبر است")
        parsed = []
        seen_ids = set()
        seen_usernames = set()
        for row in rows:
            if not isinstance(row, dict):
                raise HTTPException(status_code=400, detail=f"ردیف {name} نامعتبر است")
            item = _clean_server_table_row(name, columns, row)
            if item.get("id") is not None:
                if item["id"] in seen_ids:
                    raise HTTPException(status_code=400, detail=f"ردیف تکراری در جدول {name} (id={item['id']})")
                seen_ids.add(item["id"])
            if name == "users" and item.get("username"):
                if item["username"] in seen_usernames:
                    raise HTTPException(status_code=400, detail=f"نام کاربری تکراری در فایل پشتیبان: {item['username']}")
                seen_usernames.add(item["username"])
            parsed.append(item)
        clean[name] = parsed
    # Never restore a file that would leave no admin account at all.
    # v88 A34: the file's admin may have a different name than the current
    # operator — that is fine; the current admin row is kept below.
    preserve_admin_id = None
    admin_preserved = False
    if "users" in clean:
        users = clean["users"]
        if not any(u.get("is_admin") for u in users):
            raise HTTPException(
                status_code=400,
                detail="فایل پشتیبان شامل هیچ حساب ادمینی نیست")
        if not any(u.get("username") == admin_username for u in users):
            current = db.query(User).filter_by(username=admin_username).first()
            if current is not None:
                preserve_admin_id = current.id
                admin_preserved = True
    if commit:
        db.execute(text("BEGIN IMMEDIATE"))
    for name, model, _columns in _SERVER_TABLE_SPECS:
        if name not in clean:
            continue
        if name == "users" and preserve_admin_id is not None:
            # Keep the current admin row; a backup row with the same id
            # must not overwrite it.
            db.query(model).filter(model.id != preserve_admin_id).delete(
                synchronize_session=False)
            for item in clean[name]:
                if item.get("id") == preserve_admin_id:
                    continue
                db.add(model(**item))
            continue
        if name == "user_sessions" and preserve_session_id:
            # v88 A4: the caller's session survives the restore.
            db.query(model).filter(model.id != preserve_session_id).delete(
                synchronize_session=False)
            for item in clean[name]:
                if item.get("id") == preserve_session_id:
                    continue
                db.add(model(**item))
            continue
        db.query(model).delete(synchronize_session=False)
        for item in clean[name]:
            if name == "part_images":
                item = {**item, "image": b"", "thumb": None}
            db.add(model(**item))
    if commit:
        db.commit()
    else:
        db.flush()
    session_preserved = False
    if preserve_session_id:
        session_preserved = (db.query(UserSession).filter_by(
            id=preserve_session_id).first() is not None)
    return {"restored": {name: len(rows) for name, rows in clean.items()},
            "admin_preserved": admin_preserved,
            "session_preserved": session_preserved}


def _build_backup_payload(db: Session) -> dict:
    """The same JSON the manual «دانلود پشتیبان» produces, built server-side."""
    row = db.query(AppState).filter(AppState.id == 1).first()
    try:
        stored = json.loads(row.data) if row and row.data else {}
    except (TypeError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    _merge_state_collections(db, stored)
    data = {}
    for k, v in stored.items():
        if k.endswith("Vis") or k == "logs":
            continue
        data[k] = v
    data["logs"] = _warehouse_log_payloads(db)  # oldest-first, like the file
    logs = db.query(Log).order_by(Log.timestamp.desc(), Log.id.desc()).all()
    data["serverHistory"] = history_payload(logs)
    data["serverTables"] = _server_tables_payload(db)
    data["_meta"] = {"app": "inventory", "backupVersion": 4,
                     "exportedAt": server_now().isoformat() + "Z",
                     "stateVersion": row.version if row else 0}
    return data

# ==== Streaming incremental backup (v3.8.0) ====
# Layout in the configured destination (documented for the user in
# README.txt at its root):
#   README.txt                 Persian guide to the whole folder
#   media/parts/<sha>.<ext>    shared image pool; each photo stored ONCE,
#                              only new/changed photos are copied (incremental)
#   snapshots/<date-time>/     one dated backup:
#       README.txt             what this snapshot contains, with counts
#       manifest.json          machine-readable index (counts, hashes, media list)
#       data/backup.json       all non-image data, streamed row by row
# A snapshot + the media pool = complete backup. Manual download builds
# the same structure as one zip, streamed to a temp file (never RAM).
BACKUP_README = """راهنمای پوشه پشتیبان‌های Inventory_Project
==========================================

این پوشه پشتیبان‌های خودکار نرم‌افزار انبار است. ساختار آن:

snapshots/    هر پوشه داخل آن یک پشتیبان با تاریخ و ساعت است، مثلاً
              snapshots/2026-12-18-2130
              داخل هر پشتیبان:
                data/backup.json   همه داده‌ها به‌جز عکس‌ها:
                                   قطعات، پروژه‌ها، سفارش‌های خرید،
                                   فروشندگان، کاربران و تمام سوابق
                                   و لاگ‌های خرید از ابتدا.
                manifest.json      شناسنامه پشتیبان: تاریخ، تعداد
                                   قطعه/سفارش/لاگ/عکس و فهرست عکس‌ها.
                README.txt         توضیح همان پشتیبان با تعدادها.

media/parts/  عکس‌های قطعات. هر عکس فقط یک بار اینجا ذخیره می‌شود
              (نام فایل، هش خود عکس است) و همه پشتیبان‌ها از همین
              پوشه مشترک استفاده می‌کنند؛ برای همین پشتیبان روزانه
              فقط عکس‌های جدید را کپی می‌کند و حجمش کم می‌ماند.

نکته‌های مهم:
- برای بازیابی کامل، یک پوشه snapshots به‌همراه پوشه media لازم است.
  هیچ‌کدام را جدا از دیگری حذف یا جابه‌جا نکنید.
- بازیابی از داخل خود نرم‌افزار انجام می‌شود: تنظیمات، پشتیبان‌گیری،
  دکمه بازیابی کنار هر پشتیبان.
- اگر می‌خواهید پشتیبان را به کامپیوتر دیگری ببرید، از داخل نرم‌افزار
  «دانلود پشتیبان» بگیرید؛ یک فایل زیپ کامل شامل داده و عکس‌ها می‌سازد.
- پشتیبان‌های قدیمی‌تر از 30 روز (به‌جز 5 تای آخر) خودکار حذف می‌شوند
  و عکس‌هایی که دیگر در هیچ پشتیبانی نیستند هم پاک می‌شوند.
"""


def _backup_stamp() -> str:
    return server_now().strftime("%Y-%m-%d-%H%M%S")


def _stream_backup_json(db: Session, fh) -> dict:
    """Write the backup payload to binary fh row by row (v3.8.0).

    Same JSON shape as _build_backup_payload, but warehouse logs, audit
    history and server tables are streamed with yield_per, so memory
    stays flat no matter how many years of logs exist.
    """
    row = db.query(AppState).filter(AppState.id == 1).first()
    try:
        stored = json.loads(row.data) if row and row.data else {}
    except (TypeError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    _merge_state_collections(db, stored)
    counts = {}
    w = lambda text: fh.write(text.encode("utf-8"))
    w("{")
    first = True
    for k, v in stored.items():
        if k.endswith("Vis") or k == "logs":
            continue
        if not first:
            w(",")
        first = False
        w(json.dumps(k, ensure_ascii=False) + ":"
          + json.dumps(v, ensure_ascii=False))
        if isinstance(v, list):
            counts[k] = len(v)
    # Warehouse logs: payload column already holds the exact row JSON.
    w(',"logs":[')
    n = 0
    for (payload,) in (db.query(WarehouseLog.payload)
                       .order_by(WarehouseLog.id.asc())
                       .yield_per(1000)):
        if n:
            w(",")
        w(payload or "{}")
        n += 1
    counts["logs"] = n
    w('],"serverHistory":[')
    n = 0
    for log in (db.query(Log).order_by(Log.timestamp.desc(), Log.id.desc())
                .yield_per(1000)):
        if n:
            w(",")
        w(json.dumps({
            "timestamp": log.timestamp.isoformat() if log.timestamp else None,
            "user": log.user, "action_type": log.action_type,
            "item_id": log.item_id, "details": log.details,
        }, ensure_ascii=False))
        n += 1
    counts["serverHistory"] = n
    w('],"serverTables":{')
    for ti, (name, model, columns) in enumerate(_SERVER_TABLE_SPECS):
        if ti:
            w(",")
        w(json.dumps(name) + ":[")
        n = 0
        for rec in db.query(model).yield_per(1000):
            if n:
                w(",")
            w(json.dumps({c: _stamp_iso(getattr(rec, c)) for c in columns},
                         ensure_ascii=False))
            n += 1
        counts[name] = n
        w("]")
    w('},"_meta":' + json.dumps({
        "app": "inventory", "backupVersion": 4,
        "exportedAt": server_now().isoformat() + "Z",
        "stateVersion": row.version if row else 0}, ensure_ascii=False))
    w("}")
    return counts


def _backup_media_files(db: Session) -> list:
    """[(file_name, source_path, size)] for every stored part image."""
    out, seen = [], set()
    for file_name, in db.query(PartImage.file_name).yield_per(1000):
        if not file_name or file_name in seen:
            continue
        path = _media_path(file_name)
        if path and os.path.isfile(path):
            seen.add(file_name)
            out.append((file_name, path, os.path.getsize(path)))
    return out


def _sync_media_pool(db: Session, dest: str) -> dict:
    """Copy only missing photos into dest/media/parts (incremental)."""
    pool = os.path.join(dest, "media", "parts")
    os.makedirs(pool, exist_ok=True)
    files = _backup_media_files(db)
    copied = copied_bytes = 0
    for file_name, src, size in files:
        target = os.path.join(pool, file_name)
        if os.path.isfile(target) and os.path.getsize(target) == size:
            continue
        tmp = target + ".tmp-" + secrets.token_hex(4)
        with open(src, "rb") as fin, open(tmp, "wb") as fout:
            while True:
                chunk = fin.read(1024 * 256)
                if not chunk:
                    break
                fout.write(chunk)
        os.replace(tmp, target)
        copied += 1
        copied_bytes += size
    return {"files": files, "copied": copied, "copiedBytes": copied_bytes,
            "totalBytes": sum(size for _n, _p, size in files)}


def _snapshot_readme(stamp: str, counts: dict, media: dict,
                     kind: str) -> str:
    return (
        "پشتیبان Inventory_Project\n"
        "===========================\n\n"
        f"تاریخ و ساعت: {stamp}\n"
        f"نوع: {kind}\n\n"
        "محتوای این پوشه:\n"
        "  data/backup.json  همه داده‌ها به‌جز عکس‌ها\n"
        "  manifest.json     شناسنامه و فهرست دقیق محتوا\n"
        "  README.txt        همین فایل\n\n"
        f"تعداد قطعه: {counts.get('parts', 0)}\n"
        f"تعداد پروژه: {counts.get('projects', 0)}\n"
        f"تعداد سفارش خرید: {counts.get('purchase_orders', 0)}\n"
        f"تعداد رویداد و لاگ انبار و خرید: {counts.get('logs', 0)}\n"
        f"تعداد رکورد تاریخچه کاربران: {counts.get('serverHistory', 0)}\n"
        f"تعداد عکس قطعات: {len(media['files'])} "
        f"({media['totalBytes'] / 1048576:.1f} MB)\n\n"
        "عکس‌ها در پوشه مشترک media/parts در ریشه محل پشتیبان هستند و\n"
        "در manifest.json فهرست شده‌اند. برای بازیابی کامل، این پوشه و\n"
        "پوشه media باید کنار هم بمانند. بازیابی از داخل نرم‌افزار:\n"
        "تنظیمات، پشتیبان‌گیری، دکمه بازیابی کنار همین پشتیبان.\n")


def _write_backup_snapshot(dest_dir: str, prefix: str, db: Session) -> str:
    """One dated snapshot folder + incremental media pool (v3.8.0).

    Returns the snapshot folder name. Written to a temp folder and
    renamed into place, so a crash never leaves a half snapshot that
    looks complete.
    """
    dest = (dest_dir or "").strip()
    if not dest:
        raise ValueError("محل ذخیره تنظیم نشده است")
    os.makedirs(os.path.join(dest, "snapshots"), exist_ok=True)
    with open(os.path.join(dest, "README.txt"), "w", encoding="utf-8") as fh:
        fh.write(BACKUP_README)
    media = _sync_media_pool(db, dest)
    stamp = _backup_stamp()
    kind = ("پشتیبان قبل از بازیابی" if prefix == PRE_RESTORE_PREFIX
            else "پشتیبان خودکار")
    name = prefix + stamp
    final = os.path.join(dest, "snapshots", name)
    suffix = 1
    while os.path.exists(final):
        suffix += 1
        name = f"{prefix}{stamp}-{suffix}"
        final = os.path.join(dest, "snapshots", name)
    tmp = final + ".tmp-" + secrets.token_hex(4)
    os.makedirs(os.path.join(tmp, "data"))
    try:
        data_path = os.path.join(tmp, "data", "backup.json")
        with open(data_path, "wb") as fh:
            counts = _stream_backup_json(db, fh)
        digest = hashlib.sha256()
        with open(data_path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 256)
                if not chunk:
                    break
                digest.update(chunk)
        manifest = {
            "app": "inventory", "format": "snapshot-1",
            "name": name, "kind": kind,
            "createdAt": server_now().isoformat() + "Z",
            "counts": counts,
            "dataFile": "data/backup.json",
            "dataBytes": os.path.getsize(data_path),
            "dataSha256": digest.hexdigest(),
            "mediaDir": "media/parts",
            "mediaFiles": [n for n, _p, _s in media["files"]],
            "mediaBytes": media["totalBytes"],
            "mediaCopiedThisRun": media["copied"],
        }
        with open(os.path.join(tmp, "manifest.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=2)
        with open(os.path.join(tmp, "README.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write(_snapshot_readme(stamp, counts, media, kind))
        os.replace(tmp, final)
    except Exception:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return name


def _write_backup_zip_file(db: Session, zip_path: str) -> dict:
    """Stream a complete portable zip to zip_path (manual download).

    Same documented structure as a snapshot, plus media/parts files,
    so the zip alone restores on a new machine. Nothing is held in RAM:
    JSON is streamed into the zip and photos are copied from disk.
    """
    media_files = _backup_media_files(db)
    stamp = _backup_stamp()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", BACKUP_README)
        with zf.open("data/backup.json", "w") as fh:
            hashing = _HashingWriter(fh)
            counts = _stream_backup_json(db, hashing)
        manifest = {
            "app": "inventory", "format": "snapshot-1",
            "name": "inventory-backup-" + stamp, "kind": "پشتیبان دستی",
            "createdAt": server_now().isoformat() + "Z",
            "counts": counts, "dataFile": "data/backup.json",
            "dataBytes": hashing.nbytes,
            "dataSha256": hashing.digest.hexdigest(),
            "mediaDir": "media/parts",
            "mediaFiles": [n for n, _p, _s in media_files],
            "mediaBytes": sum(size for _n, _p, size in media_files),
        }
        zf.writestr("manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("snapshot-README.txt", _snapshot_readme(
            stamp, counts,
            {"files": media_files, "totalBytes": manifest["mediaBytes"]},
            "پشتیبان دستی"))
        for file_name, path, _size in media_files:
            zf.write(path, "media/parts/" + file_name)
    return manifest


def _prune_auto_backups(dest_dir: str):
    """Keep snapshots from the last 30 days (and always the 5 newest),
    drop legacy zip/json files the same way, then GC pool photos that
    no remaining snapshot references."""
    import shutil
    dest = (dest_dir or "").strip()
    if not dest:
        return
    cutoff = time.time() - AUTO_BACKUP_KEEP_DAYS * 86400
    snap_root = os.path.join(dest, "snapshots")
    try:
        snaps = [n for n in os.listdir(snap_root)
                 if n.startswith(AUTO_BACKUP_PREFIX)
                 and os.path.isdir(os.path.join(snap_root, n))]
    except OSError:
        snaps = []
    entries = []
    for n in snaps:
        try:
            entries.append((n, os.path.getmtime(os.path.join(snap_root, n))))
        except OSError:
            continue
    entries.sort(key=lambda e: e[1], reverse=True)
    for i, (n, mtime) in enumerate(entries):
        if i >= AUTO_BACKUP_KEEP_MIN and mtime < cutoff:
            shutil.rmtree(os.path.join(snap_root, n), ignore_errors=True)
    # Legacy single-file backups from older versions.
    try:
        names = [n for n in os.listdir(dest)
                 if n.startswith(AUTO_BACKUP_PREFIX)
                 and n.endswith((".json", ".zip"))]
    except OSError:
        names = []
    legacy = []
    for n in names:
        try:
            legacy.append((n, os.path.getmtime(os.path.join(dest, n))))
        except OSError:
            continue
    legacy.sort(key=lambda e: e[1], reverse=True)
    for i, (n, mtime) in enumerate(legacy):
        if i >= AUTO_BACKUP_KEEP_MIN and mtime < cutoff:
            try:
                os.remove(os.path.join(dest, n))
            except OSError:
                pass
    # Pool GC: only when at least one snapshot manifest is readable, so
    # a broken destination never wipes the photos.
    referenced, manifests = set(), 0
    try:
        remaining = os.listdir(snap_root)
    except OSError:
        remaining = []
    for n in remaining:
        try:
            with open(os.path.join(snap_root, n, "manifest.json"),
                      encoding="utf-8") as fh:
                manifest = json.load(fh)
            referenced.update(manifest.get("mediaFiles") or [])
            manifests += 1
        except Exception:
            continue
    if not manifests:
        return
    pool = os.path.join(dest, "media", "parts")
    try:
        pool_files = os.listdir(pool)
    except OSError:
        return
    for n in pool_files:
        if n not in referenced and _media_path(n):
            try:
                os.remove(os.path.join(pool, n))
            except OSError:
                pass


def _run_auto_backup(db: Session) -> str:
    """Do one automatic backup now; returns the file name. Raises on failure."""
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    err = _backup_dest_error(dest)
    if err:
        raise ValueError(err)
    name = _write_backup_snapshot(dest, AUTO_BACKUP_PREFIX, db)
    _prune_auto_backups(dest)
    now = server_now()
    cfg.last_auto_at = now
    cfg.last_auto_file = name
    cfg.last_auto_error = ""
    cfg.next_run_at = now + timedelta(hours=max(1, int(cfg.interval_hours or 24)))
    db.commit()
    # The Settings card's «آخرین پشتیبان‌گیری» shows the newest backup of any kind.
    _record_backup_download(db, "خودکار (سرور)")
    log_action(db, "server", "backup_download",
               details=f"پشتیبان خودکار ذخیره شد — {name}")
    return name


@app.post("/api/audit/backup")
def audit_backup(payload: dict, db: Session = Depends(get_db),
                 admin: AuthUser = Depends(require_admin)):
    """Record a backup download / restore in the user-activity trail (admin only)."""
    kind = ((payload or {}).get("action") or "").strip()
    if kind not in ("download", "restore"):
        raise HTTPException(status_code=400, detail="نوع عملیات نامعتبر است")
    counts = (payload or {}).get("counts") or {}
    parts = []
    if isinstance(counts, dict):
        for key, label in BACKUP_AUDIT_FIELDS:
            value = counts.get(key)
            if isinstance(value, int) and 0 <= value <= 10_000_000:
                parts.append(f"{_fa(value)} {label}")
    summary = "، ".join(parts) if parts else "بدون شمارش"
    if kind == "download":
        # Shared marker first: the card keeps showing the newest backup
        # even after the audit row below ages out of the pruned table.
        _record_backup_download(db, admin.username)
        log_action(db, admin.username, "backup_download",
                   details=f"فایل پشتیبان دانلود شد — {summary}")
    else:
        log_action(db, admin.username, "backup_restore",
                   details=f"پشتیبان بازیابی شد — {summary}")
    return {"ok": True}


@app.get("/api/backup/last")
def get_last_backup(db: Session = Depends(get_db),
                    user: AuthUser = Depends(require_session)):
    """Newest backup download — readable by every signed-in user.

    Reading it from /api/history is not an option: that trail is a record
    of who did what and stays admin-only, while the backup card is not.
    """
    return _backup_state_payload(db)


@app.get("/api/backup/config")
def get_backup_config(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Automatic-backup settings (admin only)."""
    return _backup_config_payload(db)


@app.put("/api/backup/config")
def set_backup_config(payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Save the automatic-backup settings (admin only).

    The interval must be at least 1 hour and, when enabled, the destination
    must be set and must not be on the OS drive. Saving with auto-backup
    enabled restarts the countdown from now.
    """
    payload = payload or {}
    enabled = bool(payload.get("enabled"))
    try:
        interval = int(payload.get("intervalHours") or 0)
    except (TypeError, ValueError):
        interval = 0
    dest = str(payload.get("destDir") or "").strip()
    if enabled:
        if interval < 1:
            raise HTTPException(status_code=400, detail="فاصلهٔ زمانی باید حداقل 1 ساعت باشد")
        err = _backup_dest_error(dest)
        if err:
            raise HTTPException(status_code=400, detail=err)
    cfg = _get_backup_config(db)
    cfg.enabled = enabled
    cfg.interval_hours = max(1, interval) if interval else 24
    cfg.dest_dir = dest
    cfg.last_auto_error = ""
    if enabled:
        cfg.next_run_at = server_now() + timedelta(hours=max(1, interval))
    else:
        cfg.next_run_at = None
    db.commit()
    return {"ok": True, **_backup_config_payload(db)}


@app.get("/api/backup/files")
def list_backup_files(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Backups in the configured destination (admin only).

    v3.8.0 snapshots (dated folders under snapshots/) plus legacy
    single-file zip/json backups from older versions.
    """
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    if not dest:
        return {"files": [], "dest": "", "error": "محل ذخیره تنظیم نشده است"}
    files = []
    snap_root = os.path.join(dest, "snapshots")
    try:
        snap_names = os.listdir(snap_root)
    except OSError:
        snap_names = []
    for n in snap_names:
        path = os.path.join(snap_root, n)
        if not (n.startswith((AUTO_BACKUP_PREFIX, PRE_RESTORE_PREFIX))
                and os.path.isdir(path)):
            continue
        manifest = {}
        try:
            with open(os.path.join(path, "manifest.json"),
                      encoding="utf-8") as fh:
                manifest = json.load(fh)
        except Exception:
            pass
        try:
            st = os.stat(path)
        except OSError:
            continue
        size = int(manifest.get("dataBytes") or 0)
        files.append({
            "name": n, "kind": "snapshot",
            "mtime": manifest.get("createdAt") or
                     datetime.utcfromtimestamp(st.st_mtime).isoformat() + "Z",
            "size": size, "sizeLabel": _backup_size_label(size),
            "counts": manifest.get("counts") or {},
            "mediaCount": len(manifest.get("mediaFiles") or []),
        })
    try:
        names = [n for n in os.listdir(dest)
                 if (n.startswith(AUTO_BACKUP_PREFIX)
                     or n.startswith(PRE_RESTORE_PREFIX))
                 and n.endswith((".json", ".zip"))]
    except OSError as e:
        if not files:
            return {"files": [], "dest": dest,
                    "error": f"دسترسی به محل ذخیره ممکن نیست: {e}"}
        names = []
    for n in names:
        try:
            st = os.stat(os.path.join(dest, n))
        except OSError:
            continue
        files.append({
            "name": n, "kind": "file",
            "mtime": datetime.utcfromtimestamp(st.st_mtime).isoformat() + "Z",
            "size": st.st_size,
            "sizeLabel": _backup_size_label(st.st_size),
            "counts": {}, "mediaCount": 0,
        })
    files.sort(key=lambda f: f["mtime"], reverse=True)
    return {"files": files, "dest": dest, "error": ""}


def _snapshot_dir(dest: str, name: str) -> str:
    """Validated snapshot folder path, or '' (no traversal, known prefix)."""
    if not name or "/" in name or "\\" in name or ".." in name:
        return ""
    if not name.startswith((AUTO_BACKUP_PREFIX, PRE_RESTORE_PREFIX)):
        return ""
    path = os.path.join(dest, "snapshots", name)
    return path if os.path.isdir(path) else ""


@app.get("/api/backup/files/{name}")
def download_backup_file(name: str, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Download one backup (admin only).

    A snapshot is zipped on the fly from disk (data + manifest + README
    + its media from the shared pool) into a temp file; a legacy file
    is served as-is.
    """
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(status_code=400, detail="نام فایل نامعتبر است")
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    if not dest:
        raise HTTPException(status_code=404, detail="فایل پشتیبان پیدا نشد")
    snap = _snapshot_dir(dest, name)
    if snap:
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix=".inventory-backup-",
                                   suffix=".zip", dir=APP_DIR)
        os.close(fd)
        try:
            with open(os.path.join(snap, "manifest.json"),
                      encoding="utf-8") as fh:
                manifest = json.load(fh)
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("README.txt", BACKUP_README)
                for arc in ("manifest.json", "README.txt",
                            "data/backup.json"):
                    src = os.path.join(snap, *arc.split("/"))
                    if os.path.isfile(src):
                        zf.write(src, "snapshot-README.txt"
                                 if arc == "README.txt" else arc)
                for file_name in manifest.get("mediaFiles") or []:
                    if not _media_path(file_name or ""):
                        continue
                    src = os.path.join(dest, "media", "parts", file_name)
                    if os.path.isfile(src):
                        zf.write(src, "media/parts/" + file_name)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        return FileResponse(
            tmp, filename=name + ".zip", media_type="application/zip",
            background=BackgroundTask(os.remove, tmp))
    if not (name.startswith(AUTO_BACKUP_PREFIX)
            or name.startswith(PRE_RESTORE_PREFIX)) \
            or not name.endswith((".json", ".zip")):
        raise HTTPException(status_code=400, detail="نام فایل نامعتبر است")
    path = os.path.join(dest, name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="فایل پشتیبان پیدا نشد")
    return FileResponse(path, filename=name,
                        media_type="application/zip" if name.endswith(".zip")
                        else "application/json")


@app.post("/api/backup/files/{name}/restore")
def restore_backup_file(name: str, db: Session = Depends(get_db),
                        admin: AuthUser = Depends(require_admin),
                        x_edit_token: Optional[str] = Header(None),
                        x_session_id: Optional[str] = Header(None)):
    """Restore a dated snapshot (or legacy zip) directly from disk.

    v3.8.15: the browser used to download the whole snapshot as a
    blob and upload it back; at 15-year volume that round-trip is
    the fragile part. The server now streams it in place with the
    same staged, atomic restore as an uploaded zip.
    """
    try:
        require_clock_ok(db)
        _extend_edit_lock_for_restore(db, admin.username, x_edit_token)
        if "/" in name or "\\" in name or ".." in name:
            raise HTTPException(status_code=400, detail="نام فایل نامعتبر است")
        cfg = _get_backup_config(db)
        dest = (cfg.dest_dir or "").strip()
        if not dest:
            raise HTTPException(status_code=404, detail="فایل پشتیبان پیدا نشد")
        snap = _snapshot_dir(dest, name)
        if snap:
            result = _restore_from_snapshot(db, admin, x_edit_token,
                                            x_session_id, dest, snap)
        elif (name.startswith((AUTO_BACKUP_PREFIX, PRE_RESTORE_PREFIX))
              and name.endswith(".zip")
              and os.path.isfile(os.path.join(dest, name))):
            result = _restore_from_zip(db, admin, x_edit_token,
                                       x_session_id, os.path.join(dest, name))
        else:
            raise HTTPException(status_code=404, detail="فایل پشتیبان پیدا نشد")
        _record_state_rev(result["version"], admin.username,
                          scopes=["inv", "pal", "prj", "pur", "log"], full=True)
        log_action(db, admin.username, "backup_restore",
                   details=f"پشتیبان {name} بازیابی شد")
        return {"ok": True, "version": result["version"],
                "mediaFiles": result["mediaFiles"],
                "mediaMissing": result["mediaMissing"],
                "logs": result["logs"]}
    finally:
        # Release exclusive maintenance even when the restore
        # failed; a failed restore must not block the warehouse.
        try:
            db.rollback()
            db.execute(text("BEGIN IMMEDIATE"))
            _release_maintenance(db, admin.username, x_edit_token)
            db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass


@app.post("/api/backup/run")
def run_backup_now(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Run one automatic backup immediately (admin only)."""
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    err = _backup_dest_error(dest)
    if err:
        raise HTTPException(status_code=400, detail=err)
    try:
        name = _run_auto_backup(db)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)[:300])
    return {"ok": True, "file": name}


@app.post("/api/backup/pre-restore")
def pre_restore_snapshot(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Save a snapshot of the current data before a restore (admin only).

    Only writes when an auto-backup destination is configured; otherwise it
    is a no-op — the restore safeguard still offers a manual download.
    """
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    if not dest or _backup_dest_error(dest):
        return {"ok": True, "file": None}
    try:
        name = _write_backup_snapshot(dest, PRE_RESTORE_PREFIX, db)
    except Exception as e:
        return {"ok": False, "file": None, "detail": str(e)[:300]}
    return {"ok": True, "file": name}

@app.get("/api/backup/server-tables")
def export_server_tables(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Critical server-side rows for the manual backup file (admin only)."""
    return _server_tables_payload(db)


@app.put("/api/backup/server-tables")
def import_server_tables(payload: dict, db: Session = Depends(get_db),
                         admin: AuthUser = Depends(require_admin),
                         x_session_id: Optional[str] = Header(None),
                         x_edit_token: Optional[str] = Header(None)):
    """Restore those rows; old backup files without them are a no-op.

    v88 A4: the caller's session id rides along so the restore keeps that
    session alive instead of killing the operator mid-restore.
    """
    require_clock_ok(db)
    _validate_backup_meta((payload or {}).get("_meta"))
    tables = (payload or {}).get("tables")
    if tables is None:
        return {"ok": True, "restored": {}}
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, admin.username)
    _acquired = _maintenance_ownership(db, admin.username, x_edit_token)
    result = _restore_server_tables(db, admin.username, tables,
                                    x_session_id, commit=False)
    restored = result.get("restored") or {}
    if any(restored.values()):
        _insert_warehouse_logs(db, [{
            "id": secrets.token_urlsafe(18),
            "ts": server_now().isoformat() + "Z", "user": admin.username,
            "action": "restore", "actionType": "state_restore",
            "entityType": None, "entityId": None, "partId": None,
            "partName": "بازیابی پشتیبان",
            "details": "جدول‌های سرور از فایل پشتیبان بازیابی شد: "
                       + "، ".join(f"{k}: {v}" for k, v in restored.items() if v),
            "note": "", "qty": None, "eventStatus": "completed"}])
    if _acquired:
        _release_maintenance(db, admin.username, _acquired)
    db.commit()
    return {"ok": True, **result}


# ==== Partial updates + yearly archive (v3.7.0) ====
# The common small edits (stock in/out, one BOM quantity) no longer need
# the whole state uploaded: these endpoints change one row server-side,
# write the warehouse log, bump the version and record live-sync scopes.

@app.patch("/api/parts/{part_id}/qty")
def patch_part_qty(part_id: str, payload: dict, db: Session = Depends(get_db),
                   user: AuthUser = Depends(require_session),
                   x_edit_token: Optional[str] = Header(None)):
    """Set or adjust one part's stock quantity (delta or absolute qty)."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    current = check_edit_permission(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    if not (current.is_admin or getattr(current, "perm_stock_io", False)
            or getattr(current, "perm_warehouse_full", False)):
        raise HTTPException(status_code=403, detail="اجازهٔ تغییر موجودی ندارید")
    body = payload or {}
    op_id = _clean_op_id(body.get("opId"))
    seen = _op_seen(db, op_id, user.username, "part_qty:" + str(part_id),
                    payload={k: v for k, v in body.items()
                             if k != "opId"})
    if seen is not None:
        return seen
    state, data = _load_state_payload(db)
    part = next((x for x in data.get("parts", []) if isinstance(x, dict)
                 and str(x.get("id")) == str(part_id)), None)
    if not part:
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    try:
        old_qty = float(part.get("qty") or 0)
    except (TypeError, ValueError):
        old_qty = 0.0
    if body.get("delta") is not None:
        delta = _finite_number(body["delta"], "مقدار نامعتبر است",
                               lo=-_MAX_QTY, hi=_MAX_QTY)
        new_qty = old_qty + delta
    elif body.get("qty") is not None:
        new_qty = _finite_number(body["qty"], "مقدار نامعتبر است",
                                 lo=0, hi=_MAX_QTY)
        delta = new_qty - old_qty
    else:
        raise HTTPException(status_code=400, detail="مقدار جدید مشخص نشده است")
    if new_qty < 0:
        raise HTTPException(status_code=400, detail="موجودی نمی‌تواند منفی باشد")
    if body.get("expectedQty") is not None:
        expected_qty = _finite_number(body["expectedQty"],
                                      "مقدار مورد انتظار نامعتبر است",
                                      lo=-_MAX_QTY, hi=_MAX_QTY)
        if abs(expected_qty - old_qty) > 1e-9:
            raise HTTPException(
                status_code=409,
                detail="موجودی هم‌زمان تغییر کرده است؛ صفحه تازه شد، دوباره تلاش کنید")
    _reserved_now = sum(
        float(r.get("qty") or 0) for r in data.get("reservations", [])
        if isinstance(r, dict) and str(r.get("partId")) == str(part_id)
        and r.get("status") != "pending")
    if new_qty + 1e-9 < _reserved_now and new_qty < old_qty - 1e-9:
        raise HTTPException(
            status_code=409,
            detail="موجودی نمی‌تواند از مقدار رزروشده کمتر شود؛ موجودی قابل دسترس کافی نیست")
    # Same future-date rule as the state-save path: a stock-in buyDate or
    # a stock-out exitDate may be today or in the past, never future.
    _today = (server_now() + TEHRAN_OFFSET).date().isoformat()
    for _key, _label in (("buyDate", "تاریخ خرید"), ("exitDate", "تاریخ خروج")):
        _raw = str(body.get(_key) or "")[:10]
        if _raw:
            _iso = _parts_export_normalize_date(_raw)
            if not _iso:
                raise HTTPException(status_code=400,
                                    detail=f"{_label} نامعتبر است")
            if _iso > _today:
                raise HTTPException(
                    status_code=400,
                    detail=f"{_label} نمی‌تواند در آینده باشد")
    part["qty"] = int(new_qty) if float(new_qty).is_integer() else new_qty
    action = "in" if delta > 0 else "out" if delta < 0 else "edit"
    if delta:
        data.setdefault("logs", []).append(_warehouse_event(
            user.username, action, "part_" + action,
            str(part.get("name") or ""),
            ("ورود موجودی" if delta > 0 else "خروج موجودی")
            + " — کد انبار: " + str(part.get("stockCode") or ""),
            entity_type="parts", entity_id=part_id, part_id=part_id,
            stock_code=str(part.get("stockCode") or ""),
            qty=abs(delta), qty_before=old_qty, qty_after=new_qty,
            delta=delta, source=str(body.get("source") or "")[:200],
            project=str(body.get("project") or "")[:200],
            note=str(body.get("note") or "")[:500],
            purchase_order_code=str(body.get("purchaseOrderCode") or "")[:100],
            buy_date=str(body.get("buyDate") or "")[:10],
            exit_date=str(body.get("exitDate") or "")[:10]))
    if delta > 0:
        _fulfil_pending_reservations(data, part_id)
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version,
              "part": {"id": part_id, "qty": part["qty"]}}
    _op_record(db, op_id, user.username, "part_qty:" + str(part_id),
               result, payload={k: v for k, v in body.items()
                                if k != "opId"})
    db.commit()
    _record_state_rev(version, user.username, scopes=["inv", "pur", "log"])
    return result


@app.patch("/api/prj-items/{item_id}/qty")
def patch_prj_item_qty(item_id: str, payload: dict,
                       db: Session = Depends(get_db),
                       user: AuthUser = Depends(require_session),
                       x_edit_token: Optional[str] = Header(None)):
    """Set one BOM row's quantity without uploading the whole state."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    current = check_edit_permission(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    _check_no_maintenance(db, user.username, x_edit_token)
    if not (current.is_admin or getattr(current, "perm_projects_full", False)):
        raise HTTPException(status_code=403, detail="اجازهٔ ویرایش پروژه ندارید")
    state, data = _load_state_payload(db)
    item = next((x for x in data.get("prjItems", []) if isinstance(x, dict)
                 and str(x.get("id")) == str(item_id)), None)
    if not item:
        raise HTTPException(status_code=404, detail="ردیف BOM پیدا نشد")
    _body = payload or {}
    _op_id = _clean_op_id(_body.get("opId"))
    _seen = _op_seen(db, _op_id, user.username,
                     "prj_item_qty:" + str(item_id),
                     payload={k: v for k, v in _body.items()
                              if k != "opId"})
    if _seen is not None:
        return _seen
    new_qty = _finite_number(_body.get("qty"),
                             "تعداد در BOM باید عدد صحیح حداقل 1 باشد",
                             lo=1, hi=_MAX_QTY, integer=True)
    if not math.isfinite(new_qty) or new_qty < 0:
        raise HTTPException(status_code=400, detail="تعداد نمی‌تواند منفی باشد")
    old_qty = item.get("qty")
    if (payload or {}).get("expectedQty") is not None:
        try:
            expected_qty = float(payload["expectedQty"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="مقدار مورد انتظار نامعتبر است")
        if abs(expected_qty - float(old_qty or 0)) > 1e-9:
            raise HTTPException(
                status_code=409,
                detail="تعداد این ردیف هم‌زمان تغییر کرده است؛ صفحه تازه شد، دوباره تلاش کنید")
    item["qty"] = int(new_qty) if float(new_qty).is_integer() else new_qty
    if not _audit_equal(old_qty, new_qty):
        _proj = next((x for x in data.get("projects", []) or []
                      if isinstance(x, dict)
                      and str(x.get("id")) == str(item.get("prjId"))), {})
        _part = next((x for x in data.get("parts", []) or []
                      if isinstance(x, dict)
                      and str(x.get("id")) == str(item.get("partId"))), {})
        _title = item.get("name") or _part.get("name") or "ردیف BOM"
        data.setdefault("logs", []).append(_warehouse_event(
            user.username, "edit", "project_bom", str(_title),
            "تغییر BOM — پروژه: " + str(_proj.get("name") or "پروژه حذف‌شده")
            + " — قطعه: " + str(_title),
            entity_type="projects", entity_id=str(item.get("prjId") or ""),
            part_id=item.get("partId"),
            stock_code=str(_part.get("stockCode") or item.get("stockCode") or ""),
            qty=new_qty, qty_before=old_qty, qty_after=new_qty,
            delta=(new_qty - float(old_qty or 0)),
            project=str(_proj.get("name") or ""),
            changes=[{"label": "تعداد در BOM",
                      "before": _fmt_qty(old_qty or 0),
                      "after": _fmt_qty(new_qty)}]))
    version = _save_state_with_version(db, state, data)
    result = {"ok": True, "version": version,
              "item": {"id": item_id, "qty": item["qty"]}}
    _op_record(db, _op_id, user.username,
               "prj_item_qty:" + str(item_id), result,
               payload={k: v for k, v in _body.items() if k != "opId"})
    db.commit()
    _record_state_rev(version, user.username, scopes=["prj", "pur", "log"])
    return result


@app.post("/api/archive/year")
def archive_year(payload: dict, db: Session = Depends(get_db),
                 admin: AuthUser = Depends(require_admin)):
    """Export one Gregorian year's logs + finished orders to archives/.

    Copy, not move: the active database keeps everything (indexed, it
    stays fast), and the archive file is the cold, searchable record
    for that year. Nothing is deleted.
    """
    require_clock_ok(db)
    try:
        year = int((payload or {}).get("year"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="سال نامعتبر است")
    if year < 2000 or year > 2100:
        raise HTTPException(status_code=400, detail="سال نامعتبر است")
    start = datetime(year, 1, 1, tzinfo=timezone.utc).timestamp()
    end = datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp()
    logs = (db.query(WarehouseLog.payload)
            .filter(WarehouseLog.ts_utc >= start, WarehouseLog.ts_utc < end)
            .order_by(WarehouseLog.id.asc()).all())
    orders = (db.query(PurchaseOrder)
              .filter(PurchaseOrder.status.in_(("completed", "canceled")),
                      PurchaseOrder.created_at >= datetime(year, 1, 1),
                      PurchaseOrder.created_at < datetime(year + 1, 1, 1))
              .order_by(PurchaseOrder.id.asc()).all())
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    name = f"archive_{year}.json"
    path = os.path.join(ARCHIVE_DIR, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({
            "year": year,
            "exportedAt": server_now().isoformat() + "Z",
            "warehouseLogs": [json.loads(r[0]) for r in logs],
            "purchaseOrders": [_purchase_order_row(po) for po in orders],
        }, fh, ensure_ascii=False)
    os.replace(tmp, path)
    log_action(db, admin.username, "backup_download",
               details=f"آرشیو سال {year} ساخته شد — {name}")
    return {"ok": True, "file": name, "logs": len(logs),
            "purchaseOrders": len(orders),
            "size": os.path.getsize(path)}


@app.get("/api/archive/list")
def list_archives(admin: AuthUser = Depends(require_admin)):
    try:
        names = sorted(n for n in os.listdir(ARCHIVE_DIR)
                       if n.startswith("archive_") and n.endswith(".json"))
    except OSError:
        names = []
    return {"files": [{"name": n,
                       "size": os.path.getsize(os.path.join(ARCHIVE_DIR, n))}
                      for n in names]}



# ==== Admin storage / cache inspector (v3.8.3) ====
def _dir_stats(path):
    files = 0
    total = 0
    try:
        for root, _dirs, names in os.walk(path):
            for name in names:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                    files += 1
                except OSError:
                    pass
    except OSError:
        pass
    return {"files": files, "bytes": total}


def _file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


@app.get("/api/admin/storage-stats")
def storage_stats(db: Session = Depends(get_db),
                  admin: AuthUser = Depends(require_admin)):
    """Admin-only storage inspector: DB, logs, media, backups, disk.

    Table sizes come from SQLite dbstat when available; row counts
    and payload bytes are always reported so the numbers stay honest
    even without dbstat.
    """
    import shutil as _sh
    tables = []
    dbstat = {}
    try:
        for name, size in db.execute(text(
                "SELECT name, SUM(pgsize) FROM dbstat GROUP BY name")):
            dbstat[name] = int(size or 0)
    except Exception:
        db.rollback()
    names = [r[0] for r in db.execute(text(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"))]
    for name in names:
        try:
            count = db.execute(text(
                'SELECT COUNT(*) FROM "%s"' % name)).scalar() or 0
        except Exception:
            db.rollback()
            count = 0
        tables.append({"name": name, "rows": int(count),
                       "bytes": dbstat.get(name)})
    tables.sort(key=lambda t: (t["bytes"] or 0, t["rows"]), reverse=True)

    def _sum(sql):
        try:
            return int(db.execute(text(sql)).scalar() or 0)
        except Exception:
            db.rollback()
            return 0

    logs = {
        "warehouse": {
            "rows": _sum("SELECT COUNT(*) FROM warehouse_logs"),
            "payloadBytes": _sum(
                "SELECT COALESCE(SUM(LENGTH(payload)),0) "
                "FROM warehouse_logs"),
            "searchBytes": _sum(
                "SELECT COALESCE(SUM(LENGTH(search_text)),0) "
                "FROM warehouse_logs"),
            "oldest": db.execute(text(
                "SELECT MIN(ts) FROM warehouse_logs")).scalar() or "",
            "newest": db.execute(text(
                "SELECT MAX(ts) FROM warehouse_logs")).scalar() or "",
            "byKind": [{"kind": k or "other", "rows": int(c)}
                       for k, c in db.execute(text(
                           "SELECT kind, COUNT(*) FROM warehouse_logs "
                           "GROUP BY kind ORDER BY COUNT(*) DESC"))],
        },
        "history": {
            "rows": _sum("SELECT COUNT(*) FROM history"),
            "payloadBytes": _sum(
                "SELECT COALESCE(SUM(LENGTH(details)),0) FROM history"),
        },
        "purchaseOrders": {
            "rows": _sum("SELECT COUNT(*) FROM purchase_orders"),
        },
        "stateCollections": [
            {"collection": c, "rows": int(n), "bytes": int(b or 0)}
            for c, n, b in db.execute(text(
                "SELECT collection, COUNT(*), SUM(LENGTH(payload)) "
                "FROM state_collections GROUP BY collection"))],
    }
    state_row = db.query(AppState).filter(AppState.id == 1).first()
    media = _dir_stats(MEDIA_DIR)
    media_rows = _sum("SELECT COUNT(*) FROM part_images")
    thumb_bytes = _sum(
        "SELECT COALESCE(SUM(LENGTH(thumb)),0) FROM part_images")
    referenced = {r[0] for r in db.execute(text(
        "SELECT file_name FROM part_images "
        "WHERE file_name IS NOT NULL AND file_name != ''"))}
    orphan_files = 0
    orphan_bytes = 0
    try:
        for name in os.listdir(MEDIA_DIR):
            if name not in referenced:
                orphan_files += 1
                orphan_bytes += _file_size(os.path.join(MEDIA_DIR, name))
    except OSError:
        pass
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    backup = {"dest": dest, "enabled": bool(cfg.enabled),
              "lastRun": cfg.last_auto_at.isoformat() + "Z"
              if cfg.last_auto_at else "",
              "lastError": cfg.last_auto_error or ""}
    if dest and os.path.isdir(dest):
        backup["snapshots"] = _dir_stats(os.path.join(dest, "snapshots"))
        backup["mediaPool"] = _dir_stats(
            os.path.join(dest, "media", "parts"))
        backup["total"] = _dir_stats(dest)
    root = os.path.dirname(APP_DIR)
    try:
        usage = _sh.disk_usage(root)
        disk = {"total": usage.total, "free": usage.free,
                "used": usage.used}
    except OSError:
        disk = {"total": 0, "free": 0, "used": 0}
    page_count = _sum("PRAGMA page_count")
    page_size = _sum("PRAGMA page_size")
    freelist = _sum("PRAGMA freelist_count")
    return {
        "database": {
            "bytes": _file_size(DB_PATH),
            "walBytes": _file_size(DB_PATH + "-wal"),
            "shmBytes": _file_size(DB_PATH + "-shm"),
            "pageBytes": page_count * page_size,
            "freePagesBytes": freelist * page_size,
            "stateBlobBytes": len(state_row.data.encode("utf-8"))
            if state_row and state_row.data else 0,
            "stateVersion": state_row.version if state_row else 0,
        },
        "tables": tables,
        "logs": logs,
        "media": {**media, "rows": media_rows,
                  "thumbBytes": thumb_bytes,
                  "orphanFiles": orphan_files,
                  "orphanBytes": orphan_bytes},
        "archives": _dir_stats(ARCHIVE_DIR),
        "serverLogs": _dir_stats(os.path.join(root, "logs")),
        "backup": backup,
        "disk": disk,
    }


@app.post("/api/admin/storage-check")
def storage_check(db: Session = Depends(get_db),
                  admin: AuthUser = Depends(require_admin)):
    """Admin-only SQLite quick integrity check."""
    try:
        rows = [r[0] for r in db.execute(text("PRAGMA quick_check"))]
    except Exception as exc:
        db.rollback()
        return {"ok": False, "result": str(exc)}
    return {"ok": rows == ["ok"], "result": "; ".join(rows[:5])}



# ==== Mouser Search API integration (v3.8.4) ====
_MOUSER_API = "https://api.mouser.com/api/v1/search/partnumber"
# Clean Persian guidance for every Mouser failure. Raw response bodies
# (Akamai "Access Denied" HTML, API error text) must NEVER reach the UI:
# they are meaningless to the user and once rendered as garbage in the
# part popup. Classify the failure, then show only these messages.
_MOUSER_NO_KEY = ("کلید API سایت Mouser تنظیم نشده است؛ ادمین باید آن را "
                  "در تب تنظیمات، بخش «اتصال Mouser» وارد کند.")
_MOUSER_BAD_KEY = ("کلید API سایت Mouser پذیرفته نشد؛ کلید را در تب "
                   "تنظیمات، بخش «اتصال Mouser» بررسی کنید. ممکن است "
                   "VPN هم وصل نباشد (Mouser به VPN نیاز دارد).")
_MOUSER_BLOCKED = ("Mouser درخواست را مسدود کرد. ممکن است اینترنت قطع "
                   "باشد یا VPN وصل نباشد (Mouser به VPN نیاز دارد). "
                   "اینترنت و VPN را بررسی کنید و دوباره تلاش کنید؛ "
                   "اگر باز هم نشد، کلید API را در تب تنظیمات بررسی کنید.")
_MOUSER_NETWORK = ("ارتباط با Mouser برقرار نشد. ممکن است اینترنت قطع "
                   "باشد یا VPN وصل نباشد (Mouser به VPN نیاز دارد). "
                   "اینترنت و VPN را بررسی کنید و دوباره تلاش کنید.")
_MOUSER_RATE = ("محدودیت تعداد درخواست Mouser رسیده است؛ کمی صبر کنید "
                "و دوباره تلاش کنید.")


def _get_mouser_config(db: Session) -> MouserConfig:
    row = db.query(MouserConfig).filter(MouserConfig.id == 1).first()
    if row is None:
        row = MouserConfig(id=1)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def _mouser_masked(key: str) -> str:
    key = (key or "").strip()
    if len(key) <= 12:
        return "••••" if key else ""
    return key[:4] + "••••••••" + key[-4:]


def _mouser_config_view(cfg: MouserConfig) -> dict:
    return {
        "hasKey": bool((cfg.api_key or "").strip()),
        "maskedKey": _mouser_masked(cfg.api_key),
        "currencySeen": cfg.currency_seen or "",
        "lastTestOk": bool(cfg.last_test_ok),
        "lastTestAt": cfg.last_test_at.isoformat() + "Z"
        if cfg.last_test_at else "",
        "lastTestError": cfg.last_test_error or "",
    }


def _mouser_host_ok(host: str) -> bool:
    """True only when Mouser is the registrable domain label.

    mouser.com, www.mouser.com, eu.mouser.com, mouser.de and
    www.mouser.co.uk pass; mouser.evil.com and evil-mouser.com do
    not. The old `"mouser" in host.split(".")` check accepted
    mouser.evil.com, which made the datasheet proxy an SSRF oracle
    for any attacker-registered mouser.<anything> host (v3.8.36)."""
    labels = [x for x in (host or "").lower().strip(".").split(".") if x]
    if len(labels) < 2:
        return False
    if labels[-2] == "mouser":
        return True
    return (len(labels) >= 3 and labels[-3] == "mouser"
            and labels[-2] in ("co", "com", "org", "net", "ac")
            and len(labels[-1]) == 2)


def _mouser_url_ok(url: str, path_prefix: str = "") -> bool:
    """https URL on a real Mouser host, no credentials, no odd port."""
    try:
        parsed = urllib.parse.urlparse(url or "")
        port = parsed.port
    except Exception:
        return False
    return (parsed.scheme == "https"
            and _mouser_host_ok(parsed.hostname or "")
            and not parsed.username and not parsed.password
            and port in (None, 443)
            and (not path_prefix
                 or parsed.path.startswith(path_prefix)))


def _mouser_search(api_key: str, part_number: str) -> list:
    """One SearchByPartNumber call; returns the Parts list.

    Raises HTTPException with a Persian, admin-actionable message:
    a network failure and a rejected key look different to Mouser
    but the fix differs (VPN vs key), so both are named.
    """
    import urllib.error
    import urllib.request
    body = json.dumps({"SearchByPartRequest": {
        "mouserPartNumber": part_number,
        "partSearchOptions": "Exact"}}).encode("utf-8")
    req = urllib.request.Request(
        _MOUSER_API + "?apiKey=" + urllib.parse.quote(api_key, safe=""),
        data=body,
        headers={"Content-Type": "application/json",
                 "Accept": "application/json",
                 "User-Agent": "InventoryProject"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw_bytes = resp.read(2_000_001)
        if len(raw_bytes) > 2_000_000:
            raise HTTPException(status_code=502, detail=_MOUSER_BLOCKED)
        data = json.loads(raw_bytes.decode("utf-8", "replace"))
        if not isinstance(data, dict):
            raise HTTPException(status_code=502, detail=_MOUSER_BLOCKED)
    except urllib.error.HTTPError as exc:
        # Never read/forward the body: a 403 here is Akamai's HTML
        # "Access Denied" page (no VPN), not user-actionable text.
        if exc.code == 401:
            detail = _MOUSER_BAD_KEY
        elif exc.code == 429:
            raise HTTPException(status_code=429, detail=_MOUSER_RATE)
        elif exc.code == 400:
            raise HTTPException(
                status_code=400,
                detail="شماره قطعه برای جستجو در Mouser معتبر نیست")
        else:
            detail = _MOUSER_BLOCKED
        raise HTTPException(status_code=502, detail=detail)
    except (ValueError, TypeError):
        # HTTP 200 but not JSON: the block page again, not a network cut.
        raise HTTPException(status_code=502, detail=_MOUSER_BLOCKED)
    except Exception:
        raise HTTPException(status_code=502, detail=_MOUSER_NETWORK)
    errors = data.get("Errors") or []
    if errors:
        # Classify from the API text internally; never show it raw.
        msg = " ".join(str(e.get("Message") or "") for e in errors
                       if isinstance(e, dict)).lower()
        if any(w in msg for w in ("no result", "not found",
                                  "no matching")):
            return []
        if any(w in msg for w in ("api key", "apikey", "unauthor",
                                  "invalid key", "authentication")):
            detail = _MOUSER_BAD_KEY
        elif any(w in msg for w in ("rate", "too many", "limit",
                                    "quota", "exceeded")):
            detail = _MOUSER_RATE
        else:
            detail = _MOUSER_BLOCKED
        raise HTTPException(status_code=502, detail=detail)
    parts = ((data.get("SearchResults") or {}).get("Parts")) or []
    if not isinstance(parts, list):
        return []
    return [x for x in parts if isinstance(x, dict)]


def _mouser_parse_link(url: str):
    """(manufacturer, mpn) from a Mouser product link, else ('','')."""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return "", ""
    host = (parsed.hostname or "").lower()
    if not _mouser_host_ok(host):
        return "", ""
    seg = [urllib.parse.unquote(x) for x in parsed.path.split("/") if x]
    # /en/ProductDetail/<Manufacturer>/<MPN>
    for i, part in enumerate(seg):
        if part.lower() == "productdetail" and i + 2 < len(seg) + 1 \
                and i + 2 <= len(seg) - 1:
            return seg[i + 1].replace("-", " "), seg[i + 2]
    return "", ""


def _mouser_pick(parts: list, url: str, mpn: str, manufacturer: str):
    """Choose the exact part: identical ProductDetailUrl (the qs in
    the user's link) wins, then MPN+manufacturer, then MPN alone.

    Never fall back to the first search result: warehouse stock codes
    are internal (e.g. R-1206-154), so a search for one can return
    unrelated parts, and in a batch chunk the first result may belong
    to a different item. No exact match means not found (None), so
    nothing wrong is cached or auto-linked onto the part. When the
    manufacturer is known, an MPN match from another manufacturer is
    not accepted either."""
    if url:
        link_mfr, link_mpn = _mouser_parse_link(url)
        for part in parts:
            part_url = part.get("ProductDetailUrl") or ""
            if part_url == url:
                return part
            # Same product page under another locale/host or with a
            # different qs: the manufacturer/MPN path segments match.
            got_mfr, got_mpn = _mouser_parse_link(part_url)
            if link_mpn and got_mpn.lower() == link_mpn.lower() \
                    and got_mfr.lower() == link_mfr.lower():
                return part
    mpn_l = (mpn or "").strip().lower()
    if not mpn_l:
        return None
    # Link slugs ("Microchip-Technology") and API names ("Microchip")
    # differ, so compare alphanumeric skeletons both ways round.
    def _skel(s):
        return "".join(ch for ch in (s or "").lower() if ch.isalnum())
    mfr_s = _skel(manufacturer)
    _aliases = {"ti": "texasinstruments",
                "st": "stmicroelectronics",
                "onsemiconductor": "onsemi",
                "nxpsemiconductors": "nxp",
                "microchiptechnology": "microchip"}
    def _mfr_match(part_mfr):
        a = _aliases.get(mfr_s, mfr_s)
        b = _aliases.get(_skel(part_mfr), _skel(part_mfr))
        if not a or not b:
            return False
        # Exact skeleton/alias only: prefix matching let "Micro"
        # claim Microchip parts (v3.8.36 audit).
        return a == b
    def _one(matches):
        """The single distinct Mouser part among matches, else None.

        Several exact-MPN results (different manufacturers, or
        packaging variants with different Mouser numbers/prices) are
        ambiguous identity: picking the first silently caches one
        variant's price/stock onto the part. A saved link (handled
        above) is the way to disambiguate (v3.8.36)."""
        distinct = {}
        for part in matches:
            distinct[(part.get("MouserPartNumber") or "").lower()
                     or id(part)] = part
        return next(iter(distinct.values())) if len(distinct) == 1 \
            else None
    if mfr_s:
        hit = _one([part for part in parts
                    if (part.get("ManufacturerPartNumber") or "").lower()
                    == mpn_l and _mfr_match(part.get("Manufacturer"))])
        if hit is not None:
            return hit
    else:
        hit = _one([part for part in parts
                    if (part.get("ManufacturerPartNumber") or "").lower()
                    == mpn_l])
        if hit is not None:
            return hit
    return _one([part for part in parts
                 if (part.get("MouserPartNumber") or "").lower() == mpn_l
                 and (not mfr_s
                      or _mfr_match(part.get("Manufacturer")))])


def _mouser_num(value):
    """Finite non-negative float, else None (NaN/Inf/negative/garbage
    from the API must never reach the UI, the cache or JSON output —
    json.dumps(NaN) produces invalid JSON the browser rejects)."""
    import math
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num >= 0 else None


def _mouser_str(value, cap=1000):
    return str(value)[:cap] if isinstance(value, (str, int, float)) \
        and not isinstance(value, bool) else ""


def _mouser_dict_list(value, cap=100):
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:cap]:
        if isinstance(item, dict):
            out.append({str(k)[:80]: _mouser_str(v, 500)
                        for k, v in item.items()})
        elif isinstance(item, (str, int, float)):
            out.append(_mouser_str(item, 500))
    return out


def _mouser_normalize(part: dict) -> dict:
    if not isinstance(part, dict):
        part = {}
    breaks = []
    for b in part.get("PriceBreaks") or []:
        if not isinstance(b, dict):
            continue
        price = _mouser_num(b.get("RawPrice"))
        qty = _mouser_num(b.get("Quantity"))
        breaks.append({"qty": int(qty) if qty else None,
                       "price": price,
                       "priceText": _mouser_str(b.get("Price"), 60),
                       "currency": _mouser_str(b.get("Currency"), 12)})
    breaks = [b for b in breaks if b["price"] is not None]
    breaks.sort(key=lambda b: (b["qty"] is None, b["qty"] or 0))
    currency = breaks[0]["currency"] if breaks else ""
    if currency:
        breaks = [b for b in breaks
                  if not b["currency"] or b["currency"] == currency]
    stock_num = _mouser_num(
        str(part.get("AvailabilityInStock") or "").replace(",", ""))
    def _safe_url(value):
        url = _mouser_str(value, 2000)
        return url if _mouser_url_ok(url) else ""
    weight = part.get("UnitWeightKg")
    return {
        "mouserPartNumber": _mouser_str(part.get("MouserPartNumber"), 200),
        "manufacturerPartNumber":
            _mouser_str(part.get("ManufacturerPartNumber"), 200),
        "manufacturer": _mouser_str(part.get("Manufacturer"), 200),
        "description": _mouser_str(part.get("Description")),
        "category": _mouser_str(part.get("Category"), 300),
        "availability": _mouser_str(part.get("Availability"), 300),
        "stock": int(stock_num) if stock_num is not None else 0,
        "factoryStock": _mouser_str(part.get("FactoryStock"), 100),
        "onOrder": _mouser_dict_list(part.get("AvailabilityOnOrder")),
        "leadTime": _mouser_str(part.get("LeadTime"), 100),
        "lifecycle": _mouser_str(part.get("LifecycleStatus"), 100),
        "rohs": _mouser_str(part.get("ROHSStatus"), 100),
        "min": _mouser_str(part.get("Min"), 50),
        "mult": _mouser_str(part.get("Mult"), 50),
        "priceBreaks": breaks,
        "price": breaks[0]["price"] if breaks else None,
        "currency": currency,
        "imagePath": _safe_url(part.get("ImagePath")),
        "dataSheetUrl": _safe_url(part.get("DataSheetUrl")),
        "productDetailUrl": _safe_url(part.get("ProductDetailUrl")),
        "attributes": _mouser_dict_list(part.get("ProductAttributes")),
        "alternatePackagings":
            _mouser_dict_list(part.get("AlternatePackagings")),
        "suggestedReplacement":
            _mouser_str(part.get("SuggestedReplacement"), 200),
        "unitWeightKg": _mouser_num(
            weight.get("UnitWeight") if isinstance(weight, dict) else None),
        "compliance": _mouser_dict_list(part.get("ProductCompliance")),
        "tradeCompliance": _mouser_dict_list(part.get("TradeCompliance")),
        "infoMessages": _mouser_dict_list(part.get("InfoMessages")),
        "restriction": _mouser_str(part.get("RestrictionMessage"), 500),
    }

@app.get("/api/mouser/config")
def mouser_config(db: Session = Depends(get_db),
                  admin: AuthUser = Depends(require_admin)):
    return _mouser_config_view(_get_mouser_config(db))


@app.post("/api/mouser/config")
def mouser_config_save(payload: dict, db: Session = Depends(get_db),
                       admin: AuthUser = Depends(require_admin)):
    cfg = _get_mouser_config(db)
    payload = payload or {}
    if payload.get("clearKey"):
        cfg.api_key = ""
        cfg.currency_seen = ""
        cfg.last_test_ok = False
        cfg.last_test_at = None
        cfg.last_test_error = ""
        # Data fetched under the old account must not outlive it.
        db.query(MouserDailyCache).delete(synchronize_session=False)
    elif "apiKey" in payload:
        key = str(payload.get("apiKey") or "").strip()
        if key:
            if len(key) > 200 or "•" in key or any(
                    c.isspace() or ord(c) < 32 for c in key):
                raise HTTPException(status_code=400,
                                    detail="کلید API معتبر نیست")
            if key != (cfg.api_key or ""):
                db.query(MouserDailyCache).delete(
                    synchronize_session=False)
                cfg.currency_seen = ""
                cfg.last_test_ok = False
                cfg.last_test_at = None
                cfg.last_test_error = ""
            cfg.api_key = key
    cfg.updated_at = datetime.utcnow()
    db.commit()
    return _mouser_config_view(cfg)


@app.post("/api/mouser/test")
def mouser_test(payload: dict = None, db: Session = Depends(get_db),
                admin: AuthUser = Depends(require_admin)):
    """Verify the key (the one in the form, else the saved one)."""
    cfg = _get_mouser_config(db)
    key = str((payload or {}).get("apiKey") or "").strip() \
        or (cfg.api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail=_MOUSER_NO_KEY)
    require_clock_ok(db)
    _mouser_rate_gate(admin.username if admin else "", 10, "test")
    _mouser_pace()
    try:
        _mouser_fetch_lock_acquire()
        try:
            parts = _mouser_search(key, "2N7002")
        finally:
            _MOUSER_FETCH_LOCK.release()
    except HTTPException as exc:
        cfg.last_test_ok = False
        cfg.last_test_at = datetime.utcnow()
        cfg.last_test_error = str(exc.detail)[:300]
        db.commit()
        raise
    sample = _mouser_normalize(parts[0]) if parts else {}
    cfg.last_test_ok = True
    cfg.last_test_at = datetime.utcnow()
    cfg.last_test_error = ""
    if sample.get("currency"):
        cfg.currency_seen = sample["currency"]
    db.commit()
    return {"ok": True, "results": len(parts),
            "currency": sample.get("currency") or "",
            "sample": sample.get("mouserPartNumber") or "",
            "config": _mouser_config_view(cfg)}


_MOUSER_RATE = {}
_MOUSER_CALL_TIMES = []
import threading as _mouser_threading
_MOUSER_FETCH_LOCK = _mouser_threading.Lock()
_MOUSER_PACE_LOCK = _mouser_threading.Lock()


_MOUSER_RATE_LOCK = _mouser_threading.Lock()


def _mouser_rate_gate(username, limit, bucket="fetch"):
    """Any logged-in user may spend Mouser quota (v3.8.35, his decision:
    preview users included) — the daily cache, not a role gate, is what
    protects the quota. Per-user rate limit still applies. Config/test
    stay admin-only and saving an image stays warehouse_full."""
    if not username:
        return  # direct internal call; HTTP layer always passes a user
    import time as _time
    now = _time.monotonic()
    key = (username, bucket)
    with _MOUSER_RATE_LOCK:
        hits = [t for t in _MOUSER_RATE.get(key, []) if now - t < 60]
        if len(hits) >= limit:
            raise HTTPException(
                status_code=429,
                detail="استعلام‌های Mouser بیش از حد سریع است؛ "
                       "یک دقیقه صبر کنید")
        hits.append(now)
        _MOUSER_RATE[key] = hits
        if len(_MOUSER_RATE) > 500:  # bound memory across accounts
            for stale in [k for k, v in _MOUSER_RATE.items()
                          if not v or now - v[-1] >= 60]:
                _MOUSER_RATE.pop(stale, None)


def _mouser_pace():
    """Reserve a slot under Mouser's 30 calls/minute across ALL
    users and sleep until it arrives. Callers pace BEFORE taking the
    fetch lock, so a queued batch never sleeps while holding it and
    other users' cached/chunk work can interleave (v3.8.36)."""
    import time as _time
    with _MOUSER_PACE_LOCK:
        now = _time.monotonic()
        _MOUSER_CALL_TIMES[:] = [t for t in _MOUSER_CALL_TIMES
                                 if now - t < 120]
        recent = [t for t in _MOUSER_CALL_TIMES if t <= now
                  and now - t < 60]
        future = [t for t in _MOUSER_CALL_TIMES if t > now]
        if len(recent) + len(future) < 30:
            slot = now
        else:
            window = sorted(recent + future)
            slot = window[-30] + 60
        _MOUSER_CALL_TIMES.append(slot)
        wait = max(0.0, slot - now)
    if wait:
        _time.sleep(wait)


def _mouser_fetch_lock_acquire():
    if not _MOUSER_FETCH_LOCK.acquire(timeout=30):
        raise HTTPException(
            status_code=429,
            detail="استعلام Mouser دیگری در حال انجام است؛ "
                   "چند لحظه صبر کنید و دوباره تلاش کنید")


def _mouser_tehran_date() -> str:
    return (server_now() + TEHRAN_OFFSET).date().isoformat()


def _mouser_cache_key(url, mpn, manufacturer) -> str:
    """Identity key: saved-link identity wins, else MPN+manufacturer.
    Keyed to the identity that produced the match, so changing a part's
    MPN/manufacturer/link can never inherit another part's cached data."""
    link_mfr, link_mpn = _mouser_parse_link(url or "")
    if link_mpn:
        mpn, manufacturer = link_mpn, link_mfr
    # Punctuation is identity in an MPN: ABC-123 and ABC123 are
    # different parts and must never share a cache row (the old
    # alphanumeric skeleton collided them). Only case/whitespace is
    # normalised, matching _mouser_pick's exact comparison.
    mpn_key = "".join((mpn or "").lower().split())
    mfr_skel = "".join(ch for ch in (manufacturer or "").lower()
                       if ch.isalnum())
    aliases = {"ti": "texasinstruments",
               "texasinstrumentsinc": "texasinstruments",
               "st": "stmicroelectronics",
               "stmicro": "stmicroelectronics",
               "onsemiconductor": "onsemi",
               "nxpsemiconductors": "nxp",
               "microchiptechnology": "microchip"}
    key = mpn_key + "|" + aliases.get(mfr_skel, mfr_skel)
    try:
        qs = urllib.parse.urlparse(url or "").query
    except Exception:
        qs = ""
    if qs:
        # A qs variant link may name a different packaging; it must
        # not inherit the plain link's cached price/stock.
        key += "|qs=" + qs.lower()
    return key


_MOUSER_CLEANUP_DATE = [""]


def _mouser_cache_cleanup(db) -> int:
    """Delete previous Tehran days' rows (lazy day-rollover cleanup).

    Runs at most once per Tehran date per process and never blocks
    serving today's cache when the delete itself fails."""
    today = _mouser_tehran_date()
    if _MOUSER_CLEANUP_DATE[0] == today:
        return 0
    try:
        n = (db.query(MouserDailyCache)
             .filter(MouserDailyCache.tehran_date != today)
             .delete(synchronize_session=False))
        if n:
            db.commit()
    except Exception:
        db.rollback()
        return 0
    _MOUSER_CLEANUP_DATE[0] = today
    return n


def _mouser_cache_get(db, keys):
    """{cache_key: payload} for today's rows — ONE indexed query."""
    if not keys:
        return {}
    today = _mouser_tehran_date()
    rows = (db.query(MouserDailyCache)
            .filter(MouserDailyCache.tehran_date == today,
                    MouserDailyCache.cache_key.in_(list(keys)))
            .all())
    out = {}
    for row in rows:
        try:
            payload = json.loads(row.payload_json or "{}")
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload:
            payload["fromCache"] = True
            out[row.cache_key] = payload
    return out


def _mouser_cache_put(db, key, payload, username, commit=True):
    today = _mouser_tehran_date()
    row = db.query(MouserDailyCache).filter(
        MouserDailyCache.cache_key == key).first()
    if row is None:
        row = MouserDailyCache(cache_key=key)
        db.add(row)
    row.tehran_date = today
    row.payload_json = json.dumps(payload, ensure_ascii=False,
                                  allow_nan=False)
    row.fetched_at = payload.get("fetchedAt") or ""
    row.fetched_by = username or ""
    if commit:
        db.commit()


def _mouser_cache_put_aliases(db, key, payload, username,
                              commit=True):
    """Store under the request key AND the resolved identity keys, so
    a later request that names the manufacturer (or the Mouser
    number) hits today's cache instead of spending another call."""
    _mouser_cache_put(db, key, payload, username, commit=False)
    for mpn in (payload.get("manufacturerPartNumber"),
                payload.get("mouserPartNumber")):
        if mpn:
            alias = _mouser_cache_key(
                "", mpn, payload.get("manufacturer") or "")
            if alias != key:
                _mouser_cache_put(db, alias, payload, username,
                                  commit=False)
    if commit:
        db.commit()  # one commit per part, aliases included


def _mouser_clean_term(value, label):
    if value is not None and not isinstance(value, str):
        raise HTTPException(status_code=400, detail=label)
    value = str(value or "").strip()
    if len(value) > 200 or "|" in value \
            or any(ord(c) < 32 for c in value):
        raise HTTPException(status_code=400, detail=label)
    return value


def _mouser_identity(url, mpn, manufacturer):
    """Reconcile link vs supplied identity: a saved Mouser link is
    the strongest identity and wins outright. The old merge let a
    mismatched supplied MPN be searched/picked and then cached under
    the link's key — poisoning that part's data for the whole day.
    Link-derived terms go through the same cleaning as direct ones
    (a %7C in the path must not inject pipe-separated searches)."""
    link_mfr, link_mpn = _mouser_parse_link(url or "")
    if link_mpn:
        return (_mouser_clean_term(link_mpn, "شماره قطعه نامعتبر است"),
                _mouser_clean_term(link_mfr, "نام سازنده نامعتبر است"))
    return mpn, manufacturer


@app.post("/api/mouser/part")
def mouser_part(payload: dict, db: Session = Depends(get_db),
                user: AuthUser = Depends(require_session)):
    """Full Mouser specs for one part, by link or part number.

    Cache-first within the Tehran day (v3.8.35): a result any user
    fetched today is served from mouser_daily_cache with zero API
    calls; only a cache miss spends quota, and its confirmed
    exact-match result is stored for everyone else that day."""
    payload = payload or {}
    url = str(payload.get("url") or "").strip()
    if len(url) > 2000:
        raise HTTPException(status_code=400,
                            detail="لینک Mouser معتبر نیست")
    mpn = _mouser_clean_term(payload.get("mpn"),
                             "شماره قطعه نامعتبر است")
    manufacturer = _mouser_clean_term(payload.get("manufacturer"),
                                      "نام سازنده نامعتبر است")
    mpn, manufacturer = _mouser_identity(url, mpn, manufacturer)
    if not mpn:
        raise HTTPException(
            status_code=400,
            detail="لینک Mouser یا شماره قطعه لازم است")
    _mouser_cache_cleanup(db)
    key_id = _mouser_cache_key(url, mpn, manufacturer)
    force = bool(payload.get("force"))
    if not force:
        hit = _mouser_cache_get(db, [key_id]).get(key_id)
        if hit is not None:
            if hit.get("_notFound"):
                raise HTTPException(
                    status_code=404,
                    detail="این قطعه در Mouser پیدا نشد")
            return hit  # cache reads are free: no rate gate, no quota
    require_clock_ok(db)
    cfg = _get_mouser_config(db)
    key = (cfg.api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail=_MOUSER_NO_KEY)
    _mouser_rate_gate(user.username if user else "", 60, "part")
    _mouser_pace()
    _mouser_fetch_lock_acquire()
    try:
        # Another user may have fetched it while we waited.
        if not force:
            hit = _mouser_cache_get(db, [key_id]).get(key_id)
            if hit is not None:
                if hit.get("_notFound"):
                    raise HTTPException(
                        status_code=404,
                        detail="این قطعه در Mouser پیدا نشد")
                return hit
        # Re-read the key inside the lock: a rotation while queued
        # must not spend the revoked key.
        cfg = _get_mouser_config(db)
        key = (cfg.api_key or "").strip()
        if not key:
            raise HTTPException(status_code=400, detail=_MOUSER_NO_KEY)
        parts = _mouser_search(key, mpn)
        picked = _mouser_pick(parts, url, mpn, manufacturer)
        if picked is None:
            # Negative-cache for the Tehran day: repeated clicks on a
            # part Mouser does not carry must not re-spend quota.
            _mouser_cache_put(
                db, key_id,
                {"_notFound": True,
                 "fetchedAt": server_now().isoformat() + "Z"},
                user.username if user else "")
            raise HTTPException(status_code=404,
                                detail="این قطعه در Mouser پیدا نشد")
        out = _mouser_normalize(picked)
        out["fetchedAt"] = server_now().isoformat() + "Z"
        out["fromCache"] = False
        _mouser_cache_put_aliases(db, key_id, out,
                                  user.username if user else "")
        if out.get("currency") and out["currency"] != cfg.currency_seen:
            cfg.currency_seen = out["currency"]
            db.commit()
        return out
    finally:
        _MOUSER_FETCH_LOCK.release()



@app.post("/api/mouser/batch")
def mouser_batch(payload: dict, db: Session = Depends(get_db),
                 user: AuthUser = Depends(require_session)):
    """Price/stock for many parts at once (parts-list columns).

    Cache-first within the Tehran day (v3.8.35): today's rows are read
    with one indexed query and cost zero API calls; only missing parts
    are fetched (10 pipe-separated part numbers per Mouser call, so a
    200-row page costs ~20 calls cold, 0 warm) and stored for every
    other user that day. Each item is matched by its stored link
    first, then MPN; unmatched items stay absent from results."""
    items = (payload or {}).get("items") or []
    if not isinstance(items, list) or len(items) > 500:
        raise HTTPException(status_code=400,
                            detail="حداکثر 500 قطعه در هر درخواست")
    prepared = []
    seen_ids = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "")
        if not item_id or item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        url = str(item.get("url") or "").strip()
        if len(url) > 2000:
            continue
        try:
            mpn = _mouser_clean_term(item.get("mpn"),
                                     "شماره قطعه نامعتبر است")
            manufacturer = _mouser_clean_term(
                item.get("manufacturer"), "نام سازنده نامعتبر است")
        except HTTPException:
            continue
        try:
            mpn, manufacturer = _mouser_identity(url, mpn, manufacturer)
        except HTTPException:
            continue  # one bad item must not kill the whole batch
        if mpn:
            prepared.append({"id": item_id,
                             "url": url, "mpn": mpn,
                             "manufacturer": manufacturer,
                             "key": _mouser_cache_key(url, mpn,
                                                      manufacturer)})
    _mouser_cache_cleanup(db)
    results = {}
    cached = _mouser_cache_get(db, [it["key"] for it in prepared])
    missing = []
    for it in prepared:
        info = cached.get(it["key"])
        if info is not None and not info.get("_notFound"):
            results[it["id"]] = info
        elif info is None:
            missing.append(it)
        # _notFound today: absent from results, zero quota re-spend
    calls = 0
    if missing:
        cfg = _get_mouser_config(db)
        key = (cfg.api_key or "").strip()
        if not key:
            if not results:
                raise HTTPException(status_code=400,
                                    detail=_MOUSER_NO_KEY)
            return {"results": results, "cached": len(results),
                    "fetched": 0, "calls": 0,
                    "cacheDate": _mouser_tehran_date()}
        require_clock_ok(db)
        _mouser_rate_gate(user.username if user else "", 30, "batch")
        by_key = {}
        for it in missing:
            by_key.setdefault(it["key"], []).append(it)
        uniq = [group[0] for group in by_key.values()]
        for start in range(0, len(uniq), 10):
            chunk = uniq[start:start + 10]
            _mouser_pace()  # sleep outside the fetch lock
            _mouser_fetch_lock_acquire()
            try:
                # Re-check: a concurrent user may have filled rows.
                again = _mouser_cache_get(
                    db, [it["key"] for it in chunk])
                todo = []
                for it in chunk:
                    info = again.get(it["key"])
                    if info is not None and not info.get("_notFound"):
                        for twin in by_key[it["key"]]:
                            results[twin["id"]] = info
                    elif info is None:
                        todo.append(it)
                if not todo:
                    continue
                cfg = _get_mouser_config(db)
                key = (cfg.api_key or "").strip()
                if not key:
                    raise HTTPException(status_code=400,
                                        detail=_MOUSER_NO_KEY)
                calls += 1
                try:
                    parts = _mouser_search(
                        key, "|".join(c["mpn"] for c in todo))
                except HTTPException as exc:
                    # Partial progress is real data (earlier chunks
                    # are cached): return it with the error instead
                    # of discarding the whole page's values.
                    if results:
                        return {"results": results,
                                "cached": sum(
                                    1 for v in results.values()
                                    if v.get("fromCache")),
                                "fetched": sum(
                                    1 for v in results.values()
                                    if not v.get("fromCache")),
                                "calls": calls, "partial": True,
                                "error": str(exc.detail),
                                "cacheDate": _mouser_tehran_date()}
                    raise
                for item in todo:
                    picked = _mouser_pick(parts, item["url"],
                                          item["mpn"],
                                          item["manufacturer"])
                    if picked is None:
                        _mouser_cache_put(
                            db, item["key"],
                            {"_notFound": True,
                             "fetchedAt":
                                 server_now().isoformat() + "Z"},
                            user.username if user else "",
                            commit=False)
                        continue
                    info = _mouser_normalize(picked)
                    info["fetchedAt"] = server_now().isoformat() + "Z"
                    info["fromCache"] = False
                    _mouser_cache_put_aliases(
                        db, item["key"], info,
                        user.username if user else "", commit=False)
                    if info.get("currency") and \
                            info["currency"] != cfg.currency_seen:
                        cfg.currency_seen = info["currency"]
                    for twin in by_key[item["key"]]:
                        results[twin["id"]] = info
                db.commit()  # one commit per 10-part chunk
            finally:
                _MOUSER_FETCH_LOCK.release()
    return {"results": results,
            "cached": sum(1 for v in results.values()
                          if v.get("fromCache")),
            "fetched": sum(1 for v in results.values()
                           if not v.get("fromCache")),
            "calls": calls, "cacheDate": _mouser_tehran_date()}


_MOUSER_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/131.0 Safari/537.36")


def _mouser_apex_url(url: str) -> str:
    """www.mouser.com -> mouser.com (apex); anything else unchanged.

    Mouser's Akamai protection answers Python clients on www.mouser.com
    with an HTML block page (HTTP 200, not an image/PDF), while the same
    path on the apex domain serves the real file — verified 2026-12-24
    from two networks for part images and a datasheet PDF. Regional
    hosts (www.mouser.de etc.) are blocked the same way, so only the
    exact www.mouser.com host is rewritten.
    """
    parsed = urllib.parse.urlparse(url or "")
    if (parsed.hostname or "").lower() == "www.mouser.com":
        return urllib.parse.urlunparse(parsed._replace(netloc="mouser.com"))
    return url


def _mouser_fetch(url: str, accept: str, timeout: int, max_bytes: int,
                  is_valid) -> bytes:
    """GET a Mouser file, apex domain first, one www fallback.

    Tries the apex rewrite first; if that errors or returns content the
    caller's is_valid rejects (the Akamai block page), retries once with
    the original URL. Returns the first valid body; if bodies came back
    but none was valid, returns the last body so the caller keeps its
    existing block-page message; if every attempt raised, re-raises the
    last network error so the caller keeps its network message.
    """
    import urllib.request
    if not _mouser_url_ok(url):
        raise ValueError("not a Mouser https URL")
    candidates = []
    apex = _mouser_apex_url(url)
    if apex != url:
        candidates.append(apex)
    candidates.append(url)

    class _MouserRedirect(urllib.request.HTTPRedirectHandler):
        # A redirect must stay on a real Mouser https host: following
        # one to an internal address would be SSRF by proxy.
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not _mouser_url_ok(newurl):
                raise ValueError("redirect off Mouser host")
            return super().redirect_request(
                req, fp, code, msg, headers, newurl)
    opener = urllib.request.build_opener(_MouserRedirect())
    last_data = None
    last_exc = None
    for candidate in candidates:
        req = urllib.request.Request(candidate, headers={
            "User-Agent": _MOUSER_BROWSER_UA, "Accept": accept})
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = resp.read(max_bytes + 1)
        except Exception as exc:
            last_exc = exc
            continue
        if is_valid(data):
            return data
        last_data = data
    if last_data is not None:
        return last_data
    raise last_exc


def _mouser_image_ok(data: bytes) -> bool:
    return len(data) <= PART_IMAGE_MAX_BYTES \
        and _detect_image_mime(data) is not None


def _mouser_hd_url(url: str) -> str:
    """HD twin of a Mouser thumbnail ImagePath, or the URL unchanged.

    The Search API only exposes the ~150px thumbnail
    (https://www.mouser.com/images/<manufacturer>/images/<file>_SPL.jpg),
    but the site zoom view serves a high-quality twin of the same file
    under /hd/ instead of /images/ (found by Amirhosein 2026-12-24,
    verified live: his sample 1200x800; on 20 random cached ImagePaths
    the twin existed for 11, 616-1200px; misses return HTML, so callers
    must fall back). Undocumented pattern: only the exact
    /images/<manufacturer>/images/<file> shape on a mouser.com host is
    rewritten; anything else is returned unchanged.
    """
    parsed = urllib.parse.urlparse(url or "")
    if (parsed.hostname or "").lower() not in ("www.mouser.com",
                                                "mouser.com"):
        return url
    parts = parsed.path.split("/")
    # ['', 'images', '<manufacturer>', 'images', '<file>', ...]
    if len(parts) >= 5 and parts[1] == "images" and parts[2] \
            and parts[3] == "images" and parts[4]:
        parts[3] = "hd"
        return urllib.parse.urlunparse(
            parsed._replace(path="/".join(parts)))
    return url


_MOUSER_IMAGE_ACCEPT = "image/webp,image/png,image/jpeg,*/*"


def _mouser_fetch_image(url: str, hd_only: bool = False):
    """(data, source_url) for a Mouser image, HD twin first.

    Tries the derived HD URL (apex-first with www fallback via
    _mouser_fetch); when it errors or returns a non-image (no HD twin,
    block page), falls back to the original thumbnail URL unless
    hd_only is set (bulk upgrade: the thumbnail is already stored, so
    re-fetching it would only waste a request). source_url is the URL
    the returned bytes actually came from. When every attempt returns
    a non-image body, that body is returned so callers keep their
    existing block-page message; network errors raise as before.
    """
    hd_url = _mouser_hd_url(url)
    if hd_url != url:
        try:
            data = _mouser_fetch(hd_url, _MOUSER_IMAGE_ACCEPT, timeout=30,
                                 max_bytes=PART_IMAGE_MAX_BYTES,
                                 is_valid=_mouser_image_ok)
        except Exception:
            if hd_only:
                raise
            data = None
        if data is not None and _mouser_image_ok(data):
            return data, hd_url
        if hd_only:
            return data, hd_url
    data = _mouser_fetch(url, _MOUSER_IMAGE_ACCEPT, timeout=30,
                         max_bytes=PART_IMAGE_MAX_BYTES,
                         is_valid=_mouser_image_ok)
    return data, url


def _image_long_side(data: bytes) -> int:
    """Long side in px of image bytes, 0 when undecodable."""
    if _PILImage is None or not data:
        return 0
    try:
        import io
        with _PILImage.open(io.BytesIO(data)) as img:
            return max(img.size)
    except Exception:
        return 0


@app.post("/api/mouser/image")
def mouser_image(payload: dict, db: Session = Depends(get_db),
                 user: AuthUser = Depends(require_session),
                 x_edit_token: Optional[str] = Header(None)):
    """Download the part image Mouser returns and store it."""
    require_clock_ok(db)
    check_permission(db, user.username, "warehouse_full")
    payload = payload or {}
    part_id = str(payload.get("partId") or "").strip()
    if not part_id or not _part_exists_in_state(db, part_id):
        raise HTTPException(status_code=404, detail="قطعه پیدا نشد")
    info = mouser_part(payload, db=db, user=user)
    image_url = info.get("imagePath") or ""
    if not image_url:
        raise HTTPException(status_code=404,
                            detail="Mouser برای این قطعه عکسی ندارد")
    try:
        data, fetched_url = _mouser_fetch_image(image_url)
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="دانلود عکس از Mouser ممکن نشد؛ ممکن است اینترنت "
                   "قطع باشد یا VPN وصل نباشد (Mouser به VPN نیاز "
                   "دارد). اطلاعات قطعه از API می‌آید، ولی عکس را "
                   "می‌توانید دستی بارگذاری کنید.")
    mime = _detect_image_mime(data)
    if mime is None or len(data) > PART_IMAGE_MAX_BYTES:
        raise HTTPException(
            status_code=502,
            detail="Mouser دانلود عکس را مسدود کرد؛ ممکن است اینترنت "
                   "قطع باشد یا VPN وصل نباشد (Mouser به VPN نیاز "
                   "دارد). عکس را می‌توانید دستی بارگذاری کنید.")
    raw_size = len(data)
    data, mime = _compress_part_image(data, mime)
    result = _store_part_image(db, part_id, data, mime, fetched_url,
                               original_size=raw_size, actor=user.username,
                               source_label="Mouser",
                               edit_token=x_edit_token or "")
    result["mouser"] = info
    return result


@app.get("/api/mouser/datasheet")
def mouser_datasheet(url: str, db: Session = Depends(get_db),
                     user: AuthUser = Depends(require_session)):
    """Proxy a Mouser datasheet PDF as a direct download."""
    _mouser_rate_gate(user.username if user else "", 30, "datasheet")
    parsed = urllib.parse.urlparse(url or "")
    if not _mouser_url_ok(url or "", "/datasheet/"):
        raise HTTPException(status_code=400,
                            detail="لینک دیتاشیت معتبر نیست")
    try:
        data = _mouser_fetch(
            url, "application/pdf,*/*", timeout=60,
            max_bytes=30 * 1024 * 1024,
            is_valid=lambda body: body.startswith(b"%PDF"))
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="دانلود دیتاشیت از Mouser ممکن نشد؛ ممکن است "
                   "اینترنت قطع باشد یا VPN وصل نباشد "
                   "(Mouser به VPN نیاز دارد).")
    if not data.startswith(b"%PDF") or len(data) > 30 * 1024 * 1024:
        # Oversize means the read was truncated: never hand back a
        # silently cut PDF as if it were the whole datasheet.
        raise HTTPException(
            status_code=502,
            detail="Mouser دانلود دیتاشیت را مسدود کرد؛ ممکن است "
                   "اینترنت قطع باشد یا VPN وصل نباشد "
                   "(Mouser به VPN نیاز دارد).")
    name = os.path.basename(parsed.path) or "datasheet.pdf"
    name = "".join(c for c in name if c.isalnum() or c in "._-") \
        or "datasheet.pdf"
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition":
                             'attachment; filename="%s"' % name,
                             "X-Content-Type-Options": "nosniff"})




@app.get("/api/backup/download")
def download_full_backup(db: Session = Depends(get_db),
                         admin: AuthUser = Depends(require_admin)):
    """Manual full backup zip, streamed to a temp file (v3.8.0).

    Structure: README.txt, manifest.json, snapshot-README.txt,
    data/backup.json, media/parts/<sha>.<ext> — documented inside.
    """
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix=".inventory-backup-", suffix=".zip",
                               dir=APP_DIR)
    os.close(fd)
    try:
        _write_backup_zip_file(db, tmp)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    stamp = _backup_stamp()
    _record_backup_download(db, admin.username)
    log_action(db, admin.username, "backup_download",
               details="فایل پشتیبان کامل (زیپ) دانلود شد")
    return FileResponse(
        tmp, filename=f"inventory-backup-{stamp}.zip",
        media_type="application/zip",
        background=BackgroundTask(os.remove, tmp))



# ==== Streaming restore (v3.8.15) ====
# The capacity proof showed restore breaking after ~6 years of daily
# purchases: the 64 MB request cap rejected the backup zip, and the
# handler json.loads-ed the whole backup.json (826 MB at 15 years)
# into RAM. This restore never holds the backup in memory:
#   1. the upload streams to a temp file beside the database;
#   2. backup.json is parsed incrementally (stdlib JSONDecoder over a
#      refilled buffer) and every row is validated and written into a
#      temporary staging SQLite file, in bounded batches;
#   3. media files are hash-validated in a staging folder;
#   4. only then, in ONE transaction on the live database, staged
#      rows replace the live tables via ATTACH + INSERT ... SELECT.
# Any failure before the single commit — corrupt, truncated, foreign
# or interrupted — leaves the current database exactly as it was.
_RESTORE_VALUE_CAP = 32 * 1024 * 1024  # one JSON value (a state list, a row)
_LOG_STAGE_COLS = ("log_key", "ts", "ts_utc", "action", "action_type",
                   "kind", "entity_type", "entity_id", "part_id",
                   "part_name", "qty", "user", "source", "project",
                   "details", "note", "search_text", "payload")


def _extend_edit_lock_for_restore(db, username, token):
    """Hold the edit lock for the whole restore, however long staging
    takes (a 15-year backup stages for minutes; the normal lock TTL
    is 90 s and the browser heartbeat may not survive the wait).
    Only extends a lock the caller already owns."""
    db.execute(text("BEGIN IMMEDIATE"))
    lock = owned_lock(db, "edit", username, token)
    lock.expires_at = datetime.utcnow() + timedelta(hours=2)
    _acquire_maintenance(db, username, token, hours=2)
    db.commit()
    return lock


def _restore_tmpdir() -> str:
    """Temp folder beside the database (same disk, real free space).

    The OS temp folder can be a small tmpfs or a nearly-full system
    drive; a 15-year backup staging area must live where the data
    lives. Cleaned up by the caller in a finally block.
    """
    import tempfile
    return tempfile.mkdtemp(prefix=".inventory-restore-", dir=APP_DIR)


def _check_restore_disk(needed_bytes: int):
    """Refuse early, in Persian, when the disk cannot hold staging."""
    import shutil
    try:
        free = shutil.disk_usage(APP_DIR).free
    except OSError:
        return
    if free < needed_bytes + 64 * 1024 * 1024:
        raise HTTPException(
            status_code=400,
            detail=("فضای خالی دیسک برای بازیابی کافی نیست؛ "
                    "حداقل حدود %d مگابایت فضای خالی لازم است"
                    % ((needed_bytes + 64 * 1024 * 1024) // (1024 * 1024))))


class _HashingWriter:
    """Binary writer wrapper that hashes and counts what passes."""

    def __init__(self, fh):
        self._fh = fh
        self.digest = hashlib.sha256()
        self.nbytes = 0

    def write(self, data):
        self.digest.update(data)
        self.nbytes += len(data)
        return self._fh.write(data)

    def flush(self):
        return self._fh.flush()


class _BackupJsonStream:
    """Incremental JSON reader over a binary stream.

    Parses one value at a time with json.JSONDecoder.raw_decode over
    a refilled text buffer; consumed text is dropped, so memory stays
    bounded by the largest single value (capped), never by the file.
    Also hashes/counts the raw bytes for manifest verification.
    """

    def __init__(self, fh):
        import codecs
        self._fh = fh
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        self._json = json.JSONDecoder()
        self._buf = ""
        self._pos = 0
        self._eof = False
        self.digest = hashlib.sha256()
        self.nbytes = 0

    def _invalid(self):
        raise HTTPException(status_code=400,
                            detail="فایل پشتیبان خراب یا ناقص است")

    def _fill(self):
        if self._eof:
            return False
        chunk = self._fh.read(1024 * 256)
        if not chunk:
            self._eof = True
            try:
                self._buf += self._decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                self._invalid()
            return False
        self.digest.update(chunk)
        self.nbytes += len(chunk)
        try:
            self._buf += self._decoder.decode(chunk)
        except UnicodeDecodeError:
            self._invalid()
        if self._pos > 1024 * 1024:
            self._buf = self._buf[self._pos:]
            self._pos = 0
        return True

    def _skip_ws(self):
        while True:
            while self._pos < len(self._buf) and \
                    self._buf[self._pos] in " \t\r\n":
                self._pos += 1
            if self._pos < len(self._buf) or not self._fill():
                return

    def peek(self) -> str:
        self._skip_ws()
        return self._buf[self._pos] if self._pos < len(self._buf) else ""

    def expect(self, ch: str):
        if self.peek() != ch:
            self._invalid()
        self._pos += 1

    def value(self):
        """Parse and return one complete JSON value (bounded size)."""
        self._skip_ws()
        while True:
            try:
                result, end = self._json.raw_decode(self._buf, self._pos)
            except (json.JSONDecodeError, RecursionError):
                if self._eof or \
                        len(self._buf) - self._pos > _RESTORE_VALUE_CAP:
                    self._invalid()
                if not self._fill():
                    continue
                continue
            # A number at the very end of the buffer may continue in
            # the next chunk ("12" + "3"); refill and reparse.
            if isinstance(result, (int, float)) \
                    and not isinstance(result, bool) \
                    and end >= len(self._buf) and not self._eof:
                if self._fill():
                    continue
            self._pos = end
            return result

    def array(self, on_item):
        """Consume a JSON array, calling on_item per element."""
        self.expect("[")
        if self.peek() == "]":
            self._pos += 1
            return
        while True:
            on_item(self.value())
            ch = self.peek()
            if ch == ",":
                self._pos += 1
            elif ch == "]":
                self._pos += 1
                return
            else:
                self._invalid()

    def object(self, on_value):
        """Consume a JSON object; on_value(key) must consume the value."""
        self.expect("{")
        if self.peek() == "}":
            self._pos += 1
            return
        while True:
            key = self.value()
            if not isinstance(key, str):
                self._invalid()
            self.expect(":")
            on_value(key)
            ch = self.peek()
            if ch == ",":
                self._pos += 1
            elif ch == "}":
                self._pos += 1
                return
            else:
                self._invalid()

    def finish(self):
        """After the top-level value: only whitespace may remain."""
        self._skip_ws()
        while self._fill():
            self._skip_ws()
        if self._pos < len(self._buf):
            self._invalid()


def _restore_stage_connect(path: str):
    """Create the staging SQLite file with one table per payload part."""
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=OFF")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("PRAGMA page_size=8192")
    conn.execute("PRAGMA cache_size=-65536")
    conn.execute("CREATE TABLE stage_logs (%s)"
                 % ", ".join('"%s"' % c for c in _LOG_STAGE_COLS))
    conn.execute("CREATE TABLE stage_history "
                 "(timestamp, user, action_type, item_id, details)")
    for name, _model, columns in _SERVER_TABLE_SPECS:
        conn.execute("CREATE TABLE stage_%s (%s)"
                     % (name, ", ".join('"%s"' % c for c in columns)))
    conn.commit()
    return conn


def _stage_value(v):
    """Cleaned server-table value -> staging SQLite value."""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S.%f")
    if isinstance(v, bool):
        return 1 if v else 0
    return v


def _stage_backup_json(fh, stage) -> dict:
    """Stream-parse backup.json into the staging DB; return restore info.

    Validates as it goes (meta, per-row server-table cleaning,
    duplicate ids/usernames) so a bad file is rejected before the
    live database is touched. State collections are the only part
    held in memory — they are bounded by the state size cap the app
    itself enforces on every save.
    """
    stream = _BackupJsonStream(fh)
    info = {"state": {}, "has_logs": False, "has_history": False,
            "tables": set(), "counts": {}, "data_sha256": None,
            "data_bytes": 0}
    batches = {}

    def flush(table, sql):
        rows = batches.get(table)
        if rows:
            stage.executemany(sql, rows)
            batches[table] = []

    def add(table, sql, row):
        batches.setdefault(table, []).append(row)
        if len(batches[table]) >= 5000:
            flush(table, sql)

    log_sql = ("INSERT INTO stage_logs (%s) VALUES (%s)"
               % (", ".join(_LOG_STAGE_COLS),
                  ", ".join("?" * len(_LOG_STAGE_COLS))))
    hist_sql = ("INSERT INTO stage_history VALUES (?, ?, ?, ?, ?)")

    def on_log(row):
        if not isinstance(row, dict):
            return
        try:
            cols = _warehouse_log_columns(row)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400,
                                detail="یک رکورد تاریخچه در فایل پشتیبان نامعتبر است")
        add("stage_logs", log_sql,
            tuple(cols[c] for c in _LOG_STAGE_COLS))
        info["counts"]["logs"] = info["counts"].get("logs", 0) + 1

    def on_history(row):
        if not isinstance(row, dict):
            return
        try:
            moment = _parse_history_ts(row.get("timestamp"))
        except ValueError:
            return
        item_id = row.get("item_id")
        add("stage_history", hist_sql, (
            moment.strftime("%Y-%m-%d %H:%M:%S.%f"),
            None if row.get("user") is None else str(row.get("user")),
            str(row.get("action_type") or ""),
            item_id if isinstance(item_id, int) else None,
            str(row.get("details") or "")))
        info["counts"]["serverHistory"] = \
            info["counts"].get("serverHistory", 0) + 1

    specs = {name: columns for name, _m, columns in _SERVER_TABLE_SPECS}

    def on_table(name):
        columns = specs.get(name)
        if columns is None:
            # Unknown table (newer backup): skip it row by row so a
            # huge future table cannot break this restore.
            if stream.peek() == "[":
                stream.array(lambda _row: None)
            else:
                stream.value()
            return
        if stream.peek() != "[":
            stream.value()
            return
        # A repeated table key replaces the earlier one (json.loads
        # last-wins semantics).
        flush("stage_" + name, _stage_insert_sql(name, columns))
        stage.execute("DELETE FROM stage_%s" % name)
        batches["stage_" + name] = []
        info["tables"].add(name)
        info["counts"][name] = 0
        seen_ids, seen_usernames = set(), set()
        sql = _stage_insert_sql(name, columns)

        def on_row(row):
            if not isinstance(row, dict):
                raise HTTPException(status_code=400,
                                    detail=f"ردیف {name} نامعتبر است")
            item = _clean_server_table_row(name, columns, row)
            if item.get("id") is not None:
                if item["id"] in seen_ids:
                    raise HTTPException(
                        status_code=400,
                        detail=f"ردیف تکراری در جدول {name} (id={item['id']})")
                seen_ids.add(item["id"])
            if name == "users" and item.get("username"):
                if item["username"] in seen_usernames:
                    raise HTTPException(
                        status_code=400,
                        detail=f"نام کاربری تکراری در فایل پشتیبان: {item['username']}")
                seen_usernames.add(item["username"])
            add("stage_" + name, sql,
                tuple(_stage_value(item[c]) for c in columns))
            info["counts"][name] += 1

        stream.array(on_row)

    def on_top(key):
        if key == "_meta":
            _validate_backup_meta(stream.value())
        elif key == "logs":
            if stream.peek() == "[":
                flush("stage_logs", log_sql)
                stage.execute("DELETE FROM stage_logs")
                batches["stage_logs"] = []
                info["counts"]["logs"] = 0
                info["has_logs"] = True
                stream.array(on_log)
            else:
                stream.value()
        elif key == "serverHistory":
            if stream.peek() == "[":
                flush("stage_history", hist_sql)
                stage.execute("DELETE FROM stage_history")
                batches["stage_history"] = []
                info["counts"]["serverHistory"] = 0
                info["has_history"] = True
                stream.array(on_history)
            else:
                stream.value()
        elif key == "serverTables":
            if stream.peek() == "{":
                stream.object(on_table)
            else:
                stream.value()
        elif key.endswith("Vis"):
            stream.value()
        else:
            info["state"][key] = stream.value()

    if stream.peek() != "{":
        raise HTTPException(status_code=400,
                            detail="قالب فایل پشتیبان نامعتبر است")
    stream.object(on_top)
    stream.finish()
    for table, rows in list(batches.items()):
        if rows:
            if table == "stage_logs":
                flush(table, log_sql)
            elif table == "stage_history":
                flush(table, hist_sql)
            else:
                name = table[len("stage_"):]
                flush(table, _stage_insert_sql(name, specs[name]))
    stage.commit()
    info["data_sha256"] = stream.digest.hexdigest()
    info["data_bytes"] = stream.nbytes
    for key in _STATE_LIST_KEYS:
        info["state"].setdefault(key, [])
    _validate_state_payload(info["state"])
    for key, value in info["state"].items():
        # "logs" in state is the empty pending buffer, not the
        # warehouse log counted during streaming above.
        if isinstance(value, list) and key != "logs":
            info["counts"][key] = len(value)
    return info


def _stage_insert_sql(name: str, columns) -> str:
    return ("INSERT INTO stage_%s (%s) VALUES (%s)"
            % (name, ", ".join('"%s"' % c for c in columns),
               ", ".join("?" * len(columns))))


def _verify_backup_manifest(info: dict, manifest) -> None:
    """Cross-check the staged payload against manifest.json, if present.

    A mismatch means the file was truncated or tampered with after it
    was written; reject before touching live data. serverHistory is
    excluded from the count check: rows with an unparseable timestamp
    are skipped on restore by design.
    """
    if not isinstance(manifest, dict):
        return
    if manifest.get("app") not in (None, "inventory"):
        raise HTTPException(status_code=400,
                            detail="این فایل پشتیبان انبار نیست")
    sha = manifest.get("dataSha256")
    if sha and sha != info["data_sha256"]:
        raise HTTPException(
            status_code=400,
            detail="فایل پشتیبان خراب است (هش داده با شناسنامه نمی‌خواند)")
    size = manifest.get("dataBytes")
    if size and int(size) != info["data_bytes"]:
        raise HTTPException(
            status_code=400,
            detail="فایل پشتیبان ناقص است (حجم داده با شناسنامه نمی‌خواند)")
    counts = manifest.get("counts")
    if isinstance(counts, dict):
        for key, expected in counts.items():
            if key == "serverHistory":
                continue
            actual = info["counts"].get(key, 0)
            if int(expected) != actual:
                raise HTTPException(
                    status_code=400,
                    detail="فایل پشتیبان ناقص است (تعداد رکوردها با شناسنامه نمی‌خواند: %s)" % key)


def _stage_media_file(src_fh, base: str, stage_dir: str) -> tuple:
    """Copy one media stream into staging, hash-validating it."""
    if not _media_path(base):
        raise HTTPException(status_code=400,
                            detail="فایل پشتیبان شامل مسیر نامعتبر است")
    tmp = os.path.join(stage_dir, base)
    digest = hashlib.sha256()
    size = 0
    with open(tmp, "wb") as fout:
        while True:
            chunk = src_fh.read(1024 * 256)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            fout.write(chunk)
    if digest.hexdigest() != base.rsplit(".", 1)[0]:
        raise HTTPException(status_code=400,
                            detail="یک عکس در فایل پشتیبان خراب است")
    return tmp, base, size


def _apply_staged_restore(db, admin, x_edit_token, x_session_id,
                          stage_path, info, staged_media) -> dict:
    """Apply a fully staged+validated restore in ONE transaction.

    Media moves into place first (content-addressed names: orphans
    are harmless and GC'd, a committed restore never points at a
    missing file). Every database change then happens between one
    BEGIN IMMEDIATE and one commit; any failure rolls back to the
    exact pre-restore data.
    """
    # Admin preservation rules (v88 A34), decided before the write.
    preserve_admin_id = None
    if "users" in info["tables"]:
        import sqlite3
        stage = sqlite3.connect(stage_path)
        try:
            admins = stage.execute(
                "SELECT COUNT(*) FROM stage_users WHERE is_admin").fetchone()[0]
            mine = stage.execute(
                "SELECT COUNT(*) FROM stage_users WHERE username = ?",
                (admin.username,)).fetchone()[0]
        finally:
            stage.close()
        if not admins:
            raise HTTPException(
                status_code=400,
                detail="فایل پشتیبان شامل هیچ حساب ادمینی نیست")
        if not mine:
            current = db.query(User).filter_by(
                username=admin.username).first()
            if current is not None:
                preserve_admin_id = current.id
    os.makedirs(MEDIA_DIR, exist_ok=True)
    for tmp, base, size, owned in staged_media:
        path = _media_path(base)
        if os.path.isfile(path) and os.path.getsize(path) == size:
            # Only our own staged copy may be removed; a snapshot pool
            # file (owned=False) must stay for the other snapshots.
            if owned and os.path.abspath(tmp) != os.path.abspath(path):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        elif os.path.dirname(os.path.abspath(tmp)) == \
                os.path.dirname(os.path.abspath(path)):
            os.replace(tmp, path)
        else:
            # Snapshot pool file: copy via a temp name in MEDIA_DIR so
            # a crash never leaves a half-written photo under its
            # final content-addressed name.
            part = path + ".tmp-" + secrets.token_hex(4)
            with open(tmp, "rb") as fin, open(part, "wb") as fout:
                while True:
                    chunk = fin.read(1024 * 256)
                    if not chunk:
                        break
                    fout.write(chunk)
            os.replace(part, path)
    preserve_session_id = _normalize_session_id(x_session_id)
    lock = (db.query(Lock).filter(Lock.resource == "edit",
                                  Lock.user == admin.username,
                                  Lock.token == x_edit_token).first()
            if x_edit_token else None)
    if lock and lock.user == admin.username and x_edit_token \
            and lock.token == x_edit_token:
        lock.expires_at = datetime.utcnow() + timedelta(hours=2)
        db.commit()
    attached = False
    schema = None
    try:
        # Bulk-load tuning for this connection only: the default 2 MB
        # page cache thrashes when a million indexed rows are replaced
        # (the 15-year restore spent >10 minutes in INSERT ... SELECT
        # in the sandbox). Reset in the finally block before the
        # connection returns to the pool.
        db.execute(text("PRAGMA cache_size=-262144"))
        db.execute(text("PRAGMA temp_store=MEMORY"))
        # Unique schema name per restore: if a pooled connection ever
        # kept a previous attachment (a failed DETACH), this restore
        # still works instead of dying with "already in use".
        schema = "restore_stage_" + secrets.token_hex(4)
        db.execute(text("ATTACH DATABASE :p AS " + schema),
                   {"p": stage_path})
        attached = True
        db.execute(text("BEGIN IMMEDIATE"))
        owned_lock(db, "edit", admin.username, x_edit_token)
        _check_no_maintenance(db, admin.username, x_edit_token)
        # Drop secondary indexes on the wholesale-replaced tables and
        # rebuild them after the insert: maintaining a dozen B-trees
        # row by row is the slow path, a rebuild is a sort. SQLite
        # DDL is transactional, so a failure rolls the indexes back
        # with everything else — atomicity is unchanged.
        replaced = [name for name, _m, _c in _SERVER_TABLE_SPECS
                    if name in info["tables"]
                    and name not in ("users", "user_sessions")]
        if info["has_history"]:
            replaced.append("history")
        if info["has_logs"]:
            replaced.append("warehouse_logs")
        dropped_indexes = []
        for tbl in replaced:
            for idx_name, idx_sql in db.execute(text(
                    "SELECT name, sql FROM sqlite_master "
                    "WHERE type='index' AND tbl_name=:t AND sql IS NOT NULL"),
                    {"t": tbl}).fetchall():
                dropped_indexes.append(idx_sql)
                db.execute(text('DROP INDEX "%s"' % idx_name))
        for name, _model, columns in _SERVER_TABLE_SPECS:
            if name not in info["tables"]:
                continue
            cols = ", ".join('"%s"' % c for c in columns)
            where, params = "", {}
            if name == "users" and preserve_admin_id is not None:
                db.execute(text(
                    "DELETE FROM users WHERE id IS NOT :pid"),
                    {"pid": preserve_admin_id})
                where, params = " WHERE id IS NOT :pid", \
                    {"pid": preserve_admin_id}
            elif name == "user_sessions" and preserve_session_id:
                db.execute(text(
                    "DELETE FROM user_sessions WHERE id IS NOT :sid"),
                    {"sid": preserve_session_id})
                where, params = " WHERE id IS NOT :sid", \
                    {"sid": preserve_session_id}
            else:
                db.execute(text("DELETE FROM %s" % name))
            if name == "part_images":
                db.execute(text(
                    "INSERT INTO part_images (%s, image, thumb) "
                    "SELECT %s, X'', NULL FROM %s.stage_%s%s"
                    % (cols, cols, schema, name, where)), params)
            else:
                db.execute(text(
                    "INSERT INTO %s (%s) SELECT %s "
                    "FROM %s.stage_%s%s"
                    % (name, cols, cols, schema, name, where)), params)
        if info["has_history"]:
            db.execute(text("DELETE FROM history"))
            db.execute(text(
                "INSERT INTO history (timestamp, user, action_type, "
                "item_id, details) SELECT timestamp, user, action_type, "
                "item_id, details FROM %s.stage_history "
                "ORDER BY timestamp, rowid" % schema))
        if info["has_logs"]:
            db.execute(text("DELETE FROM warehouse_logs"))
            db.execute(text(
                "INSERT INTO warehouse_logs (%s) SELECT %s "
                "FROM %s.stage_logs ORDER BY rowid"
                % (", ".join(_LOG_STAGE_COLS),
                   ", ".join(_LOG_STAGE_COLS), schema)))
            db.info["warehouse_logs_dirty"] = True
            _insert_warehouse_logs(db, [{
                "id": secrets.token_urlsafe(18),
                "ts": server_now().isoformat() + "Z",
                "user": admin.username,
                "action": "restore", "actionType": "state_restore",
                "entityType": None, "entityId": None, "partId": None,
                "partName": "",
                "details": "بازیابی پشتیبان کامل — وضعیت انبار از فایل پشتیبان جایگزین شد",
                "note": "", "qty": None}])
        for idx_sql in dropped_indexes:
            db.execute(text(idx_sql))
        state = db.query(AppState).filter(AppState.id == 1).first()
        if not state:
            raise HTTPException(status_code=404, detail="State not found")
        state_payload = info["state"]
        state_payload["logs"] = []
        trim_state_payload(state_payload)
        state.data = _state_raw(db, state_payload)
        state.version += 1
        state.updated_at = server_now()
        version = state.version
        for row in (db.query(PartImage)
                    .filter(PartImage.thumb.is_(None)).all()):
            data = _media_read(row)
            if data:
                thumb, _m = _make_part_image_thumb(
                    data, row.mime or "image/jpeg")
                row.thumb = thumb
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if attached and schema:
            try:
                db.execute(text("DETACH DATABASE " + schema))
                db.commit()
            except Exception:
                db.rollback()
                # Never return a connection with a staging file still
                # attached to the pool; closing it detaches for real.
                try:
                    db.connection().invalidate()
                except Exception:
                    pass
        try:
            db.execute(text("PRAGMA cache_size=-2000"))
            db.execute(text("PRAGMA temp_store=DEFAULT"))
            db.commit()
        except Exception:
            db.rollback()
    _invalidate_log_counts()
    return {"version": version,
            "logs": info["counts"].get("logs", 0) if info["has_logs"] else 0}


def _restore_from_zip(db, admin, x_edit_token, x_session_id,
                      zip_path: str) -> dict:
    """Streamed, atomic restore of a full backup zip from disk."""
    import shutil
    try:
        zf = zipfile.ZipFile(zip_path)
    except Exception:
        raise HTTPException(status_code=400,
                            detail="فایل پشتیبان زیپ معتبر نیست")
    tmp_dir = _restore_tmpdir()
    try:
        names = zf.namelist()
        data_name = ("data/backup.json" if "data/backup.json" in names
                     else "backup.json")
        if data_name not in names:
            raise HTTPException(status_code=400,
                                detail="فایل پشتیبان زیپ معتبر نیست")
        manifest = None
        if "manifest.json" in names:
            try:
                raw = zf.read("manifest.json")
                if len(raw) <= 16 * 1024 * 1024:
                    manifest = json.loads(raw.decode("utf-8"))
            except Exception:
                manifest = None
        data_info = zf.getinfo(data_name)
        media_infos = []
        seen_media = set()
        for entry in zf.infolist():
            name = entry.filename.replace("\\", "/")
            if not name.startswith("media/parts/"):
                continue
            base = name.rsplit("/", 1)[-1]
            if base in seen_media:
                continue
            seen_media.add(base)
            media_infos.append((entry, base))
        # Staging file + staged media + WAL growth during apply.
        _check_restore_disk(
            2 * data_info.file_size
            + sum(e.file_size for e, _b in media_infos))
        stage_path = os.path.join(tmp_dir, "stage.db")
        stage = _restore_stage_connect(stage_path)
        try:
            with zf.open(data_name) as fh:
                info = _stage_backup_json(fh, stage)
        finally:
            stage.close()
        _verify_backup_manifest(info, manifest)
        media_dir = os.path.join(tmp_dir, "media")
        os.makedirs(media_dir)
        staged_media = []
        for entry, base in media_infos:
            with zf.open(entry.filename) as fh:
                tmp, base2, size = _stage_media_file(fh, base, media_dir)
                staged_media.append((tmp, base2, size, True))
        missing = 0
        if isinstance(manifest, dict) and manifest.get("mediaFiles"):
            missing = len([n for n in manifest["mediaFiles"]
                           if n not in seen_media])
        result = _apply_staged_restore(
            db, admin, x_edit_token, x_session_id, stage_path, info,
            staged_media)
        result["mediaFiles"] = len(staged_media)
        result["mediaMissing"] = missing
        return result
    finally:
        zf.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _restore_from_snapshot(db, admin, x_edit_token, x_session_id,
                           dest: str, snap_dir: str) -> dict:
    """Streamed, atomic restore of a dated snapshot folder, in place.

    No browser round-trip: data/backup.json is parsed from disk and
    photos are taken from the shared media pool beside the snapshot.
    """
    import shutil
    data_path = os.path.join(snap_dir, "data", "backup.json")
    if not os.path.isfile(data_path):
        raise HTTPException(status_code=400,
                            detail="پوشه پشتیبان ناقص است")
    manifest = None
    try:
        with open(os.path.join(snap_dir, "manifest.json"),
                  encoding="utf-8") as fh:
            manifest = json.load(fh)
    except Exception:
        manifest = None
    _check_restore_disk(2 * os.path.getsize(data_path))
    tmp_dir = _restore_tmpdir()
    try:
        stage_path = os.path.join(tmp_dir, "stage.db")
        stage = _restore_stage_connect(stage_path)
        try:
            with open(data_path, "rb") as fh:
                info = _stage_backup_json(fh, stage)
        finally:
            stage.close()
        _verify_backup_manifest(info, manifest)
        staged_media, missing = [], 0
        pool = os.path.join(dest, "media", "parts")
        media_names = []
        if isinstance(manifest, dict):
            media_names = manifest.get("mediaFiles") or []
        seen = set()
        for base in media_names:
            if base in seen:
                continue
            seen.add(base)
            src = os.path.join(pool, base) if _media_path(base or "") \
                else ""
            if not src or not os.path.isfile(src):
                missing += 1
                continue
            # Hash-validate the pool file in place; the apply step
            # copies it into MEDIA_DIR (the pool copy stays).
            digest = hashlib.sha256()
            with open(src, "rb") as fh:
                while True:
                    chunk = fh.read(1024 * 256)
                    if not chunk:
                        break
                    digest.update(chunk)
            if digest.hexdigest() != base.rsplit(".", 1)[0]:
                raise HTTPException(status_code=400,
                                    detail="یک عکس در فایل پشتیبان خراب است")
            staged_media.append((src, base, os.path.getsize(src), False))
        result = _apply_staged_restore(
            db, admin, x_edit_token, x_session_id, stage_path, info,
            staged_media)
        result["mediaFiles"] = len(staged_media)
        result["mediaMissing"] = missing
        return result
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@app.post("/api/backup/restore-full")
async def restore_full_backup(file: UploadFile = File(...),
                              db: Session = Depends(get_db),
                              admin: AuthUser = Depends(require_admin),
                              x_edit_token: Optional[str] = Header(None),
                              x_session_id: Optional[str] = Header(None)):
    """Restore a full backup zip server-side (admin + edit lock).

    v3.8.15: streamed end to end — the upload lands in a temp file
    beside the database, backup.json is parsed incrementally into a
    staging file, and the live tables are replaced in one
    transaction. A backup of any size restores with bounded memory,
    and a corrupt/truncated/foreign file leaves current data intact.
    Old JSON backups keep using the browser restore path.
    """
    try:
        require_clock_ok(db)
        _extend_edit_lock_for_restore(db, admin.username, x_edit_token)
        import tempfile
        fd, tmp_zip = tempfile.mkstemp(prefix=".inventory-restore-",
                                       suffix=".zip", dir=APP_DIR)
        try:
            with os.fdopen(fd, "wb") as fh:
                while True:
                    chunk = await file.read(1024 * 256)
                    if not chunk:
                        break
                    fh.write(chunk)
            result = _restore_from_zip(db, admin, x_edit_token,
                                       x_session_id, tmp_zip)
        finally:
            try:
                os.remove(tmp_zip)
            except OSError:
                pass
        _record_state_rev(result["version"], admin.username,
                          scopes=["inv", "pal", "prj", "pur", "log"], full=True)
        log_action(db, admin.username, "backup_restore",
                   details="پشتیبان کامل (زیپ) بازیابی شد")
        return {"ok": True, "version": result["version"],
                "mediaFiles": result["mediaFiles"],
                "mediaMissing": result["mediaMissing"],
                "logs": result["logs"]}
    finally:
        # Release exclusive maintenance even when the restore
        # failed; a failed restore must not block the warehouse.
        try:
            db.rollback()
            db.execute(text("BEGIN IMMEDIATE"))
            _release_maintenance(db, admin.username, x_edit_token)
            db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

@app.delete("/api/lock/{resource}")
def release_lock(resource: str, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
                 x_edit_token: Optional[str] = Header(None)):
    _require_known_lock_resource(resource)
    db.execute(text("BEGIN IMMEDIATE"))
    lock = owned_lock(db, resource, user.username, x_edit_token)
    db.delete(lock)
    detail = ("خروج از حالت ویرایش و بازگشت به پیش‌نمایش" if resource == "edit"
              else f"قفل «{resource}» آزاد شد")
    db.add(Log(user=user.username, action_type="lock_release", details=detail))
    db.commit()
    prune_history(db)
    return {"msg": "released"}


@app.post("/api/maintenance")
def acquire_maintenance(db: Session = Depends(get_db),
                        user: AuthUser = Depends(require_session),
                        x_edit_token: Optional[str] = Header(None)):
    """Exclusive maintenance for a multi-call restore (v3.8.20).

    The browser JSON restore is three calls (server tables, state,
    history); without this, another user's write between calls would
    be silently wiped by the next step. Admin + own edit token only;
    auto-expires, and the owner releases it in a finally block."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    row = _acquire_maintenance(db, user.username, x_edit_token, hours=1)
    result = {"ok": True, "expires_at": row.expires_at.isoformat()}
    db.commit()
    return result


@app.delete("/api/maintenance")
def release_maintenance(db: Session = Depends(get_db),
                        user: AuthUser = Depends(require_session),
                        x_edit_token: Optional[str] = Header(None)):
    db.execute(text("BEGIN IMMEDIATE"))
    _release_maintenance(db, user.username, x_edit_token)
    db.commit()
    return {"ok": True}

# ==== Background reaper: free expired locks so a crashed client can't hold forever ====
_reaper_stop = threading.Event()
def _reaper_loop():
    while not _reaper_stop.is_set():
        try:
            db = SessionLocal()
            try:
                db.execute(text("BEGIN IMMEDIATE"))
                now = datetime.utcnow()
                expired = db.query(Lock).filter(Lock.expires_at <= now).all()
                for lock in expired:
                    if lock.resource == "maintenance":
                        detail = "حالت نگهداری بازیابی خودکار پایان یافت (تمدید نشد)"
                    elif lock.resource == "edit":
                        detail = "حالت ویرایش خودکار پایان یافت (تمدید نشد)"
                    else:
                        detail = f"قفل «{lock.resource}» خودکار آزاد شد (تمدید نشد)"
                    db.add(Log(user=lock.user, action_type="lock_expired", details=detail))
                    db.delete(lock)
                # Idempotency records only need to outlive client
                # retries; a week is far beyond any retry window.
                db.query(MutationOp).filter(
                    MutationOp.created_at < now - timedelta(days=7)).delete(
                        synchronize_session=False)
                db.commit()
                prune_history(db)
            finally:
                db.close()
        except Exception:
            pass
        _reaper_stop.wait(15)  # check every 15s

_backup_stop = threading.Event()

def _backup_loop():
    """Automatic-backup scheduler: checks once a minute, never dies on error.

    The timer starts when the server starts: on the first pass, a missing or
    overdue next_run_at is moved forward — a missing one to «now + interval»,
    an overdue one to «now + 60s», so a server that was off for a week
    catches up shortly after boot instead of erroring or hammering at
    startup. A failed run (a missing drive, a bad path) is recorded on the
    config row and retried in an hour; the thread itself never stops.
    """
    started = False
    while not _backup_stop.is_set():
        try:
            db = SessionLocal()
            try:
                cfg = _get_backup_config(db)
                now = server_now()
                interval = max(1, int(cfg.interval_hours or 24))
                if cfg.enabled:
                    if cfg.next_run_at is None:
                        cfg.next_run_at = now + timedelta(hours=interval)
                        db.commit()
                    elif cfg.next_run_at <= now and not started:
                        cfg.next_run_at = now + timedelta(seconds=60)
                        db.commit()
                    if cfg.next_run_at <= now:
                        try:
                            _run_auto_backup(db)
                        except Exception as e:
                            cfg.last_auto_error = str(e)[:300]
                            cfg.next_run_at = now + timedelta(hours=1)
                            db.commit()
                started = True
            finally:
                db.close()
        except Exception:
            pass
        _backup_stop.wait(BACKUP_CHECK_SECONDS)

@app.get("/api/history")
def get_history(limit: int = 500, page: int = 0, per_page: int = 50, group: str = "all",
                q: str = "",
                db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    """Server audit trail — admin only, in both modes.

    Array mode (limit=...): plain newest rows list, used by backups.
    Page mode (page>=1): envelope with metadata (total/pages) so the
    warehouse-log tab can paginate the server history like a blog.
    group: all|session|admin|server|data — the audit tab's category filter.

    Every row names a user and what they did, so the whole trail is admin-only
    data; the frontend hides the section, and this check is the real gate.
    """
    if not user.is_admin:
        raise HTTPException(
            status_code=403,
            detail="تاریخچه فعالیت کاربران فقط برای مدیر سیستم (Admin) قابل مشاهده است")
    scope = _history_scope(db, (group or "all").strip().lower())
    # The user-activity search: the same tokens as the warehouse-log search,
    # applied here so the total and the pagination stay correct. An explicit
    # group/q is honoured in both modes (v88 A24); the array mode's default
    # call stays unfiltered — it is the backup export.
    tokens = _history_query_tokens(q)
    if tokens:
        cond = _history_search_condition(tokens)
        if cond is not None:
            scope = scope.filter(cond)
    if page and page >= 1:
        # per_page=0 means "all rows"; a negative value must never mean that.
        per_page = int(per_page)
        if per_page < 0:
            per_page = 50
        per_page = min(per_page, 1000)
        total = scope.count()
        if per_page == 0:
            # «نمایش تمام لیست»: one envelope with every retained row.
            pages, page_no = 1, 1
            logs = scope.order_by(Log.timestamp.desc(), Log.id.desc()).all()
        else:
            pages = max(1, (total + per_page - 1) // per_page)
            page_no = min(max(1, page), pages)
            logs = (scope.order_by(Log.timestamp.desc(), Log.id.desc())
                    .offset((page_no - 1) * per_page).limit(per_page).all())
        return {
            "rows": history_payload(logs),
            "page": page_no, "pages": pages,
            "per_page": per_page, "total": total,
            "all": per_page == 0,
        }
    limit = int(limit)
    if limit <= 0:
        limit = 10_000_000  # array mode default: every row (backup export)
    # v88 A24: an explicit group/q is honoured here, like the paged view.
    # The default call (group=all, no search) is the backup export and
    # must carry every stored row, including types no group covers — the
    # history round-trip test pins that with synthetic action types.
    if (group or "all").strip().lower() in ("all", "") and not tokens:
        logs = (db.query(Log).order_by(Log.timestamp.desc(), Log.id.desc())
                .limit(limit).all())
    else:
        logs = (scope.order_by(Log.timestamp.desc(), Log.id.desc())
                .limit(limit).all())
    return history_payload(logs)


def history_payload(logs):
    return [
        {
            "timestamp": l.timestamp.isoformat() if l.timestamp else None,
            "user": l.user,
            "action_type": l.action_type,
            "item_id": l.item_id,
            "details": l.details,
        }
        for l in logs
    ]

@app.put("/api/history")
def restore_history(payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin),
                    x_edit_token: Optional[str] = Header(None)):
    """Replace the server audit history from a backup file (admin-only restore)."""
    require_clock_ok(db)
    _validate_backup_meta((payload or {}).get("_meta"))
    rows = (payload or {}).get("rows")
    if not isinstance(rows, list):
        raise HTTPException(status_code=400, detail="قالب تاریخچه نامعتبر است")
    clean = []
    for r in rows:
        if not isinstance(r, dict):
            raise HTTPException(status_code=400, detail="قالب تاریخچه نامعتبر است")
        try:
            moment = _parse_history_ts(r.get("timestamp"))
        except ValueError:
            raise HTTPException(status_code=400, detail="تاریخ نامعتبر در تاریخچه")
        user = r.get("user")
        action = r.get("action_type")
        details = r.get("details")
        item_id = r.get("item_id")
        if ((user is not None and not isinstance(user, str))
                or not isinstance(action, str)
                or (details is not None and not isinstance(details, str))
                or (item_id is not None and not isinstance(item_id, int))):
            raise HTTPException(status_code=400, detail="قالب تاریخچه نامعتبر است")
        clean.append({"timestamp": moment, "user": user, "action_type": action,
                      "item_id": item_id, "details": details or ""})
    # A backup file is newest-first, but the row ids must grow with time:
    # prune_history() treats the highest ids as the newest rows, so inserting
    # the file as-is made the next prune delete the newest entries first.
    # Sort by time (oldest first), then keep the newest HISTORY_KEEP rows.
    clean.sort(key=lambda r: r["timestamp"])
    db.execute(text("BEGIN IMMEDIATE"))
    _require_admin_fresh(db, admin.username)
    _acquired = _maintenance_ownership(db, admin.username, x_edit_token)
    db.query(Log).delete()
    for c in clean:
        db.add(Log(**c))
    db.add(Log(user=admin.username, action_type="backup_restore",
               details=f"پشتیبان بازیابی شد — تاریخچهٔ فعالیت کاربران هم بازگردانی شد "
                       f"({_fa(len(clean))} رکورد)"))
    if _acquired:
        _release_maintenance(db, admin.username, _acquired)
    db.commit()
    prune_history(db)
    return {"msg": "history restored", "rows": len(clean)}

# Serve static files (frontend) — must come after all API routes
frontend_dir = os.path.join(os.path.dirname(__file__), "frontend")
if os.path.isdir(frontend_dir):
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="static")

# ==== Run ====
if __name__ == "__main__":
    import uvicorn

    # v3.8.18: English banner + port-in-use guard (see startup_banner).
    import startup_banner
    if not startup_banner.check_port_or_report("0.0.0.0", PORT):
        raise SystemExit(2)
    startup_banner.emit(
        startup_banner.banner_lines(startup_banner.app_version(), PORT))

    if globals().get("__compiled__") is not None or os.environ.get("INVENTORY_COMPILED") == "1":
        # Compiled (Nuitka) build: there is no importable "main:app" string
        # and no reloader — pass the app object directly, single worker.
        # (Nuitka sets __compiled__ in every compiled module; sys.frozen
        # is NOT set by Nuitka, so do not test for it. Verified with a toy
        # Nuitka 4.4.1 build 2026-12-05: __compiled__ present, sys.frozen None.)
        _run = lambda: uvicorn.run(app, host="0.0.0.0", port=PORT, workers=1)
    else:
        _run = lambda: uvicorn.run("main:app", host="0.0.0.0", port=PORT,
                                   reload=True)
    try:
        _run()
    except OSError as exc:
        if startup_banner.is_address_in_use(exc):
            startup_banner.emit(startup_banner.port_in_use_lines(PORT),
                                stream=sys.stderr)
            raise SystemExit(2)
        raise
