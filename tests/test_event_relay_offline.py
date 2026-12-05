"""Offline integration smoke for Cloud Event -> existing WebSocket (no DB credentials).
Run: python -m pytest -q tests/test_event_relay_offline.py
"""
import asyncio
import importlib.util
import os
import sys
import types
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, BackgroundTasks
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[1]
if (ROOT / "ready_to_copy").is_dir():
    ROOT = ROOT / "ready_to_copy"

# Stand-in modules: tests don't reach real PostgreSQL, Firebase, or credentials.
app_stub = types.ModuleType("app_api")
app_stub.DEVICE_ID = "rad2pi"
app_stub.EVENT_COLUMNS = "id, kind, person, t, started_at, ended_at, situation, prob, abnormal, photo, label, details"


def view(row, detailed=False):
    out = {k: v for k, v in row.items() if k != "details"}
    for k in ("t", "started_at", "ended_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat(timespec="milliseconds")
    if detailed:
        out.update(row.get("details") or {})
    return out


app_stub._event_view = view
sys.modules["app_api"] = app_stub

psycopg_stub = types.ModuleType("psycopg")
psycopg_types_stub = types.ModuleType("psycopg.types")
psycopg_json_stub = types.ModuleType("psycopg.types.json")
psycopg_rows_stub = types.ModuleType("psycopg.rows")


class Jsonb:
    def __init__(self, value):
        self.obj = value


psycopg_json_stub.Jsonb = Jsonb
psycopg_rows_stub.dict_row = object()
sys.modules.update({"psycopg": psycopg_stub, "psycopg.types": psycopg_types_stub,
                    "psycopg.types.json": psycopg_json_stub, "psycopg.rows": psycopg_rows_stub})

services_stub = types.ModuleType("services")
push_stub = types.ModuleType("services.push_dispatcher")
async def no_push(*args):
    return None
push_stub.dispatch_camera_push = no_push
sys.modules["services"] = services_stub
sys.modules["services.push_dispatcher"] = push_stub


class FakeResult:
    def __init__(self, row=None):
        self.row = row
    def fetchone(self):
        return self.row


class FakeConnection:
    events = {}
    next_id = 100
    committed = 0

    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            type(self).committed += 1
    def cursor(self, row_factory=None):
        return self
    def fetchone(self):
        return getattr(self, "_row", None)
    def execute(self, sql, params=None):
        if "INSERT INTO devices" in sql:
            return FakeResult()
        if "INSERT INTO events" in sql:
            (
            device, 
            edge_id, 
            kind, 
            person, 
            t, 
            started, 
            ended, 
            situation, 
            prob, 
            abnormal, 
            photo, 
            details,
            person_key,
            model
            ) = params
            key = (device, edge_id)
            stored = type(self).events.get(key)
            if stored is None:
                cloud_id = type(self).next_id
                type(self).next_id += 1
                stored = {"id": cloud_id, "device_id": device,
                          "edge_event_id": edge_id, "label": None, "photo": photo}
            stored.update({"kind": kind, "person": person, "t": t,
                           "started_at": stored.get("started_at") or started,
                           "ended_at": ended, "situation": situation,
                           "prob": prob, "abnormal": abnormal,
                           "details": details.obj})
            type(self).events[key] = stored
            return FakeResult((stored["id"],))
        if "SELECT 1 FROM devices" in sql:
            return FakeResult((1,))
        if "SELECT id, kind, person, t" in sql:
            cloud_id, device_id = params
            row = next((v for v in type(self).events.values()
                        if v["id"] == cloud_id and v["device_id"] == device_id), None)
            self._row = row
            return self
        raise AssertionError("Unexpected SQL: " + sql)


db_stub = types.ModuleType("db")
connection_stub = types.ModuleType("db.connection")
connection_stub.get_connection = FakeConnection
sys.modules["db"] = db_stub
sys.modules["db.connection"] = connection_stub


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


live = load("live_api")
device = load("device_events")
live._device_for_app_token = lambda token: "rad2pi" if token == "paired-demo" else None
os.environ["RAD2_DEVICE_API_KEY"] = "fake-device-key-for-test-only"

app = FastAPI()
app.include_router(live.router)
app.include_router(device.router)


def event_payload(edge_id=123, kind="camera", situation="배회", started_at=None):
    body = {
        "device_id": "rad2pi", "edge_event_id": edge_id,
        "kind": kind, "person": "T3", "t": "2026-12-03T19:10:00+09:00",
        "situation": situation, "prob": 0.9,
        "abnormal": True, "photo": False, "details": {},
        "ended_at": None,
    }
    if started_at is not None:
        body["started_at"] = started_at
    return body


def test_event_relays_to_two_viewers_and_updated_id_reuses_cloud_id():
    # Use two hub subscribers for this HTTP/DB + fan-out integration test.
    # Nesting two Starlette TestClient websocket contexts can race during
    # teardown on Python 3.15; a separate test covers the actual WS endpoint.
    with TestClient(app) as c:
        a = live.hub.subscribe("rad2pi")
        b = live.hub.subscribe("rad2pi")
        try:
            assert a.frame["radar"] == "disconnected"
            assert b.frame["radar"] == "disconnected"
            res = c.post("/api/device/events", json=event_payload(),
                         headers={"X-Device-Key": "fake-device-key-for-test-only"})
            assert res.status_code == 200, res.text
            ident = res.json()["id"]
            for viewer in (a, b):
                assert len(viewer.events) == 1
                msg = viewer.events.popleft()
                assert msg["type"] == "event", msg
                assert msg["event"]["id"] == ident
                assert isinstance(msg["event"]["started_at"], str)
                assert msg["event"]["ended_at"] is None

            # Upsert of same Pi edge_id reuses Cloud numeric id and re-publishes.
            res2 = c.post("/api/device/events", json=event_payload(situation="반복 접근"),
                          headers={"X-Device-Key": "fake-device-key-for-test-only"})
            assert res2.status_code == 200
            assert res2.json()["id"] == ident
            for viewer in (a, b):
                assert len(viewer.events) == 1
                msg = viewer.events.popleft()
                assert msg["type"] == "event"
                assert msg["event"]["id"] == ident
                assert msg["event"]["situation"] == "반복 접근"
            assert FakeConnection.committed >= 4
        finally:
            live.hub.unsubscribe("rad2pi", a)
            live.hub.unsubscribe("rad2pi", b)


class FakeWebSocket:
    """Async in-process WebSocket: avoid TestClient teardown races on py3.15."""

    def __init__(self, token):
        self.query_params = {"token": token}
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.accepted = False
        self.close_code = None

    async def accept(self):
        self.accepted = True

    async def close(self, code):
        self.close_code = code

    async def receive_text(self):
        item = await self.incoming.get()
        if item is None:
            raise WebSocketDisconnect(code=1000)
        return item

    async def send_json(self, value):
        await self.outgoing.put(value)


async def run_final_event_and_heartbeat_when_no_pi():
    ws = FakeWebSocket("paired-demo")
    task = asyncio.create_task(live.ws_flutter_live(ws))
    try:
        first = await asyncio.wait_for(ws.outgoing.get(), timeout=2.0)
        assert ws.accepted
        assert first["type"] == "frame"
        assert first["radar"] == "disconnected"

        # No Pi data: server emits another status frame within ~1s.
        idle = await asyncio.wait_for(ws.outgoing.get(), timeout=2.5)
        assert idle["type"] == "frame"
        assert "t" in idle and idle["radar"] == "disconnected"

        # Route handler + background delivery: TestClient HTTP is covered
        # separately by the two-subscriber fan-out test above.
        background_tasks = BackgroundTasks()
        response = device.receive_event(
            device.DeviceEvent.model_validate(event_payload(
                edge_id=444, kind="final", situation="귀가",
                started_at="2026-12-03T19:09:00+09:00")),
            background_tasks=background_tasks,
            x_device_key="fake-device-key-for-test-only",
        )
        assert response["ok"] is True
        await background_tasks()
        msg = await asyncio.wait_for(ws.outgoing.get(), timeout=2.0)
        assert msg["type"] == "event", msg
        assert msg["event"]["started_at"].startswith("2026-12-03")
        assert msg["event"]["kind"] == "final"
    finally:
        await ws.incoming.put(None)
        await asyncio.wait_for(task, timeout=2.0)


def test_final_event_and_heartbeat_when_no_pi():
    asyncio.run(run_final_event_and_heartbeat_when_no_pi())


def test_frame_flood_does_not_evict_event():
    hub = live.LiveHub()
    sub = hub.subscribe("rad2pi")
    assert sub.frame["type"] == "frame"
    hub.publish_event("rad2pi", {"id": 555, "started_at": "2026-12-03T19:10:00+09:00"})
    for i in range(250):
        hub.publish_frame("rad2pi", {"type": "frame", "t": str(i),
                                           "radar": "ok", "people": []})
    assert len(sub.events) == 1
    assert sub.events[0]["event"]["id"] == 555
    assert sub.frame["t"] == "249"


def test_invalid_app_token_rejected():
    async def check():
        ws = FakeWebSocket("wrong")
        await live.ws_flutter_live(ws)
        assert not ws.accepted
        assert ws.close_code == 1008

    asyncio.run(check())
