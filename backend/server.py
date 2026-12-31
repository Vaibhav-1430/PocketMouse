"""PocketMouse local Wi-Fi server with HTTPS, QR pairing, PIN auth, and WebSocket control."""

import argparse
import datetime
import ipaddress
import json
import logging
import math
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

from flask import Flask, jsonify, request, send_from_directory, abort
from flask_sock import Sock

from backend.motion_config import MotionConfig, PRESETS
from backend.mouse_controller import MouseController

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("pocketmouse.server")

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
CERTS_DIR = Path(__file__).resolve().parent / "certs"


def get_local_ipv4() -> str:
    """Detect the laptop's active local Wi-Fi/LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    try:
        _, _, ips = socket.gethostbyname_ex(socket.gethostname())
        for ip in ips:
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass

    return "127.0.0.1"


def is_local_ip(remote_addr: Optional[str]) -> bool:
    """Verify the client IP belongs to localhost or a private LAN subnet."""
    if not remote_addr:
        return False
    # Handle IPv4-mapped IPv6 addresses like ::ffff:192.168.1.10
    if remote_addr.startswith("::ffff:"):
        remote_addr = remote_addr[7:]
    try:
        ip_obj = ipaddress.ip_address(remote_addr)
        return ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_link_local
    except ValueError:
        return False


def ensure_self_signed_cert(lan_ip: str) -> Optional[Tuple[str, str]]:
    """Generate or reuse a self-signed TLS cert with SANs for localhost and the LAN IP."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        logger.warning("cryptography not installed; HTTPS unavailable.")
        return None

    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    cert_path = CERTS_DIR / "cert.pem"
    key_path = CERTS_DIR / "key.pem"
    ip_marker = CERTS_DIR / "lan_ip.txt"

    if cert_path.exists() and key_path.exists() and ip_marker.exists():
        if ip_marker.read_text(encoding="utf-8").strip() == lan_ip:
            return (str(cert_path), str(key_path))

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "PocketMouse Local"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "PocketMouse"),
    ])

    san_list = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    try:
        san_list.append(x509.IPAddress(ipaddress.ip_address(lan_ip)))
    except ValueError:
        pass

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_list), critical=False)
        .sign(key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    ip_marker.write_text(lan_ip, encoding="utf-8")
    logger.info("Generated self-signed TLS certificate for %s", lan_ip)
    return (str(cert_path), str(key_path))


def print_qr_code(url: str) -> None:
    """Render an ASCII QR code in the terminal for quick phone pairing."""
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception as exc:
        logger.warning("Could not render terminal QR code: %s", exc)


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def create_app(
    pin: Optional[str] = None,
    dry_run: bool = False,
    lan_ip: Optional[str] = None,
    port: int = 5000,
    scheme: str = "https",
) -> Tuple[Flask, Dict[str, Any]]:
    """Create and configure the Flask + WebSocket PocketMouse application."""
    app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="")
    sock = Sock(app)

    active_pin = pin or f"{secrets.randbelow(10000):04d}"
    detected_ip = lan_ip or get_local_ipv4()
    motion_config = MotionConfig()
    mouse = MouseController(max_delta=motion_config.max_delta_per_tick, dry_run=dry_run)

    valid_tokens: Set[str] = set()
    failed_attempts: Dict[str, Tuple[int, float]] = {}  # ip -> (count, lock_until)

    state: Dict[str, Any] = {
        "pin": active_pin,
        "lan_ip": detected_ip,
        "port": port,
        "scheme": scheme,
        "mouse": mouse,
        "config": motion_config,
        "valid_tokens": valid_tokens,
        "active_clients": 0,
    }

    @app.before_request
    def restrict_to_local_network():
        if not is_local_ip(request.remote_addr):
            logger.warning("Blocked non-local request from %s", request.remote_addr)
            abort(403)

    @app.route("/")
    def index():
        return send_from_directory(str(FRONTEND_DIR), "index.html")

    @app.route("/api/info")
    def api_info():
        return jsonify({
            "ip": state["lan_ip"],
            "port": state["port"],
            "scheme": state["scheme"],
            "url": f"{state['scheme']}://{state['lan_ip']}:{state['port']}",
            "connected_clients": state["active_clients"],
            "emergency_stopped": mouse.is_stopped,
            "paused": mouse.is_paused,
        })

    def _check_rate_limit(client_ip: str) -> Optional[float]:
        now = time.monotonic()
        count, lock_until = failed_attempts.get(client_ip, (0, 0.0))
        if now < lock_until:
            return round(lock_until - now, 1)
        return None

    def _record_failure(client_ip: str) -> None:
        now = time.monotonic()
        count, lock_until = failed_attempts.get(client_ip, (0, 0.0))
        if now >= lock_until and lock_until > 0:
            count = 0
        count += 1
        if count >= 5:
            failed_attempts[client_ip] = (count, now + 30.0)
        else:
            failed_attempts[client_ip] = (count, 0.0)

    def _clear_failures(client_ip: str) -> None:
        failed_attempts.pop(client_ip, None)

    @app.route("/api/pair", methods=["POST"])
    def api_pair():
        client_ip = request.remote_addr or "unknown"
        wait_sec = _check_rate_limit(client_ip)
        if wait_sec is not None:
            return jsonify({"ok": False, "error": f"Too many attempts. Retry in {wait_sec}s"}), 429

        body = request.get_json(silent=True) or {}
        submitted_pin = str(body.get("pin", "")).strip()
        if secrets.compare_digest(submitted_pin, active_pin):
            _clear_failures(client_ip)
            token = secrets.token_urlsafe(24)
            valid_tokens.add(token)
            return jsonify({
                "ok": True,
                "token": token,
                "config": state["config"].to_dict(),
                "presets": PRESETS,
            })

        _record_failure(client_ip)
        return jsonify({"ok": False, "error": "Invalid pairing PIN"}), 401

    @sock.route("/ws")
    def ws_handler(ws):
        client_ip = request.remote_addr or "unknown"
        if not is_local_ip(client_ip):
            ws.close()
            return

        authenticated = False
        state["active_clients"] += 1
        logger.info("WebSocket connected from %s (total: %d)", client_ip, state["active_clients"])

        try:
            while True:
                raw = ws.receive()
                if raw is None:
                    break

                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    ws.send(json.dumps({"type": "error", "message": "Invalid JSON"}))
                    continue

                if not isinstance(msg, dict):
                    continue

                msg_type = msg.get("type")

                if msg_type == "ping":
                    ws.send(json.dumps({"type": "pong", "t": msg.get("t", 0)}))
                    continue

                if msg_type == "auth":
                    wait_sec = _check_rate_limit(client_ip)
                    if wait_sec is not None:
                        ws.send(json.dumps({
                            "type": "auth_error",
                            "message": f"Too many attempts. Retry in {wait_sec}s",
                        }))
                        continue

                    token = str(msg.get("token", ""))
                    submitted_pin = str(msg.get("pin", "")).strip()
                    if token and token in valid_tokens:
                        authenticated = True
                        _clear_failures(client_ip)
                    elif submitted_pin and secrets.compare_digest(submitted_pin, active_pin):
                        authenticated = True
                        _clear_failures(client_ip)
                        token = secrets.token_urlsafe(24)
                        valid_tokens.add(token)
                    else:
                        _record_failure(client_ip)
                        ws.send(json.dumps({"type": "auth_error", "message": "Invalid PIN or token"}))
                        continue

                    ws.send(json.dumps({
                        "type": "auth_ok",
                        "token": token,
                        "config": state["config"].to_dict(),
                        "presets": PRESETS,
                        "emergency_stopped": mouse.is_stopped,
                        "paused": mouse.is_paused,
                    }))
                    continue

                if not authenticated:
                    ws.send(json.dumps({"type": "auth_required"}))
                    continue

                # Authenticated command handling
                if msg_type == "move":
                    dx = msg.get("dx", 0)
                    dy = msg.get("dy", 0)
                    if _is_finite_number(dx) and _is_finite_number(dy):
                        mouse.move_relative(float(dx), float(dy))

                elif msg_type == "click":
                    button = msg.get("button", "left")
                    clicks = msg.get("clicks", 1)
                    if button in ("left", "right", "middle") and clicks in (1, 2):
                        mouse.click(button=button, clicks=clicks)

                elif msg_type == "mouse_down":
                    button = msg.get("button", "left")
                    if button in ("left", "right", "middle"):
                        mouse.mouse_down(button=button)

                elif msg_type == "mouse_up":
                    button = msg.get("button", "left")
                    if button in ("left", "right", "middle"):
                        mouse.mouse_up(button=button)

                elif msg_type == "scroll":
                    dy = msg.get("dy", 0)
                    if _is_finite_number(dy):
                        clamped_dy = max(-30.0, min(30.0, float(dy)))
                        mouse.scroll(clamped_dy)

                elif msg_type == "recenter":
                    pos = mouse.recenter()
                    ws.send(json.dumps({"type": "recentered", "pos": pos}))

                elif msg_type == "pause":
                    paused = bool(msg.get("paused", False))
                    mouse.set_paused(paused)
                    ws.send(json.dumps({"type": "status", "paused": mouse.is_paused, "emergency_stopped": mouse.is_stopped}))

                elif msg_type == "emergency_stop":
                    mouse.emergency_stop()
                    ws.send(json.dumps({"type": "status", "paused": mouse.is_paused, "emergency_stopped": True}))

                elif msg_type == "resume_emergency":
                    mouse.reset_emergency_stop()
                    ws.send(json.dumps({"type": "status", "paused": mouse.is_paused, "emergency_stopped": False}))

                elif msg_type == "get_config":
                    ws.send(json.dumps({
                        "type": "config",
                        "config": state["config"].to_dict(),
                        "presets": PRESETS,
                    }))

                elif msg_type == "set_config":
                    new_cfg = msg.get("config")
                    if isinstance(new_cfg, dict):
                        merged = state["config"].to_dict()
                        merged.update(new_cfg)
                        state["config"] = MotionConfig.from_dict(merged)
                        mouse.set_max_delta(state["config"].max_delta_per_tick)
                        ws.send(json.dumps({"type": "config", "config": state["config"].to_dict()}))

        except Exception as exc:
            logger.debug("WebSocket session ended (%s): %s", client_ip, exc)
        finally:
            state["active_clients"] = max(0, state["active_clients"] - 1)
            logger.info("WebSocket disconnected from %s (total: %d)", client_ip, state["active_clients"])

    return app, state


