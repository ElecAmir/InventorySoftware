"""One-click installer for a downloaded GitHub release.

The generated .bat calls this script with the downloaded zip and the release
tag. It backs up the database with SQLite's online backup API, backs up the
current source, waits until the user has closed the server window, then
extracts the new release to a stage folder (v88: extract BEFORE the wipe,
so a corrupt zip can no longer leave the app with no main.py), wipes the
old source files (v84: files the new release no longer ships are deleted
instead of lingering next to the new code) and copies only source files —
never inventory.db, port.txt, venv or backup folders. The wipe always runs
AFTER the backup, so everything it removes is recoverable from
previous-source.zip in the backup folder.
"""
import datetime
import json
import os
import re
import shutil
import sqlite3
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # .../Inventory Project
APP = os.path.join(ROOT, "app")
DB = os.path.join(APP, "inventory.db")
UPDATES = os.path.join(ROOT, "_updates")
BACKUPS = os.path.join(ROOT, "_update_backups")

PROTECTED_NAMES = {"inventory.db", "port.txt", "venv", "_updates", "_update_backups",
                   "__pycache__", ".pytest_cache", ".git", "node_modules",
                   # 3.5.3: the code-only update zip has no wheels\, so the
                   # wipe used to delete wheels\README.md and SHA256SUMS.txt
                   # (both .md/.txt) and the update never restored them.
                   "wheels",
                   # 3.7.0: part-image files and yearly archives are user
                   # data; .png is a source extension, so without this
                   # the wipe deleted media/parts/*.png on update.
                   "media", "archives"}
SOURCE_EXTENSIONS = (".py", ".html", ".js", ".css", ".json", ".md", ".bat", ".ps1",
                     ".txt", ".png", ".ico", ".svg", ".webmanifest",
                     # v3.3.0: the Inno Setup script (tools/build/*.iss) and
                     # the Control Panel launcher (tools/control_panel/*.pyw)
                     # are source deliverables: without these two, an in-app
                     # update silently dropped InventoryProject.iss and
                     # control_panel.pyw. Wipe implication: like .txt, a
                     # .iss/.pyw in the OLD tree is now wiped on update too
                     # (recoverable from previous-source.zip, as always).
                     ".iss", ".pyw",
                     # v76: the license module ships as source (app/licensing.py),
                     # so it works on every Python >= 3.10. ".pyc"/".pyd" stay
                     # in the allow-list for future compiled modules; harmless
                     # if unused. A .pyc under __pycache__ is still skipped
                     # (PROTECTED_NAMES).
                     ".pyc", ".pyd")


def say(msg):
    print(msg, flush=True)


def _safe_tag(tag):
    """Sanitize a release tag for use in a path (v88, D-minor-7).

    Mirrors main.py's _safe_tag: only [A-Za-z0-9._-] survives, capped
    at 80 chars. A direct invocation with a tag such as ../../evil
    used to build backup_dir/stage paths outside the project root;
    prepare_update() sanitizes, but the installer itself did not.
    """
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(tag or "update"))[:80]


def stamp():
    # v88 (D-minor-8): microsecond resolution. The old 1-second stamp
    # plus makedirs(..., exist_ok=True) let two runs with the same tag
    # in the same second share (and overwrite each other's) backup dir.
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def copy_sources(src_root, dst_root, skip_names):
    count = 0
    for base, dirs, files in os.walk(src_root):
        dirs[:] = [d for d in dirs if d not in PROTECTED_NAMES]
        rel = os.path.relpath(base, src_root)
        if rel == ".":
            rel = ""
        target_dir = dst_root if not rel else os.path.join(dst_root, rel)
        os.makedirs(target_dir, exist_ok=True)
        for name in files:
            if name in PROTECTED_NAMES or name in skip_names:
                continue
            if not name.endswith(SOURCE_EXTENSIONS):
                continue
            src = os.path.join(base, name)
            shutil.copy2(src, os.path.join(target_dir, name))
            count += 1
    return count


def wipe_old_sources():
    """Delete the previous install's source files from ROOT (v84).

    Mirrors copy_sources exactly: the same PROTECTED_NAMES are pruned and
    only files whose extension is in SOURCE_EXTENSIONS are removed, so
    inventory.db (and its -wal/-shm sidecars), port.txt, venv/, _updates/,
    _update_backups/, __pycache__ and any non-source personal file survive.
    Directories left empty by the wipe are removed bottom-up, except
    protected directories and ROOT itself. The running installer file is
    skipped (the copy step overwrites it from the new zip anyway).

    Must only be called AFTER the Step 1 backup: everything removed here
    is recoverable from previous-source.zip in the backup folder.
    Returns (removed_files, removed_empty_dirs).
    """
    self_file = os.path.abspath(__file__)
    removed_files = 0
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in PROTECTED_NAMES]
        for name in files:
            if name in PROTECTED_NAMES:
                continue
            if not name.endswith(SOURCE_EXTENSIONS):
                continue
            full = os.path.join(base, name)
            if os.path.abspath(full) == self_file:
                continue
            os.remove(full)
            removed_files += 1
    removed_dirs = 0
    for base, dirs, files in os.walk(ROOT, topdown=False):
        if os.path.abspath(base) == os.path.abspath(ROOT):
            continue
        if os.path.basename(base) in PROTECTED_NAMES:
            continue
        try:
            if not os.listdir(base):
                os.rmdir(base)
                removed_dirs += 1
        except OSError:
            pass
    return removed_files, removed_dirs


def backup_database(dest_dir):
    if not os.path.isfile(DB):
        return "no database found"
    target = os.path.join(dest_dir, "inventory.db")
    source = sqlite3.connect(DB)
    try:
        out = sqlite3.connect(target)
        try:
            source.backup(out)
        finally:
            out.close()
    finally:
        source.close()
    check = sqlite3.connect(target)
    try:
        tables = [r[0] for r in check.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    finally:
        check.close()
    return "%d tables backed up" % len(tables)


def _requirements_text(root):
    """app/requirements.txt as text, or '' when it does not exist."""
    try:
        with open(os.path.join(root, "app", "requirements.txt"),
                  "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def requirements_changed(stage_root, install_root=None):
    """True when the update changes app/requirements.txt.

    The updater copies source files but never rebuilds venv, so such an
    update must be refused (3.5.3) -- see main().
    """
    old = _requirements_text(install_root or ROOT)
    new = _requirements_text(stage_root)
    return bool(old and new and old != new)


def validate_zip(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        # v88 (D-M6): CRC-check every member BEFORE the wipe. The old
        # check only verified that three names were present, so a zip
        # with a corrupted CRC passed validation, the wipe removed the
        # old sources, and the extract then failed with Bad CRC-32 --
        # leaving the app with no main.py (backup intact, but no
        # automatic restore).
        bad = zf.testzip()
        if bad is not None:
            raise SystemExit(
                "Update package is corrupt (bad CRC for %s). "
                "Nothing was changed." % bad)
    required = {"app/main.py", "app/frontend/index.html",
                # v76: the license module ships as source (app/licensing.py),
                # so it imports on every Python >= 3.10. A release without
                # it must never install — the updated server would have no
                # license module at all (and main.py fails closed without it).
                "app/licensing.py"}
    missing = required - names
    if missing:
        raise SystemExit("Update package is not an inventory release. Missing: " + ", ".join(sorted(missing)))


def main():
    if len(sys.argv) < 3:
        raise SystemExit("Usage: installer.py <release.zip> <tag>")
    zip_path, tag = sys.argv[1], _safe_tag(sys.argv[2])
    if not os.path.isfile(zip_path):
        raise SystemExit("Release file not found: " + zip_path)
    validate_zip(zip_path)

    local_version = "unknown"
    try:
        with open(os.path.join(APP, "version.json"), "r", encoding="utf-8") as fh:
            local_version = json.load(fh).get("version", local_version)
    except Exception:
        pass

    backup_dir = os.path.join(BACKUPS, "backup-%s-%s" % (tag, stamp()))
    os.makedirs(backup_dir, exist_ok=True)
    say("Step 1/5: backing up the database and current files...")
    try:
        say("  Database: " + backup_database(backup_dir))
    except Exception as exc:
        raise SystemExit("Database backup FAILED. Nothing was changed. " + str(exc))
    source_zip = os.path.join(backup_dir, "previous-source.zip")
    n = copy_sources(ROOT, backup_dir, {"previous-source.zip"})
    with zipfile.ZipFile(source_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for base, dirs, files in os.walk(backup_dir):
            dirs[:] = [d for d in dirs if d != "inventory.db"]
            for name in files:
                if name == "previous-source.zip":
                    continue
                full = os.path.join(base, name)
                zf.write(full, os.path.relpath(full, backup_dir))
    say("  Source: %d files backed up" % n)

    say("")
    say("Step 2/5: close the SERVER window (server.bat / taskbar) before continuing.")
    input("  Then press ENTER here to install. Nothing is changed until you do.")

    # v88 (D-M6): extract FIRST (Step 3), wipe only after a successful
    # extract (Step 4). The old order wiped the old sources before
    # extracting, so a corrupt zip left the app with no main.py. The
    # extract now happens while the old tree is still intact, so an
    # extract failure aborts with the old version untouched.
    stage = os.path.join(UPDATES, "stage-%s-%s" % (tag, stamp()))
    os.makedirs(stage, exist_ok=True)
    say("Step 3/5: extracting the new release...")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(stage)
    except Exception as exc:
        raise SystemExit("Extracting the update package FAILED (%s). "
                         "Nothing was changed; the old version is intact."
                         % exc)
    if not os.path.isfile(os.path.join(stage, "app", "main.py")):
        # v88 (D-minor-10): the nested-folder fallback is gone --
        # validate_zip() requires the flat names app/main.py etc., so a
        # top-level folder can never reach this point; reaching it means
        # the zip is not a release after all.
        raise SystemExit("Release zip has no app/main.py at the top level.")

    # v3.5.3: the updater copies source files but never rebuilds venv, so a
    # release that changes requirements.txt would leave the old packages in
    # place and the app would crash on the new import. Refuse BEFORE the
    # wipe and send the user to the full installer (it ships the wheels).
    if requirements_changed(stage):
        shutil.rmtree(stage, ignore_errors=True)
        raise SystemExit(
            "This update changes app/requirements.txt, so the Python "
            "packages must be updated too. The in-app updater cannot do "
            "that. Nothing was changed: run the full InventoryProject "
            "Setup instead.")

    # v84: wipe AFTER the backup above, so anything removed here is
    # recoverable from previous-source.zip in the backup folder.
    say("")
    say("Step 4/5: removing old source files from the previous version...")
    wiped_files, wiped_dirs = wipe_old_sources()
    say("  Removed %d old source files (%d empty folders removed)" % (wiped_files, wiped_dirs))
    say("  Kept: inventory.db, port.txt, venv, _updates, _update_backups and your other files.")

    extracted_root = stage

    say("Step 5/5: copying new source files (database and settings are kept)...")
    copy_sources(extracted_root, ROOT, set())
    marker = {
        "from": local_version,
        "to": tag,
        "installed_at": datetime.datetime.utcnow().isoformat() + "Z",
        "backup": backup_dir,
    }
    with open(os.path.join(BACKUPS, "last-install.json"), "w", encoding="utf-8") as fh:
        json.dump(marker, fh, ensure_ascii=False, indent=2)

    say("")
    say("UPDATE INSTALLED. Your inventory.db was NOT replaced.")
    say("Old source files removed: %d (recoverable from the backup below)." % wiped_files)
    say("Backup folder: " + backup_dir)
    say("Start the server again with server.bat.")
    input("Press ENTER to close this window.")


if __name__ == "__main__":
    main()
