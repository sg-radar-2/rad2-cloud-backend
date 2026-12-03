"""Render Event -> WebSocket smoke test WITHOUT attaching a fake Pi.

This test writes ONE synthetic 'final' Event to Cloud PostgreSQL.
It should not trigger camera FCM push; it will appear in app history.
Run from Windows: .\\.venv\\Scripts\\python.exe .\\tests\\test_event_render.py
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen

from websockets.asyncio.client import connect

HTTP = "https://rad2-cloud.onrender.com"
WS = "wss://rad2-cloud.onrender.com/ws/live?token="


def send_test_final(key: str, edge_id: int) -> int:
    t = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    payload = {
        "device_id": "rad2pi", "edge_event_id": edge_id,
        "kind": "final", "person": "TEST_WS_EVENT", "t": t,
        "started_at": t, "ended_at": t,
        "situation": "통과", "prob": 0.9, "abnormal": False,
        "photo": False, "details": {"reason": "LIVE event notification smoke test"},
    }
    req = Request(HTTP + "/api/device/events", method="POST",
                  data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                  headers={"X-Device-Key": key, "Content-Type": "application/json"})
    with urlopen(req, timeout=40) as resp:
        result = json.load(resp)
    if not result.get("ok"):
        raise RuntimeError("Unexpected Event POST response")
    return int(result["id"])


async def main() -> None:
    print("Render LIVE Event smoke test (does NOT connect a fake Pi)")
    print("WARNING: this creates ONE final test Event visible in Flutter history.")
    app_token = input("Paired App Token: ").strip()
    device_key = input("Render RAD2_DEVICE_API_KEY: ").strip()
    if not app_token or not device_key:
        raise SystemExit("Both credentials are required")
    edge_id = int(time.time() * 1000)  # unique-ish test-only Pi event ID
    async with connect(WS + quote(app_token, safe=""), open_timeout=30) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), timeout=8))
        print("[OK] App WebSocket connected; first message type:", first.get("type"))
        started = time.monotonic()
        cloud_id = await asyncio.to_thread(send_test_final, device_key, edge_id)
        print("[OK] POST saved test Event; Cloud ID:", cloud_id)
        async with asyncio.timeout(12):
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("type") == "event" and int(msg.get("event", {}).get("id", -1)) == cloud_id:
                    ev = msg["event"]
                    assert isinstance(ev.get("started_at"), str), ev
                    assert ev.get("kind") == "final", ev
                    print("[PASS] Same Cloud Event ID arrived on /ws/live")
                    print("Event: id={}, kind={}, situation={}, started_at={}".format(
                        ev["id"], ev["kind"], ev["situation"], ev["started_at"]))
                    print("Elapsed since starting HTTP POST: {:.2f}s".format(time.monotonic() - started))
                    break
    print("NOTE: exact <1s latency must be measured separately under real load.")


if __name__ == "__main__":
    asyncio.run(main())
