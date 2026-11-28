import os
import sys
import socket
import threading
import secrets
from datetime import datetime, timedelta
from typing import List, Optional
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends, status, Header, Response, Request
from fastapi.security import HTTPBasicCredentials
from base64 import b64decode
import binascii
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, Column, Integer, String, Boolean, DateTime, Text, Float, text, event, or_, and_, not_, func
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import sessionmaker, Session
from passlib.context import CryptContext
from datetime import datetime
from zeroconf import Zeroconf, ServiceInfo
import json
import re
import struct
import hashlib
import hmac
import time
import urllib.request
import urllib.error

# ==== Config ====
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "inventory.db")
DATABASE_URL = "sqlite:///" + DB_PATH.replace("\\", "/")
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

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 10})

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
    _zc.register_service(info)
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

@asynccontextmanager
async def lifespan(app: FastAPI):
    # seed on startup
    migrate_database()
    with SessionLocal() as db:
        seed_data(db)
    # Clock first: sync server time from the internet with a bounded wait, so
    # an offline machine starts fast but enters the unconfirmed state: the
    # admin is warned and no data-changing request is accepted until the
    # clock is set. Runs for every start method, including server.bat.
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
        with SessionLocal() as db:
            _load_time_offset(db)
            prefer = _get_saved_provider(db)
            print(f"[time] syncing server clock from the internet (via {prefer})...")
            ok, msg = sync_time_from_internet(db, prefer=prefer, mark_unconfirmed=True)
            print(f"[time] {msg}")
            if not ok:
                print("=" * 64)
                print("[time] ⚠ هشدار: ساعت و تاریخ درست دریافت نشد!")
                print("[time] ⚠ ادمین باید در تب «تنظیمات» یک ساعت و تقویم شمسی درست ثبت کند.")
                print("[time] ⚠ تا آن زمان هیچ تغییری در دیتابیس ذخیره نمی‌شود.")
                print("=" * 64)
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

class Lock(Base):
    __tablename__ = "locks"
    id = Column(Integer, primary_key=True, index=True)
    resource = Column(String, index=True, nullable=False)  # e.g., "edit"
    user = Column(String, nullable=False)
    token = Column(String, nullable=False, default=lambda: secrets.token_urlsafe(32))
    locked_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, default=lambda: datetime.utcnow() + timedelta(seconds=LOCK_TTL))

