"""v3.8.24: one account, one device, many browser tabs."""
import base64
from pathlib import Path

from fastapi.testclient import TestClient
import main


ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")


def auth(user="admin", password="admin123"):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": "Basic " + token}


def login(client, device, tab, takeover=False):
    headers = {**auth(), "X-Device-Id": device, "X-Tab-Id": tab}
    if takeover:
        headers["X-Takeover"] = "true"
    return client.post("/api/login", headers=headers)


def test_same_device_many_tabs_other_device_blocked_then_takeover():
    with TestClient(main.app) as client:
        # Start clean regardless of test order.
        assert login(client, "dev-a", "tab-a1", takeover=True).status_code == 200
        a1 = login(client, "dev-a", "tab-a1")
        a2 = login(client, "dev-a", "tab-a2")
        assert a1.status_code == a2.status_code == 200, (a1.text, a2.text)
        assert a1.json()["session_id"] != a2.json()["session_id"]

        for response, tab in ((a1, "tab-a1"), (a2, "tab-a2")):
            headers = {
                **auth(),
                "X-Session-Id": response.json()["session_id"],
                "X-Device-Id": "dev-a",
                "X-Tab-Id": tab,
            }
            assert client.post("/api/session/heartbeat", headers=headers).status_code == 200
            assert client.get("/api/state", headers=headers).status_code == 200

        other = login(client, "dev-b", "tab-b1")
        assert other.status_code == 409, other.text
        assert "دستگاه دیگری" in other.json()["detail"]

        taken = login(client, "dev-b", "tab-b1", takeover=True)
        assert taken.status_code == 200, taken.text
        old_headers = {
            **auth(),
            "X-Session-Id": a1.json()["session_id"],
            "X-Device-Id": "dev-a",
            "X-Tab-Id": "tab-a1",
        }
        assert client.post("/api/session/heartbeat", headers=old_headers).status_code == 401


def test_closing_one_tab_keeps_sibling_tab():
    with TestClient(main.app) as client:
        assert login(client, "dev-a", "tab-a1", takeover=True).status_code == 200
        a1 = login(client, "dev-a", "tab-a1").json()
        a2 = login(client, "dev-a", "tab-a2").json()
        bye = client.post("/api/session/bye", json={"session_id": a1["session_id"]})
        assert bye.status_code == 200
        headers = {
            **auth(),
            "X-Session-Id": a2["session_id"],
            "X-Device-Id": "dev-a",
            "X-Tab-Id": "tab-a2",
        }
        assert client.post("/api/session/heartbeat", headers=headers).status_code == 200


def test_frontend_device_tab_routing_and_short_version():
    assert "inventory_device_id_v1" in INDEX
    assert "BroadcastChannel('inventory-auth-v1')" in INDEX
    assert "function tabClick(event,tab)" in INDEX
    assert "event.ctrlKey||event.metaKey" in INDEX
    assert "data-route=\"pur\"" in INDEX
    assert "routeHash(tab)" in INDEX
    assert '<span class="app-ver">3.8.28</span>' in INDEX
