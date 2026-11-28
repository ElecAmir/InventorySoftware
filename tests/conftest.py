import atexit
import os
import shutil
import sys
import tempfile

# Never hit the real internet clock during tests: lifespan auto-sync is
# skipped and sync tests mock the HTTP layer instead.
os.environ.setdefault("INVENTORY_NO_TIMESYNC", "1")

# The application lives in app/ (main.py). Make it importable so that
# `import main` keeps working when pytest runs from the project root.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

# ==== Database isolation ====
# main.py hardcodes app/inventory.db. Without this swap every TestClient
# lifespan (migrate + seed + server_time writes) and every main.SessionLocal()
# in the tests would read and WRITE THE PRODUCTION DATABASE: history-restore
# tests delete all audit rows, session tests log out every live user, and
# activity tests plant permanent trial parts. Point the module at a fresh
# temporary SQLite file instead, so a pytest run can never touch real data.
# The temporary database is created empty; the app lifespan migrates and
# seeds it (admin/admin123), which is exactly what the tests assume.
import main  # noqa: E402  (path set above)
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

_TMP_DIR = tempfile.mkdtemp(prefix="inventory-pytest-")
_TEST_DB = os.path.join(_TMP_DIR, "inventory-test.db")
_TEST_URL = "sqlite:///" + _TEST_DB.replace("\\", "/")

_test_engine = create_engine(
    _TEST_URL, connect_args={"check_same_thread": False, "timeout": 10}
)


@event.listens_for(_test_engine, "connect")
def _test_sqlite_pragmas(dbapi_connection, _connection_record):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=10000")
    finally:
        cursor.close()


main.engine = _test_engine
main.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_test_engine)
main.DB_PATH = _TEST_DB
main.DATABASE_URL = _TEST_URL

# Keep the test run hermetic: no mDNS advertisement on the real LAN while
# pytest exercises the lifespan. Network-info tests call the helpers directly.
main.start_mdns = lambda: None
main.stop_mdns = lambda: None


@atexit.register
def _cleanup_test_db():
    try:
        _test_engine.dispose()
    except Exception:
        pass
    shutil.rmtree(_TMP_DIR, ignore_errors=True)

