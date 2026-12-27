"""v3.8.22: SSE live events + transition model 2 registry."""
import base64
import json
from pathlib import Path

from fastapi.testclient import TestClient
import main

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")


def auth(user="admin", password="admin123"):
    token = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    return {"Authorization": "Basic " + token}


def test_compute_state_changes_delta():
    old = {"parts": [{"id": "a", "qty": 10}, {"id": "b", "qty": 1}],
           "tree": [], "pallets": [], "palGroups": [], "projects": [],
           "prjItems": [], "reservations": [], "batches": [],
           "prjGroups": [], "aggOrders": [], "logs": [], "note": "x"}
    new = json.loads(json.dumps(old))
    new["parts"][0]["qty"] = 7
    del new["parts"][1]
    new["parts"].append({"id": "c", "qty": 2})
    new["note"] = "y"
    changes = main._compute_state_changes(old, new)
    by_id = {(c["c"], c.get("id")): c for c in changes}
    assert by_id[("parts", "a")]["row"]["qty"] == 7
    assert by_id[("parts", "b")]["row"] is None
    assert by_id[("parts", "c")]["row"]["qty"] == 2
    assert by_id[("_values", None)]["values"] == {"note": "y"}


def test_compute_state_changes_cap():
    old = {"parts": [{"id": str(i), "qty": 1} for i in range(400)],
           "tree": [], "pallets": [], "palGroups": [], "projects": [],
           "prjItems": [], "reservations": [], "batches": [],
           "prjGroups": [], "aggOrders": [], "logs": []}
    new = json.loads(json.dumps(old))
    for row in new["parts"]:
        row["qty"] = 2
    assert main._compute_state_changes(old, new) is None


def test_events_endpoint_requires_auth_and_hellos():
    with TestClient(main.app) as client:
        r = client.get("/api/events")
        assert r.status_code == 401, r.text
    # Hello frame via the handler directly (TestClient cannot read an
    # infinite stream without hanging the suite).
    import asyncio

    class FakeRequest:
        async def is_disconnected(self):
            return True

    async def run():
        with main.SessionLocal() as db:
            user = main.AuthUser(username="admin", is_admin=True,
                                 can_edit=True)
            resp = await main.live_events(FakeRequest(), db=db, user=user)
            assert resp.media_type == "text/event-stream"
            first = await resp.body_iterator.__anext__()
            hello = json.loads(first[5:])
            assert hello["type"] == "hello"
            assert isinstance(hello["version"], int)
            await resp.body_iterator.aclose()

    asyncio.run(run())


def test_publish_event_reaches_subscriber_queue():
    import asyncio

    async def run():
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=10)
        with main._SSE_LOCK:
            main._SSE_SUBSCRIBERS.add((loop, queue))
        try:
            main._publish_event({"type": "state", "version": 42})
            payload = await asyncio.wait_for(queue.get(), timeout=2)
            assert '"version": 42' in payload
        finally:
            with main._SSE_LOCK:
                main._SSE_SUBSCRIBERS.discard((loop, queue))

    asyncio.run(run())


def test_frontend_transition_registry():
    for marker in ("function liveNum(", "function liveStatus(",
                   "function liveCaptureVisible(",
                   "function liveRunTransitions(",
                   "function liveSseStart(", "function liveApplyChanges(",
                   "prefers-reduced-motion",
                   "liveNum('part:'+p.id+':avail'",
                   "liveNum('part:'+p.id+':qty'",
                   "liveNum('bom:'+it.id+':qty'",
                   "liveNum('pur:'+it.key+':received'",
                   "liveNum('pallet:'+p.id+':count'",
                   "liveNum('prj:'+pr.id+':bomcount'",
                   "liveStatus('po:'+po.id+':status'",
                   "data-live-key"):
        assert marker in INDEX, marker
