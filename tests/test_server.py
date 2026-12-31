"""Integration tests for PocketMouse Flask server, PIN pairing, and local security."""

import json
import pytest

from backend.server import create_app, is_local_ip, ensure_self_signed_cert


def test_is_local_ip():
    assert is_local_ip("127.0.0.1") is True
    assert is_local_ip("192.168.1.42") is True
    assert is_local_ip("10.0.0.5") is True
    assert is_local_ip("::ffff:192.168.1.10") is True
    assert is_local_ip("8.8.8.8") is False
    assert is_local_ip("invalid") is False


def test_api_info_and_pairing():
    app, state = create_app(pin="1234", dry_run=True, lan_ip="192.168.1.50", port=5000, scheme="https")
    client = app.test_client()

    # Root serves HTML
    res = client.get("/")
    assert res.status_code == 200
    assert b"POCKETMOUSE" in res.data

    # /api/info does not expose PIN
    info = client.get("/api/info").get_json()
    assert info["ip"] == "192.168.1.50"
    assert "pin" not in info

    # Wrong PIN fails
    bad = client.post("/api/pair", json={"pin": "0000"})
    assert bad.status_code == 401

    # Correct PIN returns token & config
    good = client.post("/api/pair", json={"pin": "1234"})
    assert good.status_code == 200
    data = good.get_json()
    assert data["ok"] is True
    assert data["token"] in state["valid_tokens"]
    assert "pocket_sensitivity" in data["config"]


def test_rate_limiting_after_five_failures():
    app, _ = create_app(pin="9999", dry_run=True)
    client = app.test_client()

    for _ in range(5):
        r = client.post("/api/pair", json={"pin": "0000"})
        assert r.status_code == 401

    locked = client.post("/api/pair", json={"pin": "9999"})
    assert locked.status_code == 429


def test_self_signed_cert_generation(tmp_path, monkeypatch):
    import backend.server as srv

    monkeypatch.setattr(srv, "CERTS_DIR", tmp_path)
    certs = ensure_self_signed_cert("192.168.1.77")
    assert certs is not None
    cert_file, key_file = certs
    assert (tmp_path / "cert.pem").exists()
    assert (tmp_path / "key.pem").exists()
    assert (tmp_path / "lan_ip.txt").read_text(encoding="utf-8") == "192.168.1.77"
