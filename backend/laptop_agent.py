"""PocketMouse Windows Laptop Agent.

Maintains an outgoing authenticated WSS connection to the Render cloud relay,
receives filtered cursor/click/scroll commands, and executes them locally via PyAutoGUI.
Never opens a public port or requires port forwarding.
"""

import argparse
import json
import logging
import os
import secrets
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from simple_websocket import Client, ConnectionClosed

from backend.motion_config import MotionConfig
from backend.mouse_controller import MouseController

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("pocketmouse.agent")

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def to_wss_url(relay_url: str) -> str:
    """Convert https:// or http:// relay base URL to wss://.../ws/laptop."""
    url = relay_url.strip().rstrip("/")
    if url.startswith("https://"):
        url = "wss://" + url[len("https://"):]
    elif url.startswith("http://"):
        url = "ws://" + url[len("http://"):]
    elif not url.startswith(("wss://", "ws://")):
        url = "wss://" + url
    if not url.endswith("/ws/laptop"):
        url = f"{url}/ws/laptop"
    return url


def print_qr_code(url: str) -> None:
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception as exc:
        logger.warning("Could not render QR code: %s", exc)


class LaptopAgent:
    """Persistent outbound WebSocket agent connecting local MouseController to cloud relay."""

    def __init__(
        self,
        relay_url: str,
        agent_secret: str,
        device_id: Optional[str] = None,
        frontend_url: str = "",
        pin: Optional[str] = None,
        dry_run: bool = False,
        heartbeat_interval: float = 20.0,
    ) -> None:
        self.relay_url = relay_url.strip().rstrip("/")
        self.ws_url = to_wss_url(self.relay_url)
        self.agent_secret = agent_secret
        self.device_id = device_id or f"{socket.gethostname()}-{secrets.token_hex(2)}"
        self.frontend_url = frontend_url.strip().rstrip("/")
        self.pin = pin or f"{secrets.randbelow(1000000):06d}"
        self.heartbeat_interval = heartbeat_interval

        self.config = MotionConfig()
        self.mouse = MouseController(max_delta=self.config.max_delta_per_tick, dry_run=dry_run)
        self._stop_event = threading.Event()
        self._ws: Optional[Any] = None

    def stop(self) -> None:
        self._stop_event.set()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass

    def handle_command(self, msg: Dict[str, Any], ws: Any) -> None:
        """Execute a validated command received from the relay locally."""
        msg_type = msg.get("type")

        if msg_type == "move":
            self.mouse.move_relative(float(msg.get("dx", 0)), float(msg.get("dy", 0)))

        elif msg_type == "click":
            self.mouse.click(
                button=str(msg.get("button", "left")),
                clicks=int(msg.get("clicks", 1)),
            )

        elif msg_type == "mouse_down":
            self.mouse.mouse_down(button=str(msg.get("button", "left")))

        elif msg_type == "mouse_up":
            self.mouse.mouse_up(button=str(msg.get("button", "left")))

        elif msg_type == "scroll":
            self.mouse.scroll(float(msg.get("dy", 0)))

        elif msg_type == "recenter":
            pos = self.mouse.recenter()
            ws.send(json.dumps({"type": "recentered", "pos": pos}))

        elif msg_type == "pause":
            self.mouse.set_paused(bool(msg.get("paused", False)))
            ws.send(json.dumps({
                "type": "status",
                "paused": self.mouse.is_paused,
                "emergency_stopped": self.mouse.is_stopped,
            }))

        elif msg_type == "emergency_stop":
            self.mouse.emergency_stop()
            ws.send(json.dumps({
                "type": "status",
                "paused": self.mouse.is_paused,
                "emergency_stopped": True,
            }))

        elif msg_type == "resume_emergency":
            self.mouse.reset_emergency_stop()
            ws.send(json.dumps({
                "type": "status",
                "paused": self.mouse.is_paused,
                "emergency_stopped": False,
            }))

        elif msg_type == "get_config":
            ws.send(json.dumps({"type": "config", "config": self.config.to_dict()}))

        elif msg_type == "set_config" and isinstance(msg.get("config"), dict):
            merged = self.config.to_dict()
            merged.update(msg["config"])
            self.config = MotionConfig.from_dict(merged)
            self.mouse.set_max_delta(self.config.max_delta_per_tick)
            ws.send(json.dumps({"type": "config", "config": self.config.to_dict()}))

    def _print_pairing_banner(self) -> None:
        print("\n" + "=" * 58)
        print("  POCKETMOUSE LAPTOP AGENT CONNECTED")
        print("=" * 58)
        print(f"  Device ID   : {self.device_id}")
        print(f"  Relay       : {self.relay_url}")
        print(f"  Pairing PIN : {self.pin}")
        if self.frontend_url:
            pair_url = f"{self.frontend_url}/?server={self.relay_url}&pin={self.pin}"
            print(f"  Phone URL   : {pair_url}")
            print("-" * 58)
            print("  Scan QR code on Android Chrome:")
            print_qr_code(pair_url)
        print("=" * 58 + "\n")

    def run_forever(self) -> None:
        """Connect to the cloud relay and automatically reconnect on drops or Render sleep."""
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                ssl_ctx = ssl.create_default_context() if self.ws_url.startswith("wss://") else None
                logger.info("Connecting to relay %s ...", self.ws_url)
                ws = Client.connect(self.ws_url, ssl_context=ssl_ctx)
                self._ws = ws

                ws.send(json.dumps({
                    "type": "laptop_auth",
                    "device_id": self.device_id,
                    "device_secret": self.agent_secret,
                    "pin": self.pin,
                    "config": self.config.to_dict(),
                }))

                auth_raw = ws.receive(timeout=15)
                if not auth_raw:
                    raise ConnectionError("No auth response from relay")
                auth_msg = json.loads(auth_raw)
                if auth_msg.get("type") != "auth_ok":
                    raise PermissionError(auth_msg.get("message", "Relay authentication failed"))

                backoff = 1.0
                self._print_pairing_banner()

                # Heartbeat thread
                hb_stop = threading.Event()

                def heartbeat_loop():
                    while not hb_stop.wait(self.heartbeat_interval) and not self._stop_event.is_set():
                        try:
                            ws.send(json.dumps({"type": "ping", "t": time.time()}))
                        except Exception:
                            break

                hb_thread = threading.Thread(target=heartbeat_loop, daemon=True)
                hb_thread.start()

                try:
                    while not self._stop_event.is_set():
                        raw = ws.receive()
                        if raw is None:
                            break
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(msg, dict) and msg.get("type") != "pong":
                            self.handle_command(msg, ws)
                finally:
                    hb_stop.set()
                    try:
                        ws.close()
                    except Exception:
                        pass

            except PermissionError as exc:
                logger.error("Authentication rejected: %s", exc)
                break
            except (ConnectionClosed, ConnectionError, OSError, TimeoutError) as exc:
                if self._stop_event.is_set():
                    break
                logger.warning("Relay connection lost (%s). Reconnecting in %.1fs...", exc, backoff)
                self._stop_event.wait(backoff)
                backoff = min(15.0, backoff * 1.6)
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                logger.warning("Unexpected error (%s). Reconnecting in %.1fs...", exc, backoff)
                self._stop_event.wait(backoff)
                backoff = min(15.0, backoff * 1.6)