def main() -> None:
    parser = argparse.ArgumentParser(description="PocketMouse Local Wi-Fi Server")
    parser.add_argument("--port", type=int, default=5000, help="Port to listen on (default: 5000)")
    parser.add_argument("--pin", type=str, default=None, help="4-digit pairing PIN (default: random)")
    parser.add_argument("--http", action="store_true", help="Disable HTTPS and run plain HTTP")
    parser.add_argument("--dry-run", action="store_true", help="Run without moving the real mouse")
    args = parser.parse_args()

    lan_ip = get_local_ipv4()
    ssl_context = None
    scheme = "http"

    if not args.http:
        certs = ensure_self_signed_cert(lan_ip)
        if certs is not None:
            ssl_context = certs
            scheme = "https"

    app, state = create_app(
        pin=args.pin,
        dry_run=args.dry_run,
        lan_ip=lan_ip,
        port=args.port,
        scheme=scheme,
    )

    base_url = f"{scheme}://{lan_ip}:{args.port}"
    pair_url = f"{base_url}/?pin={state['pin']}"

    print("\n" + "=" * 54)
    print("  POCKETMOUSE SERVER READY")
    print("=" * 54)
    print(f"  Local URL   : {base_url}")
    print(f"  Pairing PIN : {state['pin']}")
    print(f"  Protocol    : {scheme.upper()} (Local Wi-Fi only)")
    if scheme == "https":
        print("  Note        : On Android Chrome, tap 'Advanced' ->")
        print("                'Proceed to site' for the local cert.")
    print("-" * 54)
    print("  Scan QR code on your Android phone:")
    print_qr_code(pair_url)
    print("=" * 54 + "\n")

    app.run(
        host="0.0.0.0",
        port=args.port,
        ssl_context=ssl_context,
        threaded=True,
        use_reloader=False,
    )


if __name__ == "__main__":
    main()
