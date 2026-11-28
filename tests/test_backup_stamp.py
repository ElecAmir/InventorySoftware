"""«آخرین پشتیبان‌گیری» must be server truth, not a per-browser value.

The settings card shows this stamp to every user, so it is written when a
backup is downloaded and read through a session-only endpoint. The activity
trail keeps its own admin-only record; these tests make sure the two never
get confused (a restore is not a backup, and a viewer may read the stamp).

Each test builds its own SQLite file, so the app's real inventory.db is never
touched.
"""

import datetime
import os
import tempfile

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main


class FakeUser:
    def __init__(self, username="admin", is_admin=True, can_edit=True):
        self.username = username
        self.is_admin = is_admin
        self.can_edit = can_edit


def fresh_db():
    """Isolated file with the real schema, so create_all/migrate run for real."""
    fd, path = tempfile.mkstemp(prefix="invtest_", suffix=".db")
    os.close(fd)
    engine = create_engine("sqlite:///" + path.replace("\\", "/"),
                           connect_args={"check_same_thread": False})
    main.Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)(), engine, path


def close_db(db, engine, path):
    db.close()
    engine.dispose()
    try:
        os.remove(path)
    except OSError:
        pass


def test_download_stamps_the_shared_backup_time():
    db, engine, path = fresh_db()
    try:
        assert main._backup_state_payload(db) == {"last_at": "", "last_by": ""}

        main.audit_backup({"action": "download", "counts": {"parts": 3}},
                          db, FakeUser("negar"))

        # A viewer (no admin rights) reads the same stamp the admin wrote.
        payload = main.get_last_backup(db, FakeUser("viewer", is_admin=False))
        assert payload["last_at"].endswith("Z")
        assert payload["last_by"] == "negar"
        # The admin-only trail still records the download exactly once.
        assert db.query(main.Log).filter_by(action_type="backup_download").count() == 1
    finally:
        close_db(db, engine, path)


def test_restore_leaves_the_backup_time_alone():
    db, engine, path = fresh_db()
    try:
        main.audit_backup({"action": "download"}, db, FakeUser("admin"))
        before = main._backup_state_payload(db)

        main.audit_backup({"action": "restore"}, db, FakeUser("admin"))

        assert main._backup_state_payload(db)["last_at"] == before["last_at"]
        assert main._backup_state_payload(db)["last_by"] == "admin"
    finally:
        close_db(db, engine, path)


def test_newer_download_replaces_the_stamp():
    db, engine, path = fresh_db()
    try:
        main.audit_backup({"action": "download"}, db, FakeUser("first"))
        row = db.query(main.BackupState).filter_by(id=main.BACKUP_STATE_ID).first()
        row.last_at = datetime.datetime(2000, 1, 1, 0, 0, 0)
        db.commit()

        main.audit_backup({"action": "download"}, db, FakeUser("second"))

        payload = main._backup_state_payload(db)
        assert payload["last_by"] == "second"
        assert not payload["last_at"].startswith("2000")
    finally:
        close_db(db, engine, path)


def test_migrate_database_creates_the_table_in_an_old_file():
    """An existing database gets the table on the next startup (no ALTER)."""
    fd, path = tempfile.mkstemp(prefix="invtest_", suffix=".db")
    os.close(fd)
    engine = create_engine("sqlite:///" + path.replace("\\", "/"),
                           connect_args={"check_same_thread": False})
    try:
        main.Base.metadata.create_all(bind=engine)
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE backup_state")

        original = main.engine
        main.engine = engine
        try:
            main.migrate_database()
        finally:
            main.engine = original

        with engine.begin() as conn:
            names = {row[0] for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "backup_state" in names
    finally:
        engine.dispose()
        try:
            os.remove(path)
        except OSError:
            pass