def main() -> None:
    load_env_file(BASE_DIR / ".env")

    parser = argparse.ArgumentParser(description="PocketMouse Windows Laptop Agent")
    parser.add_argument("--relay", default=os.environ.get("POCKETMOUSE_RELAY_URL", ""), help="Render relay URL (https://...)")
    parser.add_argument("--frontend", default=os.environ.get("POCKETMOUSE_FRONTEND_URL", ""), help="Vercel frontend URL (https://...)")
    parser.add_argument("--secret", default=os.environ.get("POCKETMOUSE_AGENT_SECRET", ""), help="Device auth secret")
    parser.add_argument("--device-id", default=os.environ.get("POCKETMOUSE_DEVICE_ID", ""), help="Unique laptop device ID")
    parser.add_argument("--pin", default=None, help="Optional 4 or 6-digit pairing PIN")
    parser.add_argument("--dry-run", action="store_true", help="Do not move the real mouse")
    args = parser.parse_args()

    if not args.relay:
        raise SystemExit("Error: --relay or POCKETMOUSE_RELAY_URL is required.")
    if not args.secret:
        raise SystemExit("Error: --secret or POCKETMOUSE_AGENT_SECRET is required.")

    agent = LaptopAgent(
        relay_url=args.relay,
        agent_secret=args.secret,
        device_id=args.device_id or None,
        frontend_url=args.frontend,
        pin=args.pin,
        dry_run=args.dry_run,
    )

    try:
        agent.run_forever()
    except KeyboardInterrupt:
        logger.info("Stopping Laptop Agent...")
        agent.stop()


if __name__ == "__main__":
    main()