class UserSession(Base):
    __tablename__ = "user_sessions"
    id = Column(String, primary_key=True)
    username = Column(String, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow, index=True)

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
    qty = Column(Integer, nullable=False)
    project_id = Column(String, nullable=False)
    project_name = Column(String, nullable=False, default="")
    note = Column(Text, nullable=False, default="")
    requester = Column(String, index=True, nullable=False)
    created_at = Column(DateTime, default=server_now)
    status = Column(String, nullable=False, default="pending")
    approved_by = Column(String, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejected_by = Column(String, nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    canceled_at = Column(DateTime, nullable=True)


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

# Bounded-history caps: push-only lists must never grow without limit, because
# the whole state JSON is downloaded on every poll and uploaded on every save.
# 50000-row rule: the newest 50000 records are kept for both the warehouse log
# (state["logs"], persisted in app_state) and the server audit page (Log rows).
# Older entries are dropped from the tail one by one as new ones are pushed,
# so neither the state JSON nor the backup/database can grow without limit.
STATE_LOGS_CAP = 50000  # state["logs"] entries kept (newest)
BATCH_LOGS_CAP = 200    # per-batch b["logs"] entries kept (newest)
HISTORY_KEEP = 50000    # server history rows kept (newest)
# The state blob carries the whole warehouse log, so the byte ceiling has to
# scale with the row cap: ~200 bytes per log row at 50k rows is ~10 MB on its
# own, plus the parts/projects/batches payload.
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
        state_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(app_state)")}
        if "version" not in state_columns:
            connection.exec_driver_sql("ALTER TABLE app_state ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
        lock_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(locks)")}
        if "token" not in lock_columns:
            connection.exec_driver_sql("ALTER TABLE locks ADD COLUMN token VARCHAR")
        time_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(server_time)")}
        if "provider" not in time_cols:
            connection.exec_driver_sql("ALTER TABLE server_time ADD COLUMN provider VARCHAR DEFAULT 'ntp.time.ir'")
        if "clock_ok" not in time_cols:
            connection.exec_driver_sql("ALTER TABLE server_time ADD COLUMN clock_ok BOOLEAN DEFAULT 1")
        if "clock_source" not in time_cols:
            connection.exec_driver_sql("ALTER TABLE server_time ADD COLUMN clock_source VARCHAR DEFAULT 'internet'")
        req_cols = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(stock_requests)")}
        for name, ddl in (("rejected_by", "VARCHAR"), ("rejected_at", "DATETIME"),
                          ("canceled_at", "DATETIME")):
            if name not in req_cols:
                connection.exec_driver_sql(
                    "ALTER TABLE stock_requests ADD COLUMN %s %s" % (name, ddl))
        # One-time bound on already-grown state: keep only the newest log tails.
        try:
            row = connection.exec_driver_sql("SELECT data FROM app_state WHERE id = 1").first()
            if row and row[0]:
                stored = json.loads(row[0])
                over = isinstance(stored.get("logs"), list) and len(stored["logs"]) > STATE_LOGS_CAP
                batches = stored.get("batches")
                if isinstance(batches, list):
                    for b in batches:
                        bl = b.get("logs") if isinstance(b, dict) else None
                        if isinstance(bl, list) and len(bl) > BATCH_LOGS_CAP:
                            over = True
                            break
                if over:
                    trim_state_payload(stored)
                    connection.exec_driver_sql(
                        "UPDATE app_state SET data = ? WHERE id = 1", (json.dumps(stored),))
        except Exception:
            pass
        # get_history pages by (timestamp, id); without this index every page
        # sorts the whole audit table.
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_history_ts_id ON history(timestamp, id)")
        indexes = {row[1] for row in connection.exec_driver_sql("PRAGMA index_list(locks)")}
        if "uq_locks_resource" not in indexes:
            # Legacy locks are transient and cannot identify a tab. Clear once.
            connection.exec_driver_sql("DELETE FROM locks")
            connection.exec_driver_sql("CREATE UNIQUE INDEX uq_locks_resource ON locks(resource)")

# ==== Dependency ====
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

class AuthUser:
    """Detached snapshot of the authenticated user (no ORM session attached).

    Handlers mutate through their own injected session, so nothing they do can
    leak into a request-scoped connection that is never closed.
    """
    def __init__(self, username: str, is_admin: bool, can_edit: bool):
        self.username = username
        self.is_admin = is_admin
        self.can_edit = can_edit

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
    if not pwd_context.verify(password, user.hashed_password):
        return False
    with _AUTH_CACHE_LOCK:
        if len(_AUTH_CACHE) >= 128:
            _AUTH_CACHE.clear()
        _AUTH_CACHE[key] = now + AUTH_CACHE_TTL
    return True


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
        return AuthUser(user.username, bool(user.is_admin), bool(user.can_edit))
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
        def uid(): return __import__('random').random().toString(36).slice(2,9)+Date.now().toString(36).slice(-4)  # placeholder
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
            "batches": []
        }
        state = AppState(id=1, data=json.dumps(initial_state))
        db.add(state)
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
    _trim_list_tail(payload.get("logs"), STATE_LOGS_CAP)
    batches = payload.get("batches")
    if isinstance(batches, list):
        for b in batches:
            if isinstance(b, dict):
                _trim_list_tail(b.get("logs"), BATCH_LOGS_CAP)
    return payload


def prune_history(db: Session, keep: int = HISTORY_KEEP):
    """Delete server history rows beyond the newest `keep` (best-effort).

    Must be called after the caller's commit, so a prune failure can never
    fail the request that just succeeded.

    The cutoff is resolved inside SQLite (the id of the keep-th newest row)
    instead of binding `keep` ids into an IN(...) clause: SQLite caps host
    parameters at 32766, which a 50k keep value would exceed, and a failed
    prune would let the audit table grow without limit.
    """
    try:
        if db.query(Log).count() <= keep:
            return
        cutoff = (db.query(Log.id).order_by(Log.id.desc())
                  .offset(keep - 1).limit(1).scalar())
        if cutoff is None:
            return
        db.query(Log).filter(Log.id < cutoff).delete(synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()


def log_action(db: Session, username: str, action_type: str, item_id: Optional[int] = None, details: str = ""):
    log = Log(user=username, action_type=action_type, item_id=item_id, details=details)
    db.add(log)
    db.commit()
    prune_history(db)


# ==== User-activity trail ====
# Rows in `history` are read by people, so every detail written here is a
# Persian sentence with Persian digits — the same shape the UI shows.
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _fa(value) -> str:
    """Western digits to Persian digits (audit text only)."""
    return str(value).translate(_FA_DIGITS)


# Who a row belongs to when no person did it (boot, shutdown, port change).
SERVER_ACTOR = "server"

# The audit tab reports exactly these families: sign-ins, edit-mode switches,
# admin actions and server lifecycle. Warehouse edits (part_edit, project_add,
# state_update, ...) are recorded in «رویدادهای انبار» and must never leak in
# here — not even from an older backup file.
HISTORY_GROUPS = {
    "session": ("login", "logout", "lock_acquire", "lock_release", "lock_expired"),
    "admin": ("user_create", "user_update", "user_permission", "user_password",
              "user_delete", "password_change", "backup_download", "backup_restore",
              "server_time", "history_restored"),
    "server": ("server_start", "server_stop", "server_port"),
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
        if abs(offset) > 366 * 86400:
            raise RuntimeError("پاسخ سرویس ساعت نامعتبر بود")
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
        raise HTTPException(status_code=400, detail="سال باید بین ۲۰۰۰ تا ۲۱۰۰ باشد")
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
    if abs(offset) > 366 * 86400:
        raise HTTPException(status_code=400, detail="اختلاف ساعت ارسالی نامعتبر است")
    _save_time_state(db, offset, "admin-pc")
    _save_clock_source(db, "admin-pc")
    return True, "ساعت سرور از کامپیوتر شما خوانده و ثبت شد"

# ==== Routes ====
@app.post("/api/login")
def login(credentials: HTTPBasicCredentials = Depends(basic_credentials),
          x_takeover: Optional[str] = Header(None),
          x_silent_relogin: Optional[str] = Header(None)):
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
        if active:
            if x_takeover != "true":
                db.rollback()
                raise HTTPException(status_code=409,
                                    detail="این حساب هم‌اکنون روی دستگاه دیگری فعال است؛ ورود امکان‌پذیر نیست")
            # Explicit takeover: the caller proved ownership with the password.
            # End the other device's session (and its edit lock) and continue
            # with a fresh session here. Used by the login form's
            # "force login" button when an unload beacon never arrived.
            for s in active:
                db.delete(s)
            db.query(Lock).filter(Lock.user == user.username).delete(synchronize_session=False)
            took_over = True
        session_id = secrets.token_urlsafe(32)
        db.add(UserSession(id=session_id, username=user.username))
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
        return {"username": user.username, "is_admin": user.is_admin,
                "can_edit": bool(user.is_admin or user.can_edit), "session_id": session_id,
                "created_at": account.created_at.isoformat() if account and account.created_at else None}
    finally:
        db.close()


def touch_session(session_id: Optional[str], username: str, db: Session):
    session_id = _normalize_session_id(session_id)
    if not session_id:
        raise HTTPException(status_code=401, detail="نشست کاربر مشخص نیست")
    session = db.query(UserSession).filter_by(id=session_id, username=username).first()
    if not session or session.last_seen < datetime.utcnow() - timedelta(seconds=SESSION_TTL):
        # Session belongs to one device only; a replacement login invalidates it.
        if session: db.delete(session); db.commit()
        raise HTTPException(status_code=401, detail="نشست کاربر منقضی شده یا روی دستگاه دیگری جایگزین شده است")
    now = datetime.utcnow()
    if session.last_seen < now - timedelta(seconds=SESSION_TOUCH_INTERVAL):
        session.last_seen = now
        db.commit()
    return session

def require_session(db: Session = Depends(get_db), user: AuthUser = Depends(authenticate),
                    x_session_id: Optional[str] = Header(None)) -> AuthUser:
    """Authenticate the request against the caller's active device session."""
    touch_session(x_session_id, user.username, db)
    return user

@app.post("/api/session/heartbeat")
def session_heartbeat(response: Response, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
                     x_session_id: Optional[str] = Header(None)):
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "session_id": _normalize_session_id(x_session_id)}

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
    sess = db.query(UserSession).filter_by(id=sid).first()
    if sess:
        # The row is about to vanish; keep its owner for the audit line.
        username = sess.username
        db.query(Lock).filter(Lock.user == sess.username).delete(synchronize_session=False)
        db.delete(sess)
        db.commit()
        # A closed (or refreshed) tab is this device's sign-out. An explicit
        # logout already deleted the row, so this never duplicates that row.
        log_action(db, username, "logout", details="خروج از حساب کاربری — بستن صفحه")
    return {"ok": True}


_STATE_CACHE = {"version": None, "data": None}
_STATE_CACHE_LOCK = threading.Lock()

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
    data = json.loads(state.data)
    # The warehouse log is the biggest part of the payload and the UI paginates
    # it, so it travels through /api/logs instead of every 15s poll.
    if isinstance(data, dict):
        data.pop("logs", None)
    with _STATE_CACHE_LOCK:
        _STATE_CACHE = {"version": state.version, "data": data}
    return data


# ==== Stock deduction requests (درخواست کسر قطعه) ====
def _stock_request_stock(payload, part_id):
    """(on-hand qty, available qty) read from the live state, like availableOf()."""
    part = next((p for p in (payload or {}).get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == str(part_id)), None)
    if not part:
        return None, None
    try:
        qty = int(part.get("qty") or 0)
    except (TypeError, ValueError):
        qty = 0
    reserved = 0
    for row in (payload or {}).get("reservations", []):
        if isinstance(row, dict) and str(row.get("partId")) == str(part_id) \
                and row.get("status") != "pending":
            try:
                reserved += int(row.get("qty") or 0)
            except (TypeError, ValueError):
                pass
    return qty, max(0, qty - reserved)


def _append_request_event(data, row, actor, details):
    """Write one warehouse event for a request lifecycle action.

    Kept outside every route so reject/cancel/edit/fulfill all produce the
    same shape: server time, authenticated actor, and the part_request kind
    that feeds «رویدادهای انبار ← قطعات ← درخواست کسر».
    """
    ts = server_now().isoformat() + "Z"
    logs = data.setdefault("logs", [])
    logs.append({"id": secrets.token_urlsafe(18), "ts": ts, "user": actor,
                 "action": "part_request", "actionType": "part_request",
                 "entityType": "parts", "entityId": row.part_id,
                 "partId": row.part_id, "partName": row.part_name, "qty": row.qty,
                 "source": "", "project": row.project_name, "note": row.note,
                 "details": details})
    trim_state_payload(data)


def _load_state_payload(db):
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    try:
        return state, json.loads(state.data)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="داده‌های انبار نامعتبر است")


def _stock_request_row(r, payload=None):
    """JSON view for the requests window; timestamps are server-time ISO UTC.

    Stock figures come from the *current* state, not from the request snapshot,
    so the approver always sees what is actually on hand and available now.
    """
    def stamp(value):
        return value.isoformat() + "Z" if value else ""
    stock, available = _stock_request_stock(payload, r.part_id) if payload else (None, None)
    return {"id": r.id, "partId": r.part_id, "partCode": r.part_code,
            "partName": r.part_name, "unit": r.unit, "qty": r.qty,
            "projectId": r.project_id, "projectName": r.project_name,
            "note": r.note, "requester": r.requester,
            "stockQty": stock, "availableQty": available,
            "createdAt": stamp(r.created_at), "status": r.status,
            "approvedBy": r.approved_by or "", "approvedAt": stamp(r.approved_at),
            "rejectedBy": r.rejected_by or "", "rejectedAt": stamp(r.rejected_at),
            "canceledAt": stamp(r.canceled_at)}


# The review desk only holds requests that still need a decision. Once a
# request is approved it leaves this list for good — its permanent record is
# a warehouse event under «رویدادهای انبار → قطعات → درخواست کسر».
@app.get("/api/stock-requests")
def list_stock_requests(db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    rows = (db.query(StockRequest).filter(StockRequest.status == "pending")
            .order_by(StockRequest.created_at.desc(), StockRequest.id.desc())
            .limit(500).all())
    payload = None
    try:
        current = db.query(AppState).filter(AppState.id == 1).first()
        payload = json.loads(current.data) if current else None
    except (TypeError, ValueError):
        payload = None
    return {"rows": [_stock_request_row(r, payload) for r in rows],
            "visible": len(rows), "scanned": len(rows)}


@app.get("/api/stock-requests/new")
def new_stock_requests(after: int = 0, db: Session = Depends(get_db),
                       user: AuthUser = Depends(require_session)):
    """Live-notification feed: only *pending* ids newer than `after`.

    Approved requests are history, not news — including them made the admin
    get a «new request» alert for old, already fulfilled rows at login.
    """
    rows = (db.query(StockRequest)
            .filter(StockRequest.id > after, StockRequest.status == "pending")
            .order_by(StockRequest.id.asc()).limit(50).all())
    return {"rows": [_stock_request_row(r) for r in rows],
            "maxId": max([r.id for r in rows], default=after)}


@app.post("/api/stock-requests")
def create_stock_request(payload: dict, db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_session)):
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
    try:
        qty = int((payload or {}).get("qty"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="تعداد نامعتبر است")
    if qty < 1:
        raise HTTPException(status_code=400, detail="تعداد باید حداقل ۱ باشد")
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
    db.execute(text("BEGIN IMMEDIATE"))
    row = StockRequest(part_id=part_id, part_code=str(part.get("stockCode") or ""),
                       part_name=str(part.get("name") or ""), unit=str(part.get("unit") or ""),
                       qty=qty, project_id=project_id, project_name=project_name,
                       note=note, requester=user.username, created_at=server_now(),
                       status="pending")
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"ok": True, "row": _stock_request_row(row, data)}


@app.post("/api/stock-requests/{rid}/fulfill")
def fulfill_stock_request(rid: int, db: Session = Depends(get_db),
                          user: AuthUser = Depends(require_session)):
    """Approve a request: deduct stock, stamp both actors, bump state version."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_edit_permission(db, user.username)
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="این درخواست قبلاً تأیید شده است")
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    try:
        data = json.loads(state.data)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="داده‌های انبار نامعتبر است")
    part = next((p for p in data.get("parts", []) if isinstance(p, dict)
                 and str(p.get("id")) == row.part_id), None)
    if not part:
        raise HTTPException(status_code=404, detail="قطعه ثبت‌شده در انبار پیدا نشد")
    reserved = sum(int(r.get("qty") or 0) for r in data.get("reservations", [])
                   if isinstance(r, dict) and str(r.get("partId")) == row.part_id
                   and r.get("status") != "pending")
    available = max(0, int(part.get("qty") or 0) - reserved)
    if row.qty > available:
        raise HTTPException(status_code=409,
                            detail="موجودی قابل دسترس کافی نیست (available=%d)" % available)
    part["qty"] = int(part.get("qty") or 0) - row.qty
    ts = server_now().isoformat() + "Z"
    details = ("درخواست کسر: کاربر " + row.requester + " درخواست داد و کاربر "
               + user.username + " تأیید کرد — قطعه: " + row.part_name
               + " — کد انبار: " + row.part_code + " — پروژه: " + (row.project_name or "بدون پروژه هدف")
               + ((" — یادداشت: " + row.note) if row.note else ""))
    logs = data.setdefault("logs", [])
    logs.append({"id": secrets.token_urlsafe(18), "ts": ts, "user": user.username,
                 "action": "out", "actionType": "part_request", "entityType": "parts",
                 "entityId": row.part_id, "partId": row.part_id,
                 "partName": row.part_name, "qty": row.qty,
                 "source": "", "project": row.project_name, "note": row.note,
                 "details": details})
    trim_state_payload(data)
    raw = json.dumps(data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    row.status = "done"
    row.approved_by = user.username
    row.approved_at = server_now()
    version = state.version
    db.commit()
    return {"ok": True, "version": version,
            "part": {"id": row.part_id, "qty": part["qty"]},
            "row": _stock_request_row(row, data)}


@app.get("/api/stock-requests/mine")
def my_stock_requests(limit: int = 50, db: Session = Depends(get_db),
                      user: AuthUser = Depends(require_session)):
    """The requester's own active requests plus up to 50 past ones.

    Active (`pending`) rows are never pushed out by history, so a user with a
    long history still sees every request they need to act on.
    """
    try:
        cap = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        cap = 50
    rows = (db.query(StockRequest).filter(StockRequest.requester == user.username)
            .order_by(StockRequest.created_at.desc(), StockRequest.id.desc())
            .limit(1000).all())
    active = [r for r in rows if r.status == "pending"]
    past = [r for r in rows if r.status != "pending"][:cap]
    shown = sorted(active + past,
                   key=lambda r: ((r.created_at or datetime.min), r.id), reverse=True)
    _state, payload = _load_state_payload(db)
    return {"rows": [_stock_request_row(r, payload) for r in shown],
            "active": len(active), "shown": len(shown)}


@app.post("/api/stock-requests/{rid}/reject")
def reject_stock_request(rid: int, db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_session)):
    """Reject a pending request. No stock is touched; the decision is logged."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_edit_permission(db, user.username)
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="این درخواست قبلاً پردازش شده است")
    state, data = _load_state_payload(db)
    row.status = "rejected"
    row.rejected_by = user.username
    row.rejected_at = server_now()
    details = ("درخواست کسر: کاربر " + row.requester + " درخواست داد و کاربر "
               + user.username + " آن را رد کرد — قطعه: " + row.part_name
               + " — کد انبار: " + row.part_code + " — تعداد: " + str(row.qty)
               + " — پروژه: " + (row.project_name or "بدون پروژه هدف"))
    _append_request_event(data, row, user.username, details)
    raw = json.dumps(data)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")
    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    version = state.version
    db.commit()
    return {"ok": True, "version": version, "row": _stock_request_row(row, data)}


@app.post("/api/stock-requests/{rid}/cancel")
def cancel_stock_request(rid: int, db: Session = Depends(get_db),
                         user: AuthUser = Depends(require_session)):
    """The requester withdraws their own still-pending request."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.requester != user.username:
        raise HTTPException(status_code=403, detail="فقط صاحب درخواست می‌تواند آن را لغو کند")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="این درخواست قبلاً پردازش شده است")
    state, data = _load_state_payload(db)
    row.status = "canceled"
    row.canceled_at = server_now()
    details = ("درخواست کسر: کاربر " + user.username + " درخواست خود را لغو کرد"
               + " — قطعه: " + row.part_name + " — کد انبار: " + row.part_code
               + " — تعداد: " + str(row.qty)
               + " — پروژه: " + (row.project_name or "بدون پروژه هدف"))
    _append_request_event(data, row, user.username, details)
    state.data = json.dumps(data)
    state.version += 1
    state.updated_at = server_now()
    version = state.version
    db.commit()
    return {"ok": True, "version": version, "row": _stock_request_row(row, data)}


@app.patch("/api/stock-requests/{rid}")
def edit_stock_request(rid: int, payload: dict, db: Session = Depends(get_db),
                       user: AuthUser = Depends(require_session)):
    """The requester edits qty / target project / note while still pending."""
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    row = db.query(StockRequest).filter(StockRequest.id == rid).first()
    if not row:
        raise HTTPException(status_code=404, detail="درخواست پیدا نشد")
    if row.requester != user.username:
        raise HTTPException(status_code=403, detail="فقط صاحب درخواست می‌تواند آن را ویرایش کند")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="فقط درخواست در انتظار تأیید قابل ویرایش است")
    body = payload or {}
    try:
        qty = int(body.get("qty"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="تعداد نامعتبر است")
    if qty < 1:
        raise HTTPException(status_code=400, detail="تعداد باید حداقل ۱ باشد")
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
    changes = []
    if qty != row.qty:
        changes.append("تعداد: " + str(row.qty) + " ← " + str(qty))
    if project_id != row.project_id:
        changes.append("پروژه: " + (row.project_name or "بدون پروژه هدف")
                       + " ← " + project_name)
    if note != row.note:
        changes.append("یادداشت بهروز شد")
    if not changes:
        db.commit()
        return {"ok": True, "version": state.version, "row": _stock_request_row(row, data),
                "changed": False}
    row.qty = qty
    row.project_id = project_id
    row.project_name = project_name
    row.note = note
    details = ("درخواست کسر: کاربر " + user.username + " درخواست خود را ویرایش کرد"
               + " — قطعه: " + row.part_name + " — " + "، ".join(changes))
    _append_request_event(data, row, user.username, details)
    state.data = json.dumps(data)
    state.version += 1
    state.updated_at = server_now()
    version = state.version
    db.commit()
    return {"ok": True, "version": version, "row": _stock_request_row(row, data),
            "changed": True}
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
    "pallet_add": "pallets", "pallet_edit": "pallets", "pallet_delete": "pallets",
    "pallet_group": "pallets",
    "project_add": "projects", "project_delete": "projects", "project_edit": "projects",
    "project_bom": "projects", "project_reserve": "projects",
    "project_order_add": "projects", "project_order_edit": "projects",
    "project_order_cancel": "projects",
    "category": "categories",
    "other": "other",
}
LOG_CATEGORIES = ("parts", "pallets", "projects", "categories", "other")

# action_type written by _inventory_audit_diff → kind
_KIND_BY_ACTION_TYPE = {
    "part_add": "part_add", "part_edit": "part_edit", "part_delete": "part_delete",
    "part_request": "part_request",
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
}

# Old bulk rows were written without an entity type, so their label is the only
# trustworthy hint. Just the unambiguous ones are mapped; the rest stays
# "other" and is still reachable from «همه».
_LEGACY_LABEL_KINDS = (("افزودن گروهی", "part_add"), ("حذف گروهی", "part_delete"))


def _log_kind(row: dict) -> str:
    """Kind of one warehouse log row (derived on read, never stored)."""
    kind = _KIND_BY_ACTION_TYPE.get(str(row.get("actionType") or ""))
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
    elif entity == "tree":
        kind = "category"
    elif entity == "projects":
        kind = "project_" + action
    else:
        kind = ""
    if kind in LOG_KIND_CATEGORY:
        return kind
    label = str(row.get("partName") or "")
    for prefix, legacy_kind in _LEGACY_LABEL_KINDS:
        if label.startswith(prefix):
            return legacy_kind
    return "other"


def _log_kind_matches(wanted: str, row: dict) -> bool:
    """Does one row belong to the chip the user picked?

    `parts|pallets|projects` select a whole family, a concrete kind selects one
    sub-chip, and `project:<id>` selects a single project's history. Unknown
    values behave like "all" instead of silently emptying the list.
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


_LOG_CACHE = {"version": None, "logs": [], "counts": {"all": 0}, "last_ts": "",
              "sources": [], "projects": [], "kinds": {}, "project_kinds": {},
              "haystacks": {}, "hay_lock": threading.Lock()}
_LOG_CACHE_EMPTY = _LOG_CACHE
_LOG_CACHE_LOCK = threading.Lock()


def _log_snapshot(db: Session) -> dict:
    global _LOG_CACHE
    state = db.query(AppState.version, AppState.data).filter(AppState.id == 1).first()
    if not state:
        return _LOG_CACHE_EMPTY
    version, raw = state
    with _LOG_CACHE_LOCK:
        cached = _LOG_CACHE
    if cached["version"] == version:
        return cached
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        data = {}
    rows = data.get("logs") if isinstance(data, dict) else None
    logs = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    counts = {"all": len(logs)}
    last_ts = ""
    sources, projects, kinds, project_kinds = {}, {}, {}, {}
    for row in logs:
        key = row.get("action")
        if isinstance(key, str) and key:
            counts[key] = counts.get(key, 0) + 1
        # Totals for the category chips are computed once per state version,
        # never per request.
        row_kind = _log_kind(row)
        kinds[row_kind] = kinds.get(row_kind, 0) + 1
        if row_kind.startswith("project_"):
            owner = str(row.get("entityId") or "")
            if owner:
                project_kinds[owner] = project_kinds.get(owner, 0) + 1
        ts = row.get("ts")
        if isinstance(ts, str) and ts > last_ts:
            last_ts = ts
        src = str(row.get("source") or "").strip()
        if src:
            sources[src] = sources.get(src, 0) + 1
        prj = str(row.get("project") or "").strip()
        if prj:
            projects[prj] = projects.get(prj, 0) + 1

    def pool(values: dict) -> list:
        ordered = sorted(values.items(), key=lambda item: (-item[1], item[0]))
        return [name for name, _count in ordered[:200]]

    snapshot = {"version": version, "logs": logs, "counts": counts, "last_ts": last_ts,
                "sources": pool(sources), "projects": pool(projects),
                "kinds": kinds, "project_kinds": project_kinds,
                "haystacks": {}, "hay_lock": threading.Lock()}
    with _LOG_CACHE_LOCK:
        _LOG_CACHE = snapshot
    return snapshot


def _local_logs(db: Session) -> list:
    return _log_snapshot(db)["logs"]


# Search normalization mirrors the frontend (searchNorm) so the same query
# returns the same rows no matter which side filters them.
_SEARCH_DIGIT_MAP = {
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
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
    fields = (row.get("ts"), row.get("action"), row.get("partName"), row.get("qty"),
              row.get("source"), row.get("project"), row.get("note"),
              row.get("user"), row.get("details"))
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
    """Latin digits -> Persian digits, so «12» also finds «۱۲» in the audit text."""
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


def _log_detail_text(row: dict) -> str:
    action = row.get("action")
    if action == "in":
        return " ".join(str(x) for x in (row.get("source"), row.get("price")) if x)
    if action == "out":
        return str(row.get("project") or "")
    return str(row.get("source") or "")


def _log_sort_value(row: dict, key: str):
    if key == "qty":
        try:
            return float(row.get("qty"))
        except (TypeError, ValueError):
            return None
    if key == "action":
        action = row.get("action")
        return _LOG_ACTION_LABELS.get(action, str(action or ""))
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


@app.get("/api/logs")
def get_logs(page: int = 1, per_page: int = 50, action: str = "", kind: str = "",
             q: str = "", sort: str = "ts", dir: str = "desc",
             part_id: str = "", part_name: str = "",
             db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    """One page of the warehouse log (newest first), filtered and sorted here.

    `per_page=0` returns the whole (capped) list, used by "show all", CSV
    export and backups.
    """
    snap = _log_snapshot(db)
    rows = list(reversed(snap["logs"]))  # stored oldest -> newest
    counts = snap["counts"]
    last_ts = snap["last_ts"]

    if part_id or part_name:
        rows = [row for row in rows
                if (part_id and str(row.get("partId") or "") == part_id)
                or (not row.get("partId") and part_name
                    and str(row.get("partName") or "") == part_name)]
    if action and action != "all":
        rows = [row for row in rows if row.get("action") == action]
    # Category chips of the events list (parts / pallets / projects and their
    # sub-chips) are filtered here so totals and pagination stay correct.
    wanted = (kind or "").strip()
    if wanted and wanted != "all":
        rows = [row for row in rows if _log_kind_matches(wanted, row)]
    tokens = _log_query_tokens(q)
    if tokens:
        rows = [row for row in rows if _log_matches(tokens, _log_haystack_cached(snap, row))]
    if sort and (sort != "ts" or dir == "asc"):
        rows = _sort_logs(rows, sort, dir != "asc")

    total = len(rows)
    per_page = max(0, min(int(per_page), STATE_LOGS_CAP))
    if per_page == 0:
        page_no, pages, page_rows = 1, 1, rows
    else:
        pages = max(1, (total + per_page - 1) // per_page)
        page_no = min(max(1, int(page)), pages)
        start = (page_no - 1) * per_page
        page_rows = rows[start:start + per_page]
    return {
        # `kind` travels with the row so the UI labels and the filter can never
        # disagree about what a row is.
        "rows": [dict(row, kind=_log_kind(row)) for row in page_rows],
        "page": page_no, "pages": pages, "per_page": per_page,
        "total": total, "all": per_page == 0,
        "counts": counts, "last_ts": last_ts,
    }


@app.get("/api/logs/meta")
def get_logs_meta(db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    """Tiny summary used by the landing cards, the sidebar and autocomplete."""
    snap = _log_snapshot(db)
    return {
        "total": len(snap["logs"]), "last_ts": snap["last_ts"],
        "counts": snap["counts"], "sources": snap["sources"],
        "projects": snap["projects"],
        "kinds": snap.get("kinds", {}), "project_kinds": snap.get("project_kinds", {}),
    }

_AUDIT_FIELD_LABELS = {
    "name": "نام", "groupId": "گروه", "parentId": "والد", "note": "یادداشت",
    "qty": "تعداد", "locationId": "گروه", "palletId": "پالت", "value": "مقدار",
    "unit": "واحد", "stockCode": "کد انبار", "price": "قیمت",
    "buyDate": "تاریخ خرید", "lowMin": "حد هشدار",
    "description": "توضیحات", "source": "تأمین‌کننده",
}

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
        ref = "palGroups"
    elif field == "parentId":
        ref = "palGroups" if entity_key == "palGroups" else "tree"
    elif field == "locationId":
        ref = "tree"
    elif field == "palletId":
        ref = "pallets"
    else:
        return ident
    for item in payload.get(ref, []) or []:
        if isinstance(item, dict) and str(item.get("id")) == str(ident):
            return item.get("name") or ident
    return ident

def _audit_part_name(payload, ident):
    """Resolve a part id to its name; ids alone are unreadable in a history line."""
    if ident in (None, ""):
        return "—"
    for part in payload.get("parts", []) or []:
        if isinstance(part, dict) and str(part.get("id")) == str(ident):
            return part.get("name") or ident
    return ident

def _inventory_audit_diff(old_payload: dict, new_payload: dict, with_identity=False):
    """Describe user-facing CRUD changes to inventory entities in a state save."""
    events = []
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
            if key == "pallets":
                # A pallet is only findable through its group, so a new pallet
                # records the group it was created in.
                detail += "\nگروه پالت: " + str(
                    _audit_ref_name(new_payload, "groupId", item.get("groupId"), key))
            event = (f"{prefix}_add", f"افزودن {label}", detail)
            events.append(event + (key, ident, item) if with_identity else event)
        for ident in before.keys() - after.keys():
            item = before[ident]
            event = (f"{prefix}_delete", f"حذف {label}", f"{label}: {item.get(title_key) or ident}")
            events.append(event + (key, ident, item) if with_identity else event)
        for ident in before.keys() & after.keys():
            a, b = before[ident], after[ident]
            changed = []
            for field, flabel in _AUDIT_FIELD_LABELS.items():
                if a.get(field) == b.get(field):
                    continue
                if field in ("groupId", "parentId", "locationId", "palletId"):
                    old_v = _audit_ref_name(old_payload, field, a.get(field), key)
                    new_v = _audit_ref_name(new_payload, field, b.get(field), key)
                else:
                    old_v, new_v = _audit_disp(a.get(field)), _audit_disp(b.get(field))
                changed.append(f"{flabel}: {old_v} ← {new_v}")
            attrs_a = a.get("attrs") if isinstance(a.get("attrs"), dict) else {}
            attrs_b = b.get("attrs") if isinstance(b.get("attrs"), dict) else {}
            for ak in sorted(set(attrs_a) | set(attrs_b)):
                if attrs_a.get(ak) == attrs_b.get(ak):
                    continue
                changed.append(f"ویژگی {ak}: {_audit_disp(attrs_a.get(ak))} ← {_audit_disp(attrs_b.get(ak))}")
            # Include extension fields rather than silently missing new form fields.
            for field in sorted((set(a) | set(b)) - set(_AUDIT_FIELD_LABELS) - {"id", "attrs", "createdAt", "updatedAt"}):
                if a.get(field) != b.get(field):
                    changed.append(f"{field}: {_audit_disp(a.get(field))} ← {_audit_disp(b.get(field))}")
            if key == "projects":
                # Child rows are what a project's history is actually made of,
                # so BOM, reservations and orders each get their own line
                # instead of being buried inside «ویرایش پروژه».
                project_extra = {"bom": [], "reserve": [], "order_add": [],
                                 "order_edit": [], "order_cancel": []}
                for related, related_label in (("prjItems", "قطعات پروژه"), ("reservations", "رزروها"), ("batches", "سفارش‌ها و تولید")):
                    def related_rows(payload):
                        return {str(row.get("id")): {k: v for k, v in row.items() if k not in ("logs", "updatedAt")}
                                for row in payload.get(related, []) if isinstance(row, dict) and str(row.get("prjId")) == ident}
                    old_rows, new_rows = related_rows(old_payload), related_rows(new_payload)
                    for row_id in sorted(set(old_rows) | set(new_rows)):
                        old_row, new_row = old_rows.get(row_id), new_rows.get(row_id)
                        if old_row == new_row:
                            continue
                        verb = "افزودن" if old_row is None else "حذف" if new_row is None else "ویرایش"
                        item = new_row or old_row
                        part = next((p for p in new_payload.get("parts", []) + old_payload.get("parts", [])
                                     if p.get("id") == item.get("partId")), {})
                        title = item.get("name") or part.get("name") or item.get("code") or row_id
                        row_changes = []
                        for field in sorted(set(old_row or {}) | set(new_row or {})):
                            # partsSnapshot is a technical copy of the BOM,
                            # not a user-visible field.
                            if field in ("id", "prjId", "createdAt", "partsSnapshot"):
                                continue
                            previous, current = (old_row or {}).get(field), (new_row or {}).get(field)
                            if previous == current:
                                continue
                            if field == "partId":
                                # Store ids are unreadable in a history line.
                                previous = _audit_part_name(old_payload, previous)
                                current = _audit_part_name(new_payload, current)
                            if field == "status":
                                previous = _AUDIT_STATUS_LABELS.get(str(previous), previous)
                                current = _AUDIT_STATUS_LABELS.get(str(current), current)
                            previous_disp, current_disp = _audit_disp(previous), _audit_disp(current)
                            # None and "" both render as "—": that pair is not a
                            # change, so it must not clutter the audit line.
                            if previous_disp == current_disp:
                                continue
                            field_label = {"partId": "قطعه", "manual": "قطعه دستی", "status": "وضعیت", "code": "کد", "prodCode": "کد تولید", "purpose": "کاربرد", "customer": "مشتری", "date": "تاریخ"}.get(field, _AUDIT_FIELD_LABELS.get(field, field))
                            row_changes.append(f"{field_label}: {previous_disp} ← {current_disp}")
                        bucket = ("bom" if related == "prjItems" else
                                  "reserve" if related == "reservations" else
                                  "order_cancel" if old_row is not None and str((new_row or {}).get("status") or "") == "canc" else
                                  "order_add" if old_row is None else "order_edit")
                        project_extra[bucket].append(
                            f"{verb} {title}" + ("؛ " + "؛ ".join(row_changes) if row_changes else ""))
            if changed:
                # One change per line: the details cell renders each line as a
                # separate before → after chip, so a multi-section edit stays
                # readable instead of one long «؛»-joined sentence.
                event = (f"{prefix}_edit", f"ویرایش {label}",
                         f"{label}: {b.get(title_key) or ident}\n" + "\n".join(changed))
                events.append(event + (key, ident, b) if with_identity else event)
            if key == "projects":
                for bucket, bucket_label in (("bom", "تغییر BOM"),
                                             ("reserve", "رزرو قطعات"),
                                             ("order_add", "سفارش جدید"),
                                             ("order_edit", "ویرایش سفارش"),
                                             ("order_cancel", "لغو سفارش")):
                    texts = project_extra.get(bucket) or []
                    if not texts:
                        continue
                    # The project line is a header; each related row keeps its
                    # own line under it («ویرایش سفارش …؛ تعداد: 1 ← 2»).
                    detail = f"پروژه: {b.get(title_key) or ident}\n" + "\n".join(texts)
                    event = (f"project_{bucket}", bucket_label, detail)
                    events.append(event + (key, ident, b) if with_identity else event)
    return events


def _record_warehouse_events(payload, old_payload, events, username):
    """Fill missing CRUD events, enriching (not duplicating) client part events."""
    old_ids = {row.get("id") for row in old_payload.get("logs", []) if isinstance(row, dict)}
    fresh = [row for row in payload["logs"] if row.get("id") not in old_ids]
    timestamp = server_now().isoformat() + "Z"
    for action_type, label, details, key, ident, item in events:
        action = action_type.rsplit("_", 1)[1]
        compatible = {action, "in", "out"} if key == "parts" and action == "edit" else {action}
        matches = [row for row in fresh if row.get("action") in compatible and (
            (key == "parts" and str(row.get("partId")) == ident)
            or (row.get("entityType") == key and str(row.get("entityId")) == ident))]
        if matches:
            row = matches[-1]
            row.update(user=username, ts=timestamp, entityType=key, entityId=ident)
            # One change per line, appended under whatever the client wrote.
            # Lines the client already recorded are skipped, so a part edit
            # never shows the same «before ← after» twice.
            base = str(row.get("details") or "").strip("\n")
            add = str(details or "").strip("\n")
            if base and add:
                seen = {seg.strip() for line in base.replace("\r\n", "\n").split("\n")
                        for seg in line.split("؛") if seg.strip()}
                add = "\n".join(line for line in add.split("\n")
                                if line.strip() and line.strip() not in seen)
            row["details"] = "\n".join(part for part in (base, add) if part)
        else:
            payload["logs"].append({
                "id": secrets.token_urlsafe(18), "ts": timestamp, "user": username,
                "action": action, "actionType": action_type,
                "entityType": key, "entityId": ident,
                "partId": item.get("id") if key == "parts" else None,
                "partName": item.get("name") or ident, "details": label + " — " + details,
                "note": "", "qty": item.get("qty") if key == "parts" and action != "edit" else None,
            })


def _merge_state_logs(payload: dict, old_payload: dict):
    """Keep stored log rows and apply only what this save really changed.

    The warehouse log is read page by page, so a normal save carries just the
    new rows (`logsAppend`). `logsReplace` rewrites the list (backup restore),
    and a plain `logs` array means an older cached client sent everything.
    """
    append = payload.pop("logsAppend", None)
    replace = payload.pop("logsReplace", None)
    stored = old_payload.get("logs")
    stored = stored if isinstance(stored, list) else []
    if isinstance(replace, list):
        logs = [row for row in replace if isinstance(row, dict)]
    elif isinstance(payload.get("logs"), list) and append is None:
        # Older client: it sends the whole list it holds. /api/state no longer
        # carries the log, so such a client can legitimately send an empty
        # list — never let that wipe the history that is already stored.
        incoming = [row for row in payload["logs"] if isinstance(row, dict)]
        logs = incoming if (incoming or not stored) else list(stored)
    else:
        logs = list(stored)
        if isinstance(append, list):
            logs.extend(row for row in append[:5000] if isinstance(row, dict))
    payload["logs"] = logs


@app.put("/api/state")
def set_state(payload: dict, response: Response, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
              x_state_version: Optional[str] = Header(None), x_edit_token: Optional[str] = Header(None)):
    if not (user.is_admin or user.can_edit):
        raise HTTPException(status_code=403, detail="حساب شما اجازهٔ ویرایش ندارد؛ از ادمین درخواست کنید")
    require_clock_ok(db)
    # Keep the lock check and state write in one SQLite write transaction.
    # This prevents the reaper/release endpoint changing the lock between them.
    db.execute(text("BEGIN IMMEDIATE"))
    check_edit_permission(db, user.username)
    owned_lock(db, "edit", user.username, x_edit_token)
    state = db.query(AppState).filter(AppState.id == 1).first()
    if not state:
        raise HTTPException(status_code=404, detail="State not found")
    if x_state_version != str(state.version):
        raise HTTPException(status_code=409, detail="State version conflict; reload before editing")
    try:
        old_payload = json.loads(state.data)
    except (TypeError, ValueError):
        old_payload = {}
    if not isinstance(old_payload, dict):
        old_payload = {}
    _check_pallet_names_unique(old_payload, payload)
    _check_sibling_names_unique(old_payload, payload)
    _check_project_delete_open_orders(old_payload, payload)
    _merge_state_logs(payload, old_payload)
    audit_events = _inventory_audit_diff(old_payload, payload, with_identity=True)
    _record_warehouse_events(payload, old_payload, audit_events, user.username)
    # Bound push-only lists before storing, so no client can grow state forever.
    trim_state_payload(payload)
    raw = json.dumps(payload)
    if len(raw.encode("utf-8")) > MAX_STATE_BYTES:
        raise HTTPException(status_code=413, detail="State too large; contact admin")

    state.data = raw
    state.version += 1
    state.updated_at = server_now()
    # Only the warehouse list records data changes (payload["logs"]); repeating
    # them in the user-activity trail made that list unreadable.
    version = state.version
    db.commit()
    response.headers["X-State-Version"] = str(version)
    return {"msg": "state updated", "version": version}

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

def _check_sibling_names_unique(old_payload: dict, new_payload: dict):
    """Reject a save that creates two sibling categories/groups with the same name.

    The same name under a DIFFERENT parent is fine (e.g. "x" under A and
    "x" under B are unrelated). Only siblings (same parentId) must differ.
    Applies to the parts tree ("tree") and to pallet groups ("palGroups").
    Only names that are new or changed relative to the stored state are
    checked, so a warehouse that already has a duplicate (written before
    this rule existed) can still save — the UI offers a one-click merge
    for those instead of blocking every save.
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

def check_edit_permission(db: Session, username: str):
    # Called after BEGIN IMMEDIATE: revocation cannot race this write.
    current = db.query(User).filter_by(username=username).first()
    if not current or not (current.is_admin or current.can_edit):
        raise HTTPException(status_code=403, detail="حساب شما اجازهٔ ویرایش ندارد")


def owned_lock(db: Session, resource: str, username: str, token: Optional[str]):
    lock = db.query(Lock).filter_by(resource=resource).first()
    if (not lock or lock.user != username or not token or lock.token != token
            or not lock.expires_at or lock.expires_at <= datetime.utcnow()):
        raise HTTPException(status_code=409, detail="Edit session expired or not owned; acquire a new lock and reload")
    return lock


@app.post("/api/lock/{resource}")
def acquire_lock(resource: str, db: Session = Depends(get_db), user: AuthUser = Depends(require_session)):
    require_clock_ok(db)
    db.execute(text("BEGIN IMMEDIATE"))
    check_edit_permission(db, user.username)
    existing = db.query(Lock).filter_by(resource=resource).first()
    if existing and (not existing.expires_at or existing.expires_at <= datetime.utcnow()):
        db.delete(existing)
        db.flush()
        existing = None
    if existing:
        if existing.user != user.username:
            raise HTTPException(status_code=409, detail=f"Resource locked by {existing.user}")
        # A reload destroys the old tab's in-memory token. Reclaiming a lock
        # for the same authenticated user makes the new tab usable again.
        db.delete(existing)
        db.flush()
    lock = Lock(resource=resource, user=user.username, token=secrets.token_urlsafe(32),
                expires_at=datetime.utcnow() + timedelta(seconds=LOCK_TTL))
    db.add(lock)
    # "Edit mode" is exactly this lock, so the audit line says so in words.
    detail = ("ورود به حالت ویرایش (اجازهٔ تغییر داده‌ها)" if resource == "edit"
              else f"قفل «{resource}» گرفته شد")
    db.add(Log(user=user.username, action_type="lock_acquire", details=detail))
    result = {"msg": "locked", "resource": resource, "user": user.username,
              "expires_at": lock.expires_at.isoformat(), "token": lock.token}
    db.commit()
    prune_history(db)
    return result


@app.post("/api/lock/{resource}/renew")
def renew_lock(resource: str, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
               x_edit_token: Optional[str] = Header(None)):
    db.execute(text("BEGIN IMMEDIATE"))
    check_edit_permission(db, user.username)
    lock = owned_lock(db, resource, user.username, x_edit_token)
    lock.expires_at = datetime.utcnow() + timedelta(seconds=LOCK_TTL)
    result = {"msg": "renewed", "expires_at": lock.expires_at.isoformat()}
    db.commit()
    return result

# ==== User management (admin only) ====
def require_admin(user: AuthUser = Depends(require_session)) -> AuthUser:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="فقط ادمین به این بخش دسترسی دارد")
    return user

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


def _http_get(url, timeout=12):
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "Inventory-Update-Check/1.0",
        "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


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
    manifest = next((a for a in release.get("assets", [])
                     if str(a.get("name") or "").lower() in ("update-manifest.json", "version.json")), None)
    if manifest:
        try:
            meta = json.loads(_http_get(manifest["browser_download_url"]).decode("utf-8"))
            version = str(meta.get("version") or meta.get("tag") or version)
            wanted = str(meta.get("asset") or "")
            if wanted:
                asset = next((a for a in release.get("assets", [])
                              if str(a.get("name") or "") == wanted), asset)
            sha = str(meta.get("sha256") or "")
        except Exception:
            pass
    return {"version": version, "tag": tag or version,
            "name": str(release.get("name") or tag),
            "notes": str(release.get("body") or "")[:4000],
            "asset": str(asset.get("name") or "") if asset else "",
            "assetUrl": str(asset.get("browser_download_url") or "") if asset else "",
            "size": int(asset.get("size") or 0) if asset else 0,
            "published": str(release.get("published_at") or ""),
            "sha256": sha,
            "repo": repo}


def _perform_update_check(db, force=False, actor="system"):
    """Never raises to the caller: offline / bad repo is a silent status."""
    row = _update_config_row(db)
    if not row.repo_url:
        row.last_status = "not_configured"
        row.last_error = ""
        db.commit()
        return _update_config_payload(db)
    key = row.repo_url.lower()
    now = time.time()
    with _UPDATE_CACHE_LOCK:
        cached = _UPDATE_CACHE.get(key)
    if not force and cached and (now - cached.get("at", 0)) < UPDATE_CACHE_SECONDS:
        return _update_config_payload(db)
    try:
        owner, repo = _parse_repo_url(row.repo_url)
        raw = _http_get("https://api.github.com/repos/%s/%s/releases/latest" % (owner, repo))
        release = json.loads(raw.decode("utf-8"))
        info = _release_info(release, owner + "/" + repo)
    except HTTPException:
        raise
    except Exception as exc:
        row.last_status = "offline"
        row.last_error = str(exc)[:300]
        row.last_check_at = server_now()
        db.commit()
        return _update_config_payload(db)
    with _UPDATE_CACHE_LOCK:
        _UPDATE_CACHE[key] = {"at": now, "info": info}
    newer = _ver_tuple(info["version"]) > _ver_tuple(_local_version_info()["version"])
    row.last_check_at = server_now()
    row.last_status = "available" if newer else "current"
    row.last_error = ""
    row.latest_version = info["version"] if newer else ""
    row.latest_tag = info["tag"] if newer else ""
    row.latest_name = info["name"] if newer else ""
    row.latest_notes = info["notes"] if newer else ""
    row.latest_asset = info["asset"] if newer else ""
    row.latest_size = info["size"] if newer else ""
    row.latest_published = info["published"] if newer else ""
    if newer and info["tag"] and row.last_notified_tag != info["tag"]:
        row.last_notified_tag = info["tag"]
        _add_update_history(db, actor, info["version"], info["tag"], "available",
                            "نسخهٔ جدید موجود است: " + info["version"])
    db.commit()
    return _update_config_payload(db)


def _update_loop():
    while not _UPDATE_STOP.wait(60):
        if "pytest" in sys.modules:
            continue
        try:
            with SessionLocal() as db:
                row = _update_config_row(db)
                minutes = max(15, min(int(row.interval_minutes or 60), 1440))
                if row.enabled and row.repo_url:
                    _perform_update_check(db, force=False, actor="system")
        except Exception:
            pass


def _safe_tag(tag):
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(tag or "update"))[:80]


def _verify_digest(path, expected):
    expected = (expected or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        return True  # no checksum published: allow, the report says so
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected


@app.get("/api/version")
def get_local_version():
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
    row.repo_url = raw
    row.enabled = bool(payload.get("enabled", True))
    row.interval_minutes = max(15, min(minutes, 1440))
    row.updated_at = server_now()
    row.updated_by = admin.username
    if not raw:
        row.last_status = "not_configured"
        row.latest_version = ""
        row.latest_tag = ""
        row.prepared_tag = ""
        row.prepared_file = ""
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
    status = _perform_update_check(db, force=False, actor=admin.username)
    if not status.get("available"):
        raise HTTPException(status_code=409, detail="نسخهٔ جدیدی برای نصب وجود ندارد")
    key = status["repoUrl"].lower()
    with _UPDATE_CACHE_LOCK:
        info = (_UPDATE_CACHE.get(key) or {}).get("info") or {}
    if not info.get("assetUrl"):
        raise HTTPException(status_code=400, detail="در این ریلیز فایل زیپی برای نصب پیدا نشد")
    os.makedirs(_UPDATE_DIR, exist_ok=True)
    tag = _safe_tag(status.get("latestTag") or status.get("latestVersion"))
    filename = os.path.basename(str(info.get("asset") or ("release-" + tag + ".zip")))
    target = os.path.join(_UPDATE_DIR, "%s-%s" % (tag, filename))
    try:
        raw = _http_get(info["assetUrl"], timeout=60)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="دانلود ممکن نشد: " + str(exc)[:200])
    if len(raw) > UPDATE_MAX_ASSET_BYTES:
        raise HTTPException(status_code=413, detail="حجم فایل آپدیت بیش از حد مجاز است")
    with open(target, "wb") as fh:
        fh.write(raw)
    if not _verify_digest(target, info.get("sha256") or status.get("sha256") or ""):
        try:
            os.remove(target)
        except OSError:
            pass
        raise HTTPException(status_code=400, detail="بررسی SHA-256 فایل آپدیت ناموفق بود")
    installer_src = os.path.join(os.path.dirname(APP_DIR), "tools", "update", "installer.py")
    if not os.path.isfile(installer_src):
        raise HTTPException(status_code=500, detail="اسکریپت نصب در بسته یافت نشد")
    bat = os.path.join(_UPDATE_DIR, "install-%s.bat" % tag)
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
    return {"ok": True, "tag": tag, "script": os.path.basename(bat),
            "asset": filename, "size": len(raw),
            "checksumVerified": bool(info.get("sha256")),
            "instructions": "اسکریپت نصب را دانلود، پنجرهٔ سرور را ببندید و اسکریپت را اجرا کنید."}


@app.get("/api/update/script/{tag}")
def download_update_script(tag: str, db: Session = Depends(get_db),
                           admin: AuthUser = Depends(require_admin)):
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

@app.post("/api/time")
def set_server_time(payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    action = ((payload or {}).get("action") or "").strip()
    if action == "sync":
        prefer = (((payload or {}).get("provider") or "").strip() or None)
        if prefer is not None and prefer not in TIME_PROVIDERS:
            raise HTTPException(status_code=400, detail="ارائه‌دهنده نامعتبر است")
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
    return {"port": PORT, "ips": ips,
            "urls": [f"http://{ip}:{PORT}" for ip in ips]}

@app.get("/api/users")
def list_users(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    cutoff = datetime.utcnow() - timedelta(seconds=SESSION_TTL)
    online_rows = db.query(UserSession).filter(UserSession.last_seen >= cutoff).all()
    online_by_user = {}
    for row in online_rows:
        online_by_user[row.username] = online_by_user.get(row.username, 0) + 1
    online_count = sum(online_by_user.values())
    users = db.query(User).order_by(User.username).all()
    return [{"username": u.username, "is_admin": u.is_admin, "can_edit": u.can_edit,
             "online": online_by_user.get(u.username, 0) > 0,
             "active_sessions": online_by_user.get(u.username, 0),
             "online_count": online_count,
             "created_at": u.created_at.isoformat() if u.created_at else None} for u in users]

@app.post("/api/users")
def create_user(payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    require_clock_ok(db)
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    can_edit = bool(payload.get("can_edit", False))
    if not username or not password:
        raise HTTPException(status_code=400, detail="نام کاربری و رمز الزامی است")
    # ':' is the Basic-auth username/password separator and control chars
    # break headers/inline handlers; Persian letters are fine (UTF-8 Basic).
    if ":" in username or any(ord(c) < 32 or ord(c) == 127 for c in username):
        raise HTTPException(status_code=400, detail="نام کاربری نمی‌تواند شامل «:» یا کاراکتر کنترلی باشد")
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(status_code=409, detail="این نام کاربری قبلاً ثبت شده")
    u = User(username=username, hashed_password=pwd_context.hash(password), can_edit=can_edit)
    db.add(u)
    db.commit()
    log_action(db, admin.username, "user_create",
               details=f"حساب «{username}» ساخته شد — اجازهٔ ویرایش: "
                       f"{'دارد' if can_edit else 'ندارد'}")
    return {"msg": "user created", "username": username, "can_edit": can_edit}

@app.patch("/api/users/{username}")
def update_user(username: str, payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    require_clock_ok(db)
    u = db.query(User).filter(User.username == username).first()
    if not u:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد")
    events = []  # (action_type, Persian detail) in the order they happened
    if "can_edit" in payload:
        if u.is_admin:
            raise HTTPException(status_code=400, detail="اجازهٔ ویرایش ادمین همیشه فعال است")
        u.can_edit = bool(payload["can_edit"])
        events.append(("user_permission",
                       f"اجازهٔ ویرایش برای «{username}» "
                       + ("فعال شد" if u.can_edit else "گرفته شد")))
    if "password" in payload and payload["password"]:
        u.hashed_password = pwd_context.hash(payload["password"])
        events.append(("user_password", f"رمز عبور «{username}» توسط ادمین تغییر کرد"))
    if not events:
        raise HTTPException(status_code=400, detail="چیزی برای تغییر ارسال نشده")
    db.commit()
    for action_type, detail in events:
        log_action(db, admin.username, action_type, details=detail)
    return {"msg": "user updated", "username": username, "can_edit": u.can_edit}

@app.delete("/api/users/{username}")
def delete_user(username: str, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    require_clock_ok(db)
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
    # free any locks held by the deleted user
    db.query(Lock).filter(Lock.user == username).delete()
    db.delete(u)
    db.commit()
    log_action(db, admin.username, "user_delete", details=f"حساب «{username}» حذف شد")
    return {"msg": "user deleted", "username": username}

@app.put("/api/password")
def change_own_password(payload: dict, db: Session = Depends(get_db), auth_user: AuthUser = Depends(require_session)):
    require_clock_ok(db)
    old = payload.get("old_password") or ""
    new = payload.get("new_password") or ""
    if not new:
        raise HTTPException(status_code=400, detail="رمز جدید خالی است")
    row = db.query(User).filter(User.username == auth_user.username).first()
    if not row:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد")
    if not pwd_context.verify(old, row.hashed_password):
        raise HTTPException(status_code=401, detail="رمز فعلی اشتباه است")
    row.hashed_password = pwd_context.hash(new)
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
    ("users", User, ("id", "username", "hashed_password", "is_admin", "can_edit", "created_at")),
    ("user_sessions", UserSession, ("id", "username", "created_at", "last_seen")),
    ("stock_requests", StockRequest,
     ("id", "part_id", "part_code", "part_name", "unit", "qty", "project_id", "project_name",
      "note", "requester", "created_at", "status", "approved_by", "approved_at",
      "rejected_by", "rejected_at", "canceled_at")),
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
)
_INT_COLS = {"id", "qty", "interval_hours"}
_BOOL_COLS = {"is_admin", "can_edit", "enabled", "clock_ok"}
_TS_COLS = {"created_at", "last_seen", "synced_at", "approved_at",
            "last_auto_at", "next_run_at", "last_at", "updated_at", "last_check_at"}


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


def _restore_server_tables(db: Session, admin_username: str, tables: dict) -> dict:
    """Validate then replace server-owned tables in one write transaction.

    A backup made by an older version has no `serverTables` key: missing
    tables are left untouched so an old file can still be restored safely.
    """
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
        for row in rows:
            if not isinstance(row, dict):
                raise HTTPException(status_code=400, detail=f"ردیف {name} نامعتبر است")
            item = {}
            for c in columns:
                v = row.get(c)
                if c in _TS_COLS:
                    if v in (None, ""):
                        item[c] = None
                    else:
                        try:
                            item[c] = _parse_history_ts(v)
                        except ValueError:
                            raise HTTPException(status_code=400, detail=f"تاریخ {name}.{c} نامعتبر است")
                elif c in _BOOL_COLS:
                    item[c] = bool(v)
                elif c in _INT_COLS and not (name == "user_sessions" and c == "id"):
                    try:
                        item[c] = int(v) if v not in (None, "") else None
                    except (TypeError, ValueError):
                        raise HTTPException(status_code=400, detail=f"عدد {name}.{c} نامعتبر است")
                else:
                    item[c] = None if v is None else str(v)
            parsed.append(item)
        clean[name] = parsed
    # Never restore a file that would lock the current admin out.
    if "users" in clean:
        users = clean["users"]
        if not any(u.get("is_admin") for u in users) or not any(
                u.get("username") == admin_username for u in users):
            raise HTTPException(
                status_code=400,
                detail="فایل پشتیبان شامل ادمین فعلی یا هیچ حساب ادمینی نیست")
    db.execute(text("BEGIN IMMEDIATE"))
    for name, model, _columns in _SERVER_TABLE_SPECS:
        if name not in clean:
            continue
        db.query(model).delete(synchronize_session=False)
        for item in clean[name]:
            db.add(model(**item))
    db.commit()
    return {name: len(rows) for name, rows in clean.items()}


def _build_backup_payload(db: Session) -> dict:
    """The same JSON the manual «دانلود پشتیبان» produces, built server-side."""
    row = db.query(AppState).filter(AppState.id == 1).first()
    try:
        stored = json.loads(row.data) if row and row.data else {}
    except (TypeError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    data = {}
    for k, v in stored.items():
        if k.endswith("Vis") or k == "logs":
            continue
        data[k] = v
    data["logs"] = list(stored.get("logs") or [])  # stored oldest-first, like the file
    logs = (db.query(Log).order_by(Log.timestamp.desc(), Log.id.desc())
            .limit(HISTORY_KEEP).all())
    data["serverHistory"] = history_payload(logs)
    data["serverTables"] = _server_tables_payload(db)
    data["_meta"] = {"app": "inventory", "backupVersion": 3,
                     "exportedAt": server_now().isoformat() + "Z",
                     "stateVersion": row.version if row else 0}
    return data

def _auto_backup_filename(prefix: str) -> str:
    stamp = server_now().strftime("%Y%m%d-%H%M%S")
    return f"{prefix}{stamp}.json"

def _write_backup_file(dest_dir: str, prefix: str, payload: dict) -> str:
    """Write one backup file atomically; returns its name. Raises on failure."""
    dest = (dest_dir or "").strip()
    if not dest:
        raise ValueError("محل ذخیره تنظیم نشده است")
    os.makedirs(dest, exist_ok=True)
    name = _auto_backup_filename(prefix)
    tmp = os.path.join(dest, name + ".tmp")
    final = os.path.join(dest, name)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, final)
    return name

def _prune_auto_backups(dest_dir: str):
    """Keep auto-backups from the last 30 days (and always the 5 newest)."""
    try:
        names = [n for n in os.listdir(dest_dir)
                 if n.startswith(AUTO_BACKUP_PREFIX) and n.endswith(".json")]
    except OSError:
        return
    entries = []
    for n in names:
        try:
            entries.append((n, os.path.getmtime(os.path.join(dest_dir, n))))
        except OSError:
            continue
    entries.sort(key=lambda e: e[1], reverse=True)
    cutoff = time.time() - AUTO_BACKUP_KEEP_DAYS * 86400
    for i, (n, mtime) in enumerate(entries):
        if i < AUTO_BACKUP_KEEP_MIN:
            continue
        if mtime < cutoff:
            try:
                os.remove(os.path.join(dest_dir, n))
            except OSError:
                pass

def _run_auto_backup(db: Session) -> str:
    """Do one automatic backup now; returns the file name. Raises on failure."""
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    err = _backup_dest_error(dest)
    if err:
        raise ValueError(err)
    payload = _build_backup_payload(db)
    name = _write_backup_file(dest, AUTO_BACKUP_PREFIX, payload)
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
                 user: AuthUser = Depends(require_session)):
    """Record a backup download / restore in the user-activity trail."""
    kind = ((payload or {}).get("action") or "").strip()
    if kind not in ("download", "restore"):
        raise HTTPException(status_code=400, detail="نوع عملیات نامعتبر است")
    if kind == "restore" and not user.is_admin:
        raise HTTPException(status_code=403, detail="بازیابی پشتیبان فقط برای ادمین است")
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
        _record_backup_download(db, user.username)
        log_action(db, user.username, "backup_download",
                   details=f"فایل پشتیبان دانلود شد — {summary}")
    else:
        log_action(db, user.username, "backup_restore",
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
            raise HTTPException(status_code=400, detail="فاصلهٔ زمانی باید حداقل ۱ ساعت باشد")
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
    """Auto-backup files in the configured destination (admin only)."""
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    if not dest:
        return {"files": [], "dest": "", "error": "محل ذخیره تنظیم نشده است"}
    try:
        names = [n for n in os.listdir(dest)
                 if (n.startswith(AUTO_BACKUP_PREFIX) or n.startswith(PRE_RESTORE_PREFIX))
                 and n.endswith(".json")]
    except OSError as e:
        return {"files": [], "dest": dest, "error": f"دسترسی به محل ذخیره ممکن نیست: {e}"}
    files = []
    for n in sorted(names, reverse=True):
        try:
            st = os.stat(os.path.join(dest, n))
        except OSError:
            continue
        files.append({
            "name": n,
            "mtime": datetime.utcfromtimestamp(st.st_mtime).isoformat() + "Z",
            "size": st.st_size,
            "sizeLabel": _backup_size_label(st.st_size),
        })
    return {"files": files, "dest": dest, "error": ""}


@app.get("/api/backup/files/{name}")
def download_backup_file(name: str, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Download one auto-backup file (admin only)."""
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(status_code=400, detail="نام فایل نامعتبر است")
    if not (name.startswith(AUTO_BACKUP_PREFIX) or name.startswith(PRE_RESTORE_PREFIX)) or not name.endswith(".json"):
        raise HTTPException(status_code=400, detail="نام فایل نامعتبر است")
    cfg = _get_backup_config(db)
    dest = (cfg.dest_dir or "").strip()
    path = os.path.join(dest, name) if dest else ""
    if not dest or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="فایل پشتیبان پیدا نشد")
    return FileResponse(path, media_type="application/json", filename=name)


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
        payload = _build_backup_payload(db)
        name = _write_backup_file(dest, PRE_RESTORE_PREFIX, payload)
    except Exception as e:
        return {"ok": False, "file": None, "detail": str(e)[:300]}
    return {"ok": True, "file": name}

@app.get("/api/backup/server-tables")
def export_server_tables(db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Critical server-side rows for the manual backup file (admin only)."""
    return _server_tables_payload(db)


@app.put("/api/backup/server-tables")
def import_server_tables(payload: dict, db: Session = Depends(get_db),
                         admin: AuthUser = Depends(require_admin)):
    """Restore those rows; old backup files without them are a no-op."""
    require_clock_ok(db)
    tables = (payload or {}).get("tables")
    if tables is None:
        return {"ok": True, "restored": {}}
    restored = _restore_server_tables(db, admin.username, tables)
    return {"ok": True, "restored": restored}


@app.delete("/api/lock/{resource}")
def release_lock(resource: str, db: Session = Depends(get_db), user: AuthUser = Depends(require_session),
                 x_edit_token: Optional[str] = Header(None)):
    db.execute(text("BEGIN IMMEDIATE"))
    lock = owned_lock(db, resource, user.username, x_edit_token)
    db.delete(lock)
    detail = ("خروج از حالت ویرایش و بازگشت به پیش‌نمایش" if resource == "edit"
              else f"قفل «{resource}» آزاد شد")
    db.add(Log(user=user.username, action_type="lock_release", details=detail))
    db.commit()
    prune_history(db)
    return {"msg": "released"}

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
                    detail = ("حالت ویرایش خودکار پایان یافت (تمدید نشد)" if lock.resource == "edit"
                              else f"قفل «{lock.resource}» خودکار آزاد شد (تمدید نشد)")
                    db.add(Log(user=lock.user, action_type="lock_expired", details=detail))
                    db.delete(lock)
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
    # applied here so the total and the pagination stay correct. The array
    # mode (limit) is the backup export and always carries every row.
    tokens = _history_query_tokens(q)
    if tokens:
        cond = _history_search_condition(tokens)
        if cond is not None:
            scope = scope.filter(cond)
    if page and page >= 1:
        per_page = max(0, min(per_page, HISTORY_KEEP))
        total = scope.count()
        if per_page == 0:
            # «نمایش تمام لیست»: one envelope with every retained row.
            pages, page_no = 1, 1
            logs = (scope.order_by(Log.timestamp.desc(), Log.id.desc())
                    .limit(HISTORY_KEEP).all())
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
    limit = max(1, min(limit, HISTORY_KEEP))
    # Array mode is the backup export: it must carry every stored row, including
    # legacy types the activity tab no longer shows. Only the paged view filters.
    logs = (db.query(Log).order_by(Log.timestamp.desc(), Log.id.desc())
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
def restore_history(payload: dict, db: Session = Depends(get_db), admin: AuthUser = Depends(require_admin)):
    """Replace the server audit history from a backup file (admin-only restore)."""
    require_clock_ok(db)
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
    if len(clean) > HISTORY_KEEP:
        clean = clean[-HISTORY_KEEP:]
    db.query(Log).delete()
    for c in clean:
        db.add(Log(**c))
    db.commit()
    db.add(Log(user=admin.username, action_type="backup_restore",
               details=f"پشتیبان بازیابی شد — تاریخچهٔ فعالیت کاربران هم بازگردانی شد "
                       f"({_fa(len(clean))} رکورد)"))
    db.commit()
    prune_history(db)
    return {"msg": "history restored", "rows": len(clean)}

# Serve static files (frontend) — must come after all API routes
frontend_dir = os.path.join(os.path.dirname(__file__), "frontend")
if os.path.isdir(frontend_dir):
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="static")

# ==== Run ====
if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=PORT, reload=True)