"""One-click installer for a downloaded GitHub release.

The generated .bat calls this script with the downloaded zip and the release
tag. It backs up the database with SQLite's online backup API, backs up the
current source, waits until the user has closed the server window, then copies
only source files — never inventory.db, port.txt, venv or backup folders.
"""
import datetime
import json
import os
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
                   "__pycache__", ".pytest_cache", ".git", "node_modules"}
SOURCE_EXTENSIONS = (".py", ".html", ".js", ".css", ".json", ".md", ".bat", ".ps1",
                     ".txt", ".png", ".ico", ".svg")


def say(msg):
    print(msg, flush=True)


def stamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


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


def validate_zip(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
    required = {"app/main.py", "app/frontend/index.html"}
    missing = required - names
    if missing:
        raise SystemExit("Update package is not an inventory release. Missing: " + ", ".join(sorted(missing)))


def main():
    if len(sys.argv) < 3:
        raise SystemExit("Usage: installer.py <release.zip> <tag>")
    zip_path, tag = sys.argv[1], sys.argv[2]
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
    say("Step 1/4: backing up the database and current files...")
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
    say("Step 2/4: close the SERVER window (server.bat / taskbar) before continuing.")
    input("  Then press ENTER here to install. Nothing is changed until you do.")

    stage = os.path.join(UPDATES, "stage-%s-%s" % (tag, stamp()))
    os.makedirs(stage, exist_ok=True)
    say("Step 3/4: extracting the new release...")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(stage)
    extracted_root = stage
    if not os.path.isfile(os.path.join(stage, "app", "main.py")):
        candidates = [os.path.join(stage, d) for d in os.listdir(stage)
                      if os.path.isdir(os.path.join(stage, d))]
        found = False
        for cand in candidates:
            if os.path.isfile(os.path.join(cand, "app", "main.py")):
                extracted_root = cand
                found = True
                break
        if not found:
            raise SystemExit("Release zip has no app/main.py at any folder level.")

    say("Step 4/4: copying new source files (database and settings are kept)...")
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
    say("Backup folder: " + backup_dir)
    say("Start the server again with server.bat.")
    input("Press ENTER to close this window.")


if __name__ == "__main__":
    main()
