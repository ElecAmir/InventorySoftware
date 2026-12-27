"""3.8.31: Settings users/backup swap + TEMP bulk Mouser tool removal."""
from pathlib import Path

from fastapi.testclient import TestClient

import main

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
MAIN = (ROOT / "app" / "main.py").read_text(encoding="utf-8")


def test_settings_users_before_backup():
    seg = INDEX[INDEX.index("function renderSettings()"):]
    seg = seg[: seg.index("/* ---------- Server clock")]
    assert seg.index("usersCard(usersArr)") < seg.index("backupCard(isAdmin)")
    # nothing else moved: clock/scale stay between them, rest after backup
    assert seg.index("usersCard(usersArr)") < seg.index("serverClockCard")
    assert seg.index("scaleCard()") < seg.index("backupCard(isAdmin)")
    assert seg.index("backupCard(isAdmin)") < seg.index("updateCard(true)")


def test_temp_bulk_tool_removed():
    assert "tempBulkImagesCard" not in INDEX
    assert "TEMP (v3.8.7)" not in INDEX
    assert "TEMP (v3.8.7)" not in MAIN
    assert "mouser-bulk-images" not in MAIN
    assert not (ROOT / "tests" / "test_v387_temp_bulk_images.py").exists()
    # permanent Mouser caching kept
    assert "imagePath:info.imagePath" in INDEX


def test_temp_endpoints_gone():
    with TestClient(main.app) as c:
        for method, path in [
            ("POST", "/api/temp/mouser-bulk-images/start"),
            ("GET", "/api/temp/mouser-bulk-images/status"),
            ("POST", "/api/temp/mouser-bulk-images/stop"),
        ]:
            r = c.request(method, path)
            # 404, or 405 from the SPA catch-all: route no longer exists
            assert r.status_code in (404, 405), (path, r.status_code)


def test_auto_check_row_compact_centred():
    assert "#updMins{width:72px" in INDEX
    assert ".upd-save-row{display:flex;justify-content:center" in INDEX
    assert 'class="upd-save-row"><button id="updSaveBtn"' in INDEX
    assert "#updMins:disabled{opacity:.45" in INDEX
    # disabled until toggle enabled, saved state honoured on load
    assert "mins.disabled=!box.checked" in INDEX
    assert "(st.enabled?'':' disabled')" in INDEX
