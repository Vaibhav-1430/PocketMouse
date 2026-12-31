"""Integration tests for PocketMouse Cloud Relay and Laptop Agent."""

import json
import socket
import threading
import time

from simple_websocket import Client
from werkzeug.serving import make_server

from backend.laptop_agent import LaptopAgent, to_wss_url
from backend.relay_server import create_relay_app


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_relay_health_and_cors():
    app, _ = create_relay_app(agent_secret="sec123", token_secret="tok123")
    client = app.test_client()

    res = client.get("/health", headers={"Origin": "https://pocketmouse-demo.vercel.app"})
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "ok"
    assert res.headers.get("Access-Control-Allow-Origin") == "https://pocketmouse-demo.vercel.app"


def test_relay_rate_limit_and_expiring_pin():
    app, state = create_relay_app(agent_secret="sec123", token_secret="tok123", pin_ttl_seconds=1)
    client = app.test_client()

    # No laptop registered -> pairing fails & triggers rate limit after 5 attempts
    for _ in range(5):
        r = client.post("/api/pair", json={"pin": "123456"})
        assert r.status_code == 401
    locked = client.post("/api/pair", json={"pin": "123456"})
    assert locked.status_code == 429

    # Register fake laptop with short PIN TTL and verify expiration
    class DummyWS:
        def send(self, _):
            pass

    state.register_laptop("win-1", DummyWS(), "654321")
    assert state.pair_with_pin("654321") is not None
    time.sleep(1.1)
    assert state.pair_with_pin("654321") is None


def test_end_to_end_ws_relay_and_laptop_agent():
    """Spin up real HTTP/WebSocket relay, connect LaptopAgent + Phone WS, and route commands."""
    port = _get_free_port()
    app, state = create_relay_app(agent_secret="top-secret", token_secret="tok-secret")
    server = make_server("127.0.0.1", port, app, threaded=True)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    relay_http = f"http://127.0.0.1:{port}"
    agent = LaptopAgent(
        relay_url=relay_http,
        agent_secret="top-secret",
        device_id="test-win-laptop",
        pin="778899",
        dry_run=True,
        heartbeat_interval=5.0,
    )
    agent_thread = threading.Thread(target=agent.run_forever, daemon=True)
    agent_thread.start()

    try:
        # Wait for laptop agent to authenticate with relay
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if state.get_laptop_ws("test-win-laptop") is not None:
                break
            time.sleep(0.05)
        assert state.get_laptop_ws("test-win-laptop") is not None

        # Connect phone WebSocket and pair with PIN
        phone_ws = Client.connect(f"ws://127.0.0.1:{port}/ws/phone")
        phone_ws.send(json.dumps({"type": "auth", "pin": "778899"}))
        auth_resp = json.loads(phone_ws.receive(timeout=5))
        assert auth_resp["type"] == "auth_ok"
        assert auth_resp["online"] is True

        # Send move + recenter + emergency_stop through relay to LaptopAgent
        initial_pos = agent.mouse.get_position()
        phone_ws.send(json.dumps({"type": "move", "dx": 25.0, "dy": -10.0}))
        time.sleep(0.1)
        new_pos = agent.mouse.get_position()
        assert new_pos[0] == initial_pos[0] + 25
        assert new_pos[1] == initial_pos[1] - 10

        phone_ws.send(json.dumps({"type": "emergency_stop"}))
        status_msg = json.loads(phone_ws.receive(timeout=5))
        assert status_msg["type"] == "status"
        assert status_msg["emergency_stopped"] is True
        assert agent.mouse.is_stopped is True

        phone_ws.close()
    finally:
        agent.stop()
        server.shutdown()


def test_to_wss_url():
    assert to_wss_url("https://pocketmouse.onrender.com/") == "wss://pocketmouse.onrender.com/ws/laptop"
    assert to_wss_url("http://127.0.0.1:5000") == "ws://127.0.0.1:5000/ws/laptop"
