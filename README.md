# PocketMouse

**Wireless Touchpad & Hybrid Pocket Air Mouse** for controlling a Windows laptop from an Android smartphone over local Wi-Fi — with no cloud servers or external internet required.

## Features

- **Hybrid Pocket Mode**: Keep your phone in your front trouser pocket (left or right). Intentional body rotation controls horizontal cursor movement; intentional forward/backward tilt controls vertical movement.
- **Walking Gait Suppression**: Detects periodic walking acceleration (1.2–2.8 Hz) and suppresses leg-swing jitter while preserving intentional turns.
- **Gravity-Aligned Calibration**: Automatically aligns the yaw axis to gravity so pocket angle/orientation does not matter.
- **Touchpad Mode**: 1-finger cursor movement, tap-to-click, 2-finger vertical scroll, 2-finger tap right-click, and dedicated Left/Right click buttons.
- **Local Security**: Private-LAN-only IP filtering, 4-digit PIN pairing with rate limiting, WebSocket session tokens, and an instant **Emergency Stop** button.
- **HTTPS Ready**: Auto-generates a local self-signed TLS certificate for your laptop's LAN IP so Android Chrome grants full `DeviceMotion` and `Screen Wake Lock` access.

---

## Project Structure

```text
PocketMouse/
├── backend/
│   ├── server.py            # Flask + WebSocket server, HTTPS cert gen, QR & PIN auth
│   ├── mouse_controller.py  # Thread-safe PyAutoGUI controller with sub-pixel accumulation
│   ├── motion_config.py     # Tunable motion parameters & presets
│   └── requirements.txt
├── frontend/
│   ├── index.html           # Minimalist dark UI
│   ├── style.css            # Apple Trackpad-inspired dark theme
│   ├── app.js               # WebSocket client, pairing, Wake Lock, sensor loop
│   ├── motion_engine.js     # Sensor fusion, calibration, gait detector, drift correction
│   └── touchpad.js          # Multi-touch trackpad & gesture handler
├── scripts/
│   └── start_server.bat     # Windows launcher
├── tests/
│   ├── test_mouse_controller.py
│   ├── test_server.py
│   └── test_motion_engine.js
└── README.md
```

---

## Quick Start — Option A: Free Internet Deployment (Render + Vercel)

Use PocketMouse across **any network** (e.g., phone on 5G, laptop on home/office Wi-Fi) without port forwarding:

### 1. Deploy Backend Relay on Render (Free, Native Python)
1. Push this repository to GitHub.
2. In Render, click **New + → Blueprint** and select your repository (uses [render.yaml](render.yaml)), **or** create a **Web Service** manually:
   - **Runtime**: `Python 3` (Native, no Docker)
   - **Plan**: `Free`
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `gunicorn --worker-class gthread --workers 1 --threads 64 --timeout 0 --bind 0.0.0.0:$PORT backend.relay_server:app`
   - **Health Check Path**: `/health`
3. Copy your Render URL (e.g. `https://pocketmouse-relay.onrender.com`) and your `POCKETMOUSE_AGENT_SECRET` from Render's **Environment** tab.

### 2. Deploy Frontend on Vercel Hobby (Free)
1. In Vercel, import the same GitHub repository (uses root [vercel.json](vercel.json)).
2. Under **Build & Deployment → Root Directory**, leave it as the **repository root** (`.`, **not** `frontend`)—`vercel.json` already sets `outputDirectory: "frontend"` and runs `node scripts/build_vercel.mjs` from the root.
3. Under **Environment Variables**, add:
   - `POCKETMOUSE_RELAY_URL` = `https://pocketmouse-relay.onrender.com` (your Render URL)
4. Deploy. Copy your Vercel URL (e.g. `https://pocketmouse.vercel.app`).

### 3. Run the Windows Laptop Agent
1. Copy `.env.example` to `.env` in the `PocketMouse/` folder and fill in:
   - `POCKETMOUSE_RELAY_URL=https://pocketmouse-relay.onrender.com`
   - `POCKETMOUSE_FRONTEND_URL=https://pocketmouse.vercel.app`
   - `POCKETMOUSE_AGENT_SECRET=<same secret as Render>`
2. Double-click `scripts\start_laptop_agent.bat` (or run `python -m backend.laptop_agent`).
3. Scan the terminal QR code on Android Chrome. The phone connects over `HTTPS`/`WSS` and routes filtered cursor commands through Render to your local Windows laptop.

