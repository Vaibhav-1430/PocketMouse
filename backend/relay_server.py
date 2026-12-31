"""PocketMouse Cloud Relay Server for Render (native Python + Flask + Flask-Sock).

Routes authenticated WebSocket commands between a paired smartphone (Vercel/HTTPS)
and a Windows laptop agent (outbound WSS), without exposing the laptop publicly.
"""

import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import threading
import time
from typing import Any, Dict, Optional, Set, Tuple

from flask import Flask, jsonify, request
from flask_sock import Sock

from backend.motion_config import MotionConfig, PRESETS

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("pocketmouse.relay")


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


EXPLICIT_ALLOWED_ORIGINS = (
    "https://pocketmouse-plk5.vercel.app",
    "https://*.vercel.app",
    "http://localhost:3000",
    "http://127.0.0.1:5000",
)


def _allowed_origin(origin: Optional[str], allowed_csv: str) -> Optional[str]:
    if not origin:
        return None
    normalized_origin = origin.strip().rstrip("/").lower()
    allowed = [item.strip().rstrip("/").lower() for item in allowed_csv.split(",") if item.strip()]
    for pattern in allowed:
        if pattern == "*":
            # Never emit wildcard origins
            continue
        if pattern == normalized_origin:
            return origin.strip().rstrip("/")
        if pattern.startswith("https://*.") and normalized_origin.startswith("https://"):
            suffix = pattern[len("https://*"):]  # e.g. ".vercel.app"
            host = normalized_origin[len("https://"):].split("/", 1)[0]
            if host.endswith(suffix) and len(host) > len(suffix):
                return origin.strip().rstrip("/")
    return None


