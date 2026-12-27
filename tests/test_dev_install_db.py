"""Development installs carry the database; release installs start empty.

The installer used to ship no inventory.db at all. While the product is
being developed we want every test install to start with the current
data, so the build now takes a consistent snapshot of app/inventory.db
(SQLite backup API -- the live database is in WAL mode) and passes
/DShipDatabase=1 to ISCC. The same switch flips back to the release
behaviour ("build_windows.bat freshdb"): no database ships and the app
creates an empty one on first start.

These tests pin both modes and prove the snapshot really includes
committed WAL content, which a plain file copy would miss.
"""
import os
import sqlite3
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")
BAT = os.path.join(ROOT, "tools", "build", "build_windows.bat")
SNAPSHOT = os.path.join(ROOT, "tools", "build", "snapshot_db.py")


def _text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def test_snapshot_script_exists_and_is_pure_ascii():
    assert os.path.isfile(SNAPSHOT)
    raw = open(SNAPSHOT, "rb").read()
    non_ascii = [b for b in raw if b > 127]
    assert not non_ascii, "snapshot_db.py must stay pure ASCII"


def test_iss_defaults_to_shipping_the_database():
    text = _text(ISS)
    assert "#ifndef ShipDatabase" in text
    assert '#define ShipDatabase "1"' in text
    assert '#if ShipDatabase == "1"' in text
    # the snapshot is installed AS the app database
    assert 'Source: "inventory.ship.db"' in text
    assert 'DestName: "inventory.db"' in text
    assert 'DestDir: "{app}\\app"' in text


def test_iss_clears_stale_wal_and_shm_before_replacing_the_database():
    text = _text(ISS)
    # A -wal / -shm left over from the previous database would be applied
    # to the new file; both must be deleted before [Files] runs.
    install_delete = text.split("[InstallDelete]", 1)[1].split("[Icons]", 1)[0]
    assert 'Name: "{app}\\app\\inventory.db-wal"' in install_delete
    assert 'Name: "{app}\\app\\inventory.db-shm"' in install_delete


def test_iss_source_is_guarded_by_the_switch():
    text = _text(ISS)
    lines = text.splitlines()
    guard_at = next(i for i, ln in enumerate(lines)
                    if ln.strip() == '#if ShipDatabase == "1"')
    source_at = next(i for i, ln in enumerate(lines)
                     if 'Source: "inventory.ship.db"' in ln)
    endif_at = next(i for i in range(source_at, len(lines))
                    if lines[i].strip() == "#endif")
    assert guard_at < source_at < endif_at


def test_build_bat_passes_the_switch_and_supports_freshdb():
    bat = _text(BAT)
    assert "/DShipDatabase=!SHIPDB!" in bat
    assert '"freshdb"' in bat
    assert 'set "SHIPDB=1"' in bat
    # development build = snapshot step, release build = no database
    assert "snapshot_db.py" in bat
    assert "inventory.ship.db" in bat


def test_snapshot_includes_committed_wal_content(tmp_path):
    src = tmp_path / "live.db"
    dest = tmp_path / "snapshot.db"
    con = sqlite3.connect(str(src))
    try:
        assert con.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("INSERT INTO t VALUES (42)")
        con.commit()
        # The writer stays connected: the row lives in the -wal file and
        # may not be in the main database file yet.
        wal = tmp_path / "live.db-wal"
        assert wal.is_file() and wal.stat().st_size > 0

        proc = subprocess.run(
            [sys.executable, SNAPSHOT, str(src), str(dest)],
            capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
    finally:
        con.close()

    check = sqlite3.connect(str(dest))
    try:
        assert check.execute("SELECT x FROM t").fetchone()[0] == 42
    finally:
        check.close()


def test_snapshot_fails_loudly_on_a_missing_source(tmp_path):
    proc = subprocess.run(
        [sys.executable, SNAPSHOT, str(tmp_path / "nope.db"),
         str(tmp_path / "out.db")],
        capture_output=True, text=True)
    assert proc.returncode == 2
    assert not (tmp_path / "out.db").exists()
