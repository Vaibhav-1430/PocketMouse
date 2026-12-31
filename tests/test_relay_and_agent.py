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


def test_complete_http_pair_then_ws_phone_flow():
    """Verify full sequence: LaptopAgent -> POST /api/pair -> /ws/phone?token=... -> command routing -> emergency stop."""
    import urllib.request

    port = _get_free_port()
    app, state = create_relay_app(agent_secret="top-secret", token_secret="tok-secret")
    server = make_server("127.0.0.1", port, app, threaded=True)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    relay_http = f"http://127.0.0.1:{port}"
    agent = LaptopAgent(
        relay_url=relay_http,
        agent_secret="top-secret",
        device_id="e2e-win-laptop",
        pin="246810",
        dry_run=True,
        heartbeat_interval=5.0,
    )
    agent_thread = threading.Thread(target=agent.run_forever, daemon=True)
    agent_thread.start()

    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and state.get_laptop_ws("e2e-win-laptop") is None:
            time.sleep(0.05)
        assert state.get_laptop_ws("e2e-win-laptop") is not None

        # 1. Phone sends POST /api/pair with valid 6-digit PIN
        req = urllib.request.Request(
            f"{relay_http}/api/pair",
            data=json.dumps({"pin": "246810"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            pair_data = json.loads(resp.read().decode("utf-8"))
        assert pair_data["ok"] is True
        token = pair_data["token"]
        assert pair_data["device_id"] == "e2e-win-laptop"

        # 2. Phone connects to /ws/phone?token=... (exact Vercel->Render flow)
        phone_ws = Client.connect(f"ws://127.0.0.1:{port}/ws/phone?token={token}")
        auth_resp = json.loads(phone_ws.receive(timeout=5))
        assert auth_resp["type"] == "auth_ok"
        assert auth_resp["online"] is True

        # 3. Route move command and verify local MouseController receives it
        pos_before = agent.mouse.get_position()
        phone_ws.send(json.dumps({"type": "move", "dx": 12.0, "dy": 8.0}))
        time.sleep(0.1)
        pos_after = agent.mouse.get_position()
        assert pos_after == (pos_before[0] + 12, pos_before[1] + 8)

        # 4. Emergency stop
        phone_ws.send(json.dumps({"type": "emergency_stop"}))
        status_msg = json.loads(phone_ws.receive(timeout=5))
        assert status_msg["emergency_stopped"] is True
        assert agent.mouse.is_stopped is True

        phone_ws.close()
    finally:
        agent.stop()
        server.shutdown()


def test_cors_headers_across_endpoints_and_errors():
    """Verify explicit Vercel origin CORS headers on OPTIONS, 200, 400, 401, 429, and 500 responses."""
    origin = "https://pocketmouse-plk5.vercel.app"
    app, state = create_relay_app(agent_secret="sec123", token_secret="tok123")

    @app.route("/_test_boom")
    def boom():
        raise RuntimeError("boom")

    client = app.test_client()

    # 1. OPTIONS preflight on /api/pair
    opt = client.options("/api/pair", headers={"Origin": origin})
    assert opt.status_code == 204
    assert opt.headers.get("Access-Control-Allow-Origin") == origin
    assert "POST" in opt.headers.get("Access-Control-Allow-Methods", "")
    assert "Content-Type" in opt.headers.get("Access-Control-Allow-Headers", "")

    # 2. GET /health (200) and GET /api/status (400 + 200)
    h = client.get("/health", headers={"Origin": origin})
    assert h.status_code == 200
    assert h.headers.get("Access-Control-Allow-Origin") == origin

    st_bad = client.get("/api/status", headers={"Origin": origin})
    assert st_bad.status_code == 400
    assert st_bad.headers.get("Access-Control-Allow-Origin") == origin

    # 3. POST /api/pair -> 401 & 429 rate limit still carry CORS headers
    for _ in range(5):
        r401 = client.post("/api/pair", json={"pin": "000000"}, headers={"Origin": origin})
        assert r401.status_code == 401
        assert r401.headers.get("Access-Control-Allow-Origin") == origin

    r429 = client.post("/api/pair", json={"pin": "000000"}, headers={"Origin": origin})
    assert r429.status_code == 429
    assert r429.headers.get("Access-Control-Allow-Origin") == origin

    # 4. POST /api/pair -> 200 success carries CORS headers (from a fresh IP)
    class DummyWS:
        def send(self, _):
            pass

    state.register_laptop("cors-win", DummyWS(), "112233")
    r200 = client.post(
        "/api/pair",
        json={"pin": "112233"},
        headers={"Origin": origin, "X-Forwarded-For": "203.0.113.10"},
    )
    assert r200.status_code == 200
    assert r200.headers.get("Access-Control-Allow-Origin") == origin
    assert r200.headers.get("Access-Control-Allow-Credentials") is None

    # 5. Unhandled 500 error carries CORS headers
    r500 = client.get("/_test_boom", headers={"Origin": origin})
    assert r500.status_code == 500
    assert r500.headers.get("Access-Control-Allow-Origin") == origin

    # 6. Disallowed origin receives no Access-Control-Allow-Origin
    evil = client.post("/api/pair", json={"pin": "112233"}, headers={"Origin": "https://evil.example.com"})
    assert evil.headers.get("Access-Control-Allow-Origin") is None


def test_http_101_websocket_upgrade_headers():
    """Verify /ws/phone returns HTTP 101 Switching Protocols with Chrome-style headers."""
    import base64
    import os

    port = _get_free_port()
    app, state = create_relay_app(agent_secret="sec123", token_secret="tok123")
    server = make_server("127.0.0.1", port, app, threaded=True)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    class DummyWS:
        def send(self, _):
            pass

    state.register_laptop("ws101-win", DummyWS(), "556677")
    paired = state.pair_with_pin("556677")
    assert paired is not None
    token = paired[0]

    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET /ws/phone?token={token} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Connection: Upgrade\r\n"
            "Upgrade: websocket\r\n"
            "Origin: https://pocketmouse-plk5.vercel.app\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits\r\n"
            "\r\n"
        ).encode("ascii")
        sock.sendall(req)

        raw_resp = b""
        while b"\r\n\r\n" not in raw_resp:
            chunk = sock.recv(4096)
            if not chunk:
                break
            raw_resp += chunk

        header_block = raw_resp.split(b"\r\n\r\n", 1)[0].decode("latin1")
        assert header_block.startswith("HTTP/1.1 101 Switching Protocols"), f"Unexpected handshake: {header_block}"
        assert "Upgrade: websocket" in header_block
        assert "Connection: Upgrade" in header_block
        assert "Sec-WebSocket-Accept:" in header_block
    finally:
        sock.close()
        server.shutdown()


def test_to_wss_url():
    assert to_wss_url("https://pocketmouse.onrender.com/") == "wss://pocketmouse.onrender.com/ws/laptop"
    assert to_wss_url("http://127.0.0.1:5000") == "ws://127.0.0.1:5000/ws/laptop"