class RelayState:
    """Thread-safe in-memory session, pairing, and rate-limit state."""

    def __init__(
        self,
        agent_secret: str,
        token_secret: str,
        pin_ttl_seconds: int = 300,
        token_ttl_seconds: int = 3600,
    ) -> None:
        self.lock = threading.Lock()
        self.start_time = time.monotonic()
        self.agent_secret = agent_secret
        self.token_secret = token_secret
        self.pin_ttl_seconds = pin_ttl_seconds
        self.token_ttl_seconds = token_ttl_seconds

        # device_id -> dict(ws, pin, pin_expires_at, last_seen, config, paused, emergency_stopped)
        self.laptops: Dict[str, Dict[str, Any]] = {}
        # pin -> device_id
        self.pin_index: Dict[str, str] = {}
        # token -> dict(device_id, expires_at, phone_ws)
        self.tokens: Dict[str, Dict[str, Any]] = {}
        # ip -> (fail_count, lock_until)
        self.auth_failures: Dict[str, Tuple[int, float]] = {}

    def verify_agent_secret(self, provided: str) -> bool:
        if not self.agent_secret:
            return False
        return secrets.compare_digest(str(provided), self.agent_secret)

    def register_laptop(
        self,
        device_id: str,
        ws: Any,
        pin: str,
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.monotonic()
        with self.lock:
            # Remove any old PIN pointing to this device
            old = self.laptops.get(device_id)
            if old and old.get("pin") in self.pin_index:
                if self.pin_index[old["pin"]] == device_id:
                    del self.pin_index[old["pin"]]

            self.laptops[device_id] = {
                "ws": ws,
                "pin": pin,
                "pin_expires_at": now + self.pin_ttl_seconds,
                "last_seen": now,
                "online": True,
                "config": config or MotionConfig().to_dict(),
                "paused": False,
                "emergency_stopped": False,
            }
            self.pin_index[pin] = device_id

    def mark_laptop_offline(self, device_id: str, ws: Any) -> None:
        with self.lock:
            entry = self.laptops.get(device_id)
            if entry and entry.get("ws") is ws:
                entry["online"] = False
                entry["ws"] = None

    def get_laptop_ws(self, device_id: str) -> Optional[Any]:
        with self.lock:
            entry = self.laptops.get(device_id)
            if entry and entry.get("online"):
                return entry.get("ws")
            return None

    def check_rate_limit(self, client_ip: str) -> Optional[float]:
        now = time.monotonic()
        with self.lock:
            count, lock_until = self.auth_failures.get(client_ip, (0, 0.0))
            if now < lock_until:
                return round(lock_until - now, 1)
            return None

    def record_auth_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self.lock:
            count, lock_until = self.auth_failures.get(client_ip, (0, 0.0))
            if now >= lock_until and lock_until > 0:
                count = 0
            count += 1
            if count >= 5:
                self.auth_failures[client_ip] = (count, now + 30.0)
            else:
                self.auth_failures[client_ip] = (count, 0.0)

    def clear_auth_failures(self, client_ip: str) -> None:
        with self.lock:
            self.auth_failures.pop(client_ip, None)

    def pair_with_pin(self, pin: str) -> Optional[Tuple[str, str, int, Dict[str, Any]]]:
        """Validate expiring PIN and issue a short-lived phone auth token."""
        now = time.monotonic()
        with self.lock:
            device_id = self.pin_index.get(pin)
            if not device_id:
                return None
            laptop = self.laptops.get(device_id)
            if not laptop or not laptop.get("online"):
                return None
            if now > laptop.get("pin_expires_at", 0.0):
                return None

            raw_id = secrets.token_urlsafe(24)
            sig = hmac.new(
                self.token_secret.encode("utf-8"),
                f"{raw_id}:{device_id}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:16]
            token = f"{raw_id}.{sig}"
            expires_at = now + self.token_ttl_seconds
            self.tokens[token] = {
                "device_id": device_id,
                "expires_at": expires_at,
                "phone_ws": None,
            }
            return (token, device_id, self.token_ttl_seconds, dict(laptop))

    def validate_token(self, token: str) -> Optional[str]:
        """Return device_id if token is valid and unexpired, else None."""
        now = time.monotonic()
        with self.lock:
            info = self.tokens.get(token)
            if not info:
                return None
            if now > info["expires_at"]:
                del self.tokens[token]
                return None
            return info["device_id"]

    def attach_phone_ws(self, token: str, phone_ws: Any) -> None:
        with self.lock:
            if token in self.tokens:
                self.tokens[token]["phone_ws"] = phone_ws

    def detach_phone_ws(self, token: str, phone_ws: Any) -> None:
        with self.lock:
            info = self.tokens.get(token)
            if info and info.get("phone_ws") is phone_ws:
                info["phone_ws"] = None

    def revoke_device_tokens(self, device_id: str) -> None:
        with self.lock:
            to_del = [t for t, info in self.tokens.items() if info["device_id"] == device_id]
            for t in to_del:
                del self.tokens[t]

    def get_phones_for_device(self, device_id: str) -> Set[Any]:
        now = time.monotonic()
        with self.lock:
            return {
                info["phone_ws"]
                for info in self.tokens.values()
                if info["device_id"] == device_id and info.get("phone_ws") is not None and now <= info["expires_at"]
            }


def create_relay_app(
    agent_secret: Optional[str] = None,
    token_secret: Optional[str] = None,
    allowed_origins: Optional[str] = None,
    pin_ttl_seconds: Optional[int] = None,
    token_ttl_seconds: Optional[int] = None,
) -> Tuple[Flask, RelayState]:
    """Create the Flask + Flask-Sock cloud relay application."""
    app = Flask(__name__)
    sock = Sock(app)

    resolved_agent_secret = agent_secret if agent_secret is not None else os.environ.get("POCKETMOUSE_AGENT_SECRET", "dev-agent-secret")
    resolved_token_secret = token_secret if token_secret is not None else os.environ.get("POCKETMOUSE_TOKEN_SECRET", secrets.token_hex(32))
    resolved_origins = allowed_origins if allowed_origins is not None else os.environ.get(
        "CORS_ALLOWED_ORIGINS",
        ",".join(EXPLICIT_ALLOWED_ORIGINS),
    )
    resolved_pin_ttl = pin_ttl_seconds or int(os.environ.get("PIN_TTL_SECONDS", "300"))
    resolved_token_ttl = token_ttl_seconds or int(os.environ.get("TOKEN_TTL_SECONDS", "3600"))

    state = RelayState(
        agent_secret=resolved_agent_secret,
        token_secret=resolved_token_secret,
        pin_ttl_seconds=resolved_pin_ttl,
        token_ttl_seconds=resolved_token_ttl,
    )

    def _apply_cors_headers(response):
        origin = request.headers.get("Origin")
        matched = _allowed_origin(origin, resolved_origins)
        if matched:
            response.headers["Access-Control-Allow-Origin"] = matched
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            response.headers["Access-Control-Max-Age"] = "86400"
        return response

    @app.before_request
    def handle_preflight():
        if request.path in ("/ws/phone", "/ws/laptop"):
            logger.info(
                "WS handshake request path=%s method=%s upgrade=%s connection=%s origin=%s proto=%s has_token=%s",
                request.path,
                request.method,
                request.headers.get("Upgrade", "<none>"),
                request.headers.get("Connection", "<none>"),
                request.headers.get("Origin", "<none>"),
                request.headers.get("X-Forwarded-Proto", request.scheme),
                bool(request.args.get("token")),
            )
        if request.method == "OPTIONS" and request.path in ("/api/pair", "/api/status", "/health"):
            return _apply_cors_headers(app.make_response(("", 204)))
        return None

    @app.after_request
    def add_cors_headers(response):
        return _apply_cors_headers(response)

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc):
        logger.exception("Unhandled server error on %s: %s", request.path, exc)
        resp = jsonify({"ok": False, "error": "Internal server error"})
        resp.status_code = 500
        return _apply_cors_headers(resp)

    @app.route("/health")
    def health():
        with state.lock:
            online_count = sum(1 for d in state.laptops.values() if d.get("online"))
        return jsonify({
            "status": "ok",
            "service": "pocketmouse-relay",
            "laptops_online": online_count,
            "uptime_s": round(time.monotonic() - state.start_time, 1),
        })

    @app.route("/api/status")
    def api_status():
        device_id = request.args.get("device_id", "").strip()
        if not device_id:
            return jsonify({"ok": False, "error": "device_id required"}), 400
        with state.lock:
            laptop = state.laptops.get(device_id)
            online = bool(laptop and laptop.get("online"))
        return jsonify({"ok": True, "device_id": device_id, "online": online})

    @app.route("/api/pair", methods=["POST", "OPTIONS"])
    def api_pair():
        if request.method == "OPTIONS":
            return ("", 204)

        client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown").split(",")[0].strip()
        wait_sec = state.check_rate_limit(client_ip)
        if wait_sec is not None:
            return jsonify({"ok": False, "error": f"Too many attempts. Retry in {wait_sec}s"}), 429

        body = request.get_json(silent=True) or {}
        pin = str(body.get("pin", "")).strip()
        paired = state.pair_with_pin(pin)
        if not paired:
            state.record_auth_failure(client_ip)
            logger.warning("HTTP pair rejected for ip=%s (invalid, expired, or laptop offline)", client_ip)
            return jsonify({"ok": False, "error": "Invalid, expired, or offline pairing PIN"}), 401

        state.clear_auth_failures(client_ip)
        token, device_id, ttl, laptop_info = paired
        logger.info("HTTP pair succeeded for ip=%s device=%s laptop_online=%s", client_ip, device_id, laptop_info["online"])
        return jsonify({
            "ok": True,
            "token": token,
            "device_id": device_id,
            "expires_in": ttl,
            "online": laptop_info["online"],
            "config": laptop_info["config"],
            "presets": PRESETS,
        })

    def _notify_phones(device_id: str, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload)
        for pws in state.get_phones_for_device(device_id):
            try:
                pws.send(raw)
            except Exception:
                pass

    @sock.route("/ws/laptop")
    def ws_laptop(ws):
        device_id: Optional[str] = None
        try:
            while True:
                raw = ws.receive()
                if raw is None:
                    break
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue

                msg_type = msg.get("type")

                if msg_type == "laptop_auth":
                    dev_id = str(msg.get("device_id", "")).strip()
                    secret = str(msg.get("device_secret", ""))
                    pin = str(msg.get("pin", "")).strip()
                    if not dev_id or not pin.isdigit() or len(pin) not in (4, 6):
                        ws.send(json.dumps({"type": "auth_error", "message": "Invalid device_id or PIN format"}))
                        break
                    if not state.verify_agent_secret(secret):
                        ws.send(json.dumps({"type": "auth_error", "message": "Invalid device credentials"}))
                        break

                    device_id = dev_id
                    cfg = msg.get("config") if isinstance(msg.get("config"), dict) else None
                    state.register_laptop(device_id, ws, pin, cfg)
                    ws.send(json.dumps({
                        "type": "auth_ok",
                        "device_id": device_id,
                        "pin_ttl": state.pin_ttl_seconds,
                    }))
                    _notify_phones(device_id, {"type": "device_status", "online": True})
                    logger.info("Laptop agent authenticated: %s", device_id)
                    continue

                if not device_id:
                    ws.send(json.dumps({"type": "auth_required"}))
                    continue

                with state.lock:
                    if device_id in state.laptops:
                        state.laptops[device_id]["last_seen"] = time.monotonic()

                if msg_type == "ping":
                    ws.send(json.dumps({"type": "pong", "t": msg.get("t", 0)}))
                elif msg_type in ("status", "recentered", "config"):
                    if msg_type == "status":
                        with state.lock:
                            if device_id in state.laptops:
                                state.laptops[device_id]["paused"] = bool(msg.get("paused", False))
                                state.laptops[device_id]["emergency_stopped"] = bool(msg.get("emergency_stopped", False))
                    _notify_phones(device_id, msg)

        except Exception as exc:
            logger.debug("Laptop WS ended (%s): %s", device_id, exc)
        finally:
            if device_id:
                state.mark_laptop_offline(device_id, ws)
                _notify_phones(device_id, {"type": "device_status", "online": False})
                logger.info("Laptop agent disconnected: %s", device_id)

    @sock.route("/ws/phone")
    def ws_phone(ws):
        client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown").split(",")[0].strip()
        origin = request.headers.get("Origin", "<none>")
        logger.info(
            "Phone WS handler entered: ip=%s origin=%s mode=%s connected=%s has_token_query=%s",
            client_ip,
            origin,
            getattr(ws, "mode", "unknown"),
            getattr(ws, "connected", None),
            bool(request.args.get("token")),
        )

        device_id: Optional[str] = None
        active_token: Optional[str] = None
        msg_window_start = time.monotonic()
        msg_count = 0

        try:
            # Optional token in query string (?token=...) for immediate post-pair auth
            query_token = request.args.get("token", "").strip()
            if query_token:
                dev_id = state.validate_token(query_token)
                logger.info("Phone WS query token lookup: ip=%s matched_device=%s", client_ip, dev_id or "<none>")
                if dev_id:
                    device_id = dev_id
                    active_token = query_token
                    state.attach_phone_ws(active_token, ws)
                    with state.lock:
                        laptop = state.laptops.get(device_id, {})
                        online = bool(laptop.get("online", False))
                        cfg = laptop.get("config", MotionConfig().to_dict())
                        paused = bool(laptop.get("paused", False))
                        estop = bool(laptop.get("emergency_stopped", False))
                    ws.send(json.dumps({
                        "type": "auth_ok",
                        "token": active_token,
                        "device_id": device_id,
                        "online": online,
                        "config": cfg,
                        "presets": PRESETS,
                        "paused": paused,
                        "emergency_stopped": estop,
                    }))
                    logger.info("Phone WS authenticated via query token for device=%s laptop_online=%s", device_id, online)
                else:
                    logger.warning("Phone WS rejected expired/invalid query token from %s", client_ip)
                    ws.send(json.dumps({"type": "auth_error", "message": "Session token expired or invalid"}))

            logger.info("Phone WS entering receive loop: ip=%s device=%s", client_ip, device_id or "<unauthenticated>")
            while True:
                raw = ws.receive()
                if raw is None:
                    break

                # Per-connection message rate limiting (max 150 msgs/sec)
                now = time.monotonic()
                if now - msg_window_start >= 1.0:
                    msg_window_start = now
                    msg_count = 0
                msg_count += 1
                if msg_count > 150:
                    continue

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
                    wait_sec = state.check_rate_limit(client_ip)
                    if wait_sec is not None:
                        ws.send(json.dumps({"type": "auth_error", "message": f"Too many attempts. Retry in {wait_sec}s"}))
                        continue

                    token = str(msg.get("token", "")).strip()
                    pin = str(msg.get("pin", "")).strip()

                    if token:
                        dev_id = state.validate_token(token)
                        if dev_id:
                            device_id = dev_id
                            active_token = token
                    elif pin:
                        paired = state.pair_with_pin(pin)
                        if paired:
                            token, device_id, _, _ = paired
                            active_token = token

                    if not device_id or not active_token:
                        state.record_auth_failure(client_ip)
                        logger.warning("Phone WS auth failed from %s", client_ip)
                        ws.send(json.dumps({"type": "auth_error", "message": "Invalid or expired PIN/token"}))
                        continue

                    state.clear_auth_failures(client_ip)
                    state.attach_phone_ws(active_token, ws)
                    with state.lock:
                        laptop = state.laptops.get(device_id, {})
                        online = bool(laptop.get("online", False))
                        cfg = laptop.get("config", MotionConfig().to_dict())
                        paused = bool(laptop.get("paused", False))
                        estop = bool(laptop.get("emergency_stopped", False))

                    ws.send(json.dumps({
                        "type": "auth_ok",
                        "token": active_token,
                        "device_id": device_id,
                        "online": online,
                        "config": cfg,
                        "presets": PRESETS,
                        "paused": paused,
                        "emergency_stopped": estop,
                    }))
                    continue

                if not device_id or not active_token:
                    ws.send(json.dumps({"type": "auth_required"}))
                    continue

                # Re-check token expiration
                if state.validate_token(active_token) != device_id:
                    ws.send(json.dumps({"type": "auth_error", "message": "Session expired"}))
                    break

                # Validate and forward allowed commands to the paired laptop
                forwarded = _validate_forward_command(msg)
                if forwarded is None:
                    continue

                laptop_ws = state.get_laptop_ws(device_id)
                if not laptop_ws:
                    ws.send(json.dumps({"type": "device_status", "online": False}))
                    continue

                try:
                    laptop_ws.send(json.dumps(forwarded))
                except Exception:
                    state.mark_laptop_offline(device_id, laptop_ws)
                    ws.send(json.dumps({"type": "device_status", "online": False}))

        except Exception as exc:
            logger.info("Phone WS ended (%s, device=%s): %s", client_ip, device_id, exc)
        finally:
            if active_token:
                state.detach_phone_ws(active_token, ws)
            logger.info("Phone WS closed (%s, device=%s)", client_ip, device_id)

    return app, state


def _validate_forward_command(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Strict allowlist & bounds validation for phone-to-laptop commands."""
    msg_type = msg.get("type")

    if msg_type == "move":
        dx, dy = msg.get("dx"), msg.get("dy")
        if _is_finite_number(dx) and _is_finite_number(dy):
            return {
                "type": "move",
                "dx": max(-100.0, min(100.0, float(dx))),
                "dy": max(-100.0, min(100.0, float(dy))),
            }
        return None

    if msg_type == "click":
        button = msg.get("button", "left")
        clicks = msg.get("clicks", 1)
        if button in ("left", "right", "middle") and clicks in (1, 2):
            return {"type": "click", "button": button, "clicks": clicks}
        return None

    if msg_type in ("mouse_down", "mouse_up"):
        button = msg.get("button", "left")
        if button in ("left", "right", "middle"):
            return {"type": msg_type, "button": button}
        return None

    if msg_type == "scroll":
        dy = msg.get("dy")
        if _is_finite_number(dy):
            return {"type": "scroll", "dy": max(-30.0, min(30.0, float(dy)))}
        return None

    if msg_type in ("recenter", "emergency_stop", "resume_emergency", "get_config"):
        return {"type": msg_type}

    if msg_type == "pause":
        return {"type": "pause", "paused": bool(msg.get("paused", False))}

    if msg_type == "set_config" and isinstance(msg.get("config"), dict):
        sanitized = MotionConfig.from_dict(msg["config"]).to_dict()
        return {"type": "set_config", "config": sanitized}

    return None


app, _relay_state = create_relay_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