> **Render Free-Tier Sleep & Recovery**: Render's free tier spins down after ~15 minutes of inactivity. When it wakes or restarts, both the Laptop Agent and Phone automatically reconnect with exponential backoff and restore device status.

---

## Quick Start — Option B: Local Wi-Fi Only (No Internet)

1. Connect both your **Windows laptop** and **Android phone** to the same Wi-Fi network.
2. Double-click `scripts\start_server.bat` (or run from PowerShell/CMD):
   ```powershell
   python -m backend.server
   ```
3. The terminal prints your **Local URL** (e.g. `https://192.168.1.100:5000`), a **4-digit PIN**, and an **ASCII QR code**.
4. If Windows Defender Firewall prompts for Python, allow access on **Private networks**.

---

## Android Chrome Setup & HTTPS

Modern Android Chrome blocks `DeviceMotionEvent` (gyroscope + accelerometer) on plain `http://` LAN addresses because they are not **Secure Contexts**.

### Recommended: Default HTTPS Mode
1. Scan the terminal QR code with your Android camera (or type `https://<LAPTOP-IP>:5000` in Chrome).
2. Chrome will show *"Your connection is not private"* because the certificate is locally self-signed on your laptop.
3. Tap **Advanced** → **Proceed to \<IP\> (unsafe)**.
4. If the QR code included `?pin=XXXX`, pairing completes automatically; otherwise enter the 4-digit PIN.

### Alternative: Plain HTTP Mode
If you prefer plain HTTP (`python -m backend.server --http`), enable the Chrome flag on your phone:
1. Open `chrome://flags/#unsafely-treat-insecure-origin-as-secure`
2. Add `http://<LAPTOP-IP>:5000` and set to **Enabled**, then relaunch Chrome.

### Background Execution & Screen Lock Limitations
Android Chrome throttles or suspends `devicemotion` sensor events when the screen is locked or the browser tab is in the background. PocketMouse uses the **Screen Wake Lock API** (`navigator.wakeLock`) to keep the screen awake while Pocket Mode is active:
- Keep the PocketMouse tab open in the foreground and do **not** press the phone's power/lock button before placing it in your pocket.
- Enable **Fullscreen** (`⛶`) to minimize accidental touches inside your pocket.
- *(Least-intrusive future enhancement if background/screen-off operation is ever required)*: Wrap the same web UI in a minimal Android Trusted Web Activity / Foreground Service shell (`SensorManager` -> local WebSocket), without changing the Python backend.

---

## Motion Sensitivity & Presets

Configured in `backend/motion_config.py` and adjustable live from the phone UI:

| Preset | Pocket Sens | Yaw Dead-Zone | Pitch Suppression (Walking) | Best For |
| :--- | :---: | :---: | :---: | :--- |
| `balanced` | `1.0x` | `4.5°/s` | `0.25x` | Everyday standing & walking |
| `walking_stable` | `0.9x` | `6.0°/s` | `0.15x` | Brisk walking with minimal jitter |
| `precision` | `0.75x` | `3.5°/s` | `0.25x` | Small UI targets & fine pointing |
| `fast` | `1.5x` | `4.0°/s` | `0.25x` | Large multi-monitor setups |

---

## Testing

### Automated Tests
Run backend unit & integration tests:
```powershell
python -m pytest -v
```
Run motion engine signal-processing tests (if Node.js is installed):
```powershell
node tests/test_motion_engine.js
```

### Physical Scenario Checklist
1. **Standing calibration**: Put phone in front pocket (left or right), stand naturally, tap **CALIBRATE**.
2. **Normal walking**: Walk across the room — verify `Gait Filter` switches to `Walking (filtered)` and cursor remains steady without vertical bounce.
3. **Turning while walking**: Turn 45°–90° left/right while walking — verify cursor moves smoothly left/right.
4. **Intentional tilt**: Lean/tilt phone forward/backward — verify vertical cursor movement.
5. **Emergency stop**: Tap **STOP** — verify cursor halts immediately until **Resume** is tapped.
6. **Wi-Fi drop**: Toggle phone Wi-Fi off/on — verify automatic reconnection.

---

## Troubleshooting

- **Sensors Unavailable / "HTTPS Required"**: Ensure you accessed `https://` (not `http://`), accepted the local cert warning, and Chrome has *Motion sensors* allowed under **Site settings**.
- **Cannot connect from phone**: Confirm both devices are on the same Wi-Fi (not Guest isolation) and Windows Firewall allows Python on port `5000` (Private network).
- **Cursor drifts slowly when standing still**: Tap **CALIBRATE** while standing still for 1 second so the gyro bias estimator locks in.
