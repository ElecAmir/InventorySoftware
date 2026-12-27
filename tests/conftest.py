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

# ==== Offline licensing (v75): throwaway keypair, no bypass ====
# There is no env-var or config bypass of the app's enforcement (and no
# INVENTORY_NO_LICENSE). The one env var below is CLI-only: it lets the
# vendor CLI (a subprocess) recognise the throwaway test key for its
# own key-match check -- the app never reads it, so it cannot make a
# code activate.
# Tests exercise the REAL licensing path with a fresh Ed25519 keypair per
# run: the throwaway public key is installed in-process only, trial
# markers + license files live under a temp dir (never the real machine),
# and the fingerprint is a fixed 5-component fake — the VM's real
# fingerprint is too thin (machine-id + MAC only) for the match rule,
# which needs >= 2 comparable components. Tests that need another
# machine monkeypatch licensing.collect_fingerprint for that test only.
import licensing  # noqa: E402  (path set above)
import base64  # noqa: E402
import secrets  # noqa: E402

_TEST_PRIVATE_SEED = secrets.token_bytes(32)
_TEST_PUBLIC_B64 = base64.b64encode(
    licensing.ed25519_publickey(_TEST_PRIVATE_SEED)).decode("ascii")
licensing.set_test_public_key(_TEST_PUBLIC_B64, kid="inv-2026-12-a")  # override vendor key for this kid in-process only (A: _effective_public_keys does keys.update(_TEST_PUBLIC_KEYS))
# The CLI runs as a subprocess (vendor_tool.run_generate, _gen helpers),
# so the in-process test key above does not reach it. Publish it
# to CLI subprocesses through the CLI-only env hook (the app never
# reads this variable; activation is unaffected).
os.environ.setdefault("INVENTORY_GENERATE_LICENSE_TEST_KEYS",
                    "inv-2026-12-a=%s" % _TEST_PUBLIC_B64)

_LICENSE_TMP_DIR = tempfile.mkdtemp(prefix="inventory-pytest-license-")
licensing.set_test_marker_root(_LICENSE_TMP_DIR)

_TEST_FP = {
    "machine_id": "11" * 32,
    "sysuuid": "22" * 32,
    "board": "33" * 32,
    "disk": "44" * 32,
    "cpu": "55" * 32,
}


def _test_fingerprint():
    return dict(_TEST_FP)


licensing.collect_fingerprint = _test_fingerprint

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
main.MEDIA_DIR = os.path.join(_TMP_DIR, "media", "parts")
main.ARCHIVE_DIR = os.path.join(_TMP_DIR, "archives")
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
    shutil.rmtree(_LICENSE_TMP_DIR, ignore_errors=True)


# ==== Licensing test helper ====
def issue_test_license(client, headers=None, auth=("admin", "admin123"),
                       name="Test Customer", days=None, fingerprint=None,
                       license_type=None):
    """Sign a REAL license with the throwaway test key and activate it
    through POST /api/license/activate (the real endpoint).

    When headers is None, logs in as `auth` (taking over any existing
    session for that user) and returns the fresh headers. Returns
    (response, headers, code). `days=None` issues a perpetual license;
    otherwise the license expires in `days` days. `fingerprint=None`
    uses this machine's (fake) fingerprint; pass a different dict for a
    wrong-machine license.
    """
    from datetime import datetime, timedelta

    if headers is None:
        r = client.post("/api/login", auth=auth, headers={"X-Takeover": "true"})
        assert r.status_code == 200, r.text
        headers = {"X-Session-Id": r.json()["session_id"]}
    fp = dict(fingerprint) if fingerprint is not None else licensing.collect_fingerprint()
    now = datetime.utcnow()
    payload = {
        "v": 1,
        "kid": "inv-2026-12-a",
        "type": license_type or ("perpetual" if days is None else "annual"),
        "name": name,
        "feat": ["core"],
        "hwid": fp,
        "iat": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "exp": None if days is None else
        (now + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    code = licensing.build_license_code(payload, _TEST_PRIVATE_SEED)
    resp = client.post("/api/license/activate", auth=auth, headers=headers,
                       json={"code": code})
    return resp, headers, code



# ==== Cross-file isolation (v3.8.23) ====
# Referential integrity is now enforced on the merged state, so BOM /
# reservation / batch rows left by one test file orphan when the next
# file replaces parts wholesale. Clear the dependent collections (and
# open POs/requests/locks) at each module boundary; within a file,
# cross-test state is untouched.
import pytest as _pytest  # noqa: E402


@_pytest.fixture(scope="module", autouse=True)
def _clear_dependent_rows_between_modules():
    try:
        with main.SessionLocal() as db:
            _st, data = main._load_state_payload(db)
            for key in ("prjItems", "reservations", "batches",
                        "aggOrders"):
                data[key] = []
            _st.data = main._state_raw(db, data)
            db.query(main.PurchaseOrder).delete(
                synchronize_session=False)
            db.query(main.StockRequest).delete(
                synchronize_session=False)
            db.query(main.Lock).delete(synchronize_session=False)
            db.commit()
    except Exception:
        pass
    yield
