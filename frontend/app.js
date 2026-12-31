/**
 * PocketMouse Frontend Application
 * Manages WebSocket connection, PIN pairing, Wake Lock, Fullscreen,
 * Pocket Mode sensor loop, and Touchpad Mode.
 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  // UI Elements
  const connPill = $("connPill");
  const connText = $("connText");
  const latencyBadge = $("latencyBadge");
  const fullscreenBtn = $("fullscreenBtn");
  const estopBtn = $("estopBtn");

  const pairView = $("pairView");
  const mainView = $("mainView");
  const hostLabel = $("hostLabel");
  const pairForm = $("pairForm");
  const relayInput = $("relayInput");
  const pinInput = $("pinInput");
  const pairError = $("pairError");

  const tabTouchpad = $("tabTouchpad");
  const tabPocket = $("tabPocket");
  const pocketPanel = $("pocketPanel");
  const touchpadPanel = $("touchpadPanel");

  const estopBanner = $("estopBanner");
  const resumeEstopBtn = $("resumeEstopBtn");

  const motionStatusText = $("motionStatusText");
  const laptopStatusText = $("laptopStatusText");
  const sensorStatusText = $("sensorStatusText");
  const gaitStatusText = $("gaitStatusText");
  const wakeStatusText = $("wakeStatusText");
  const sensorAlert = $("sensorAlert");
  const sensorAlertMsg = $("sensorAlertMsg");
  const enableSensorsBtn = $("enableSensorsBtn");

  const pocketSensSlider = $("pocketSensSlider");
  const pocketSensVal = $("pocketSensVal");
  const presetSelect = $("presetSelect");
  const calibrateBtn = $("calibrateBtn");
  const recenterBtn = $("recenterBtn");
  const pauseBtn = $("pauseBtn");
  const pocketLeftClick = $("pocketLeftClick");
  const pocketRightClick = $("pocketRightClick");

  const trackpadSurface = $("trackpadSurface");
  const tpLeftClick = $("tpLeftClick");
  const tpRightClick = $("tpRightClick");
  const tpSensSlider = $("tpSensSlider");
  const tpSensVal = $("tpSensVal");

  // State
  let ws = null;
  let sessionToken = sessionStorage.getItem("pm_token") || "";
  let currentMode = "pocket"; // 'pocket' | 'touchpad'
  let isAuthenticated = false;
  let isPaused = false;
  let isEmergencyStopped = false;
  let reconnectDelay = 1000;
  let reconnectTimer = null;
  let pingTimer = null;
  let wakeLock = null;
  let presets = {};

  // Sensor state
  const engine = new window.PocketMotionEngine();
  let sensorsListening = false;
  let sensorEventsReceived = 0;
  let hasGyro = false;
  let sensorWatchdog = null;
  let pendingDx = 0;
  let pendingDy = 0;
  let lastSendTime = 0;
  const SEND_INTERVAL_MS = 20; // 50Hz

  // Check URL for QR ?server=...&pin=...
  const urlParams = new URLSearchParams(window.location.search);
  const urlServer = (urlParams.get("server") || "").trim().replace(/\/+$/, "");
  const urlPin = (urlParams.get("pin") || "").trim();

  const buildRelayUrl = (window.POCKETMOUSE_CONFIG && window.POCKETMOUSE_CONFIG.RELAY_URL || "").trim().replace(/\/+$/, "");
  const savedRelayUrl = (localStorage.getItem("pm_relay_url") || "").trim().replace(/\/+$/, "");
  let remoteRelayUrl = urlServer || buildRelayUrl || savedRelayUrl;

  if (urlServer) {
    localStorage.setItem("pm_relay_url", urlServer);
  }
  if (urlPin && /^\d{4,6}$/.test(urlPin)) {
    pinInput.value = urlPin;
  }

  // Show relay URL input when hosted on Vercel or when a remote relay is used without ?server=
  const isVercelHost = window.location.hostname.endsWith(".vercel.app");
  if (isVercelHost && !urlServer) {
    relayInput.classList.remove("hidden");
    relayInput.value = remoteRelayUrl;
  }

  function getWebSocketUrl() {
    if (remoteRelayUrl) {
      let wsBase = remoteRelayUrl;
      if (wsBase.startsWith("https://")) wsBase = "wss://" + wsBase.slice(8);
      else if (wsBase.startsWith("http://")) wsBase = "ws://" + wsBase.slice(7);
      else if (!wsBase.startsWith("wss://") && !wsBase.startsWith("ws://")) wsBase = "wss://" + wsBase;
      const qs = sessionToken ? `?token=${encodeURIComponent(sessionToken)}` : "";
      return `${wsBase}/ws/phone${qs}`;
    }
    const wsScheme = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${wsScheme}//${window.location.host}/ws`;
  }

  hostLabel.textContent = remoteRelayUrl
    ? `Cloud Relay: ${remoteRelayUrl.replace(/^https?:\/\//, "")}`
    : `Local Server: ${window.location.host}`;

  // --- WebSocket & Pairing ---
  function setConnState(state, label) {
    connPill.className = `conn-pill ${state}`;
    connText.textContent = label;
  }

  function sendWS(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  }

  function showPairError(msg) {
    pairError.textContent = msg;
    pairError.classList.remove("hidden");
  }

  async function pairViaHttp(pin) {
    setConnState("reconnecting", "Pairing...");
    pairError.classList.add("hidden");
    try {
      const res = await fetch(`${remoteRelayUrl}/api/pair`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin }),
      });
      let data = {};
      try {
        data = await res.json();
      } catch {
        data = {};
      }
      if (!res.ok || !data.ok) {
        const errMsg = data.error || `Pairing failed (HTTP ${res.status})`;
        setConnState("disconnected", "Pair Failed");
        showPairError(errMsg);
        return false;
      }

      sessionToken = data.token;
      sessionStorage.setItem("pm_token", sessionToken);
      if (data.presets) presets = data.presets;
      if (data.config) applyConfig(data.config);
      connectWS();
      return true;
    } catch (err) {
      setConnState("disconnected", "Relay Unreachable");
      showPairError(`Cannot reach relay (${remoteRelayUrl}). Render may still be waking up—retry in a few seconds.`);
      return false;
    }
  }

  function connectWS() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    if (remoteRelayUrl && !sessionToken) {
      setConnState("disconnected", "Pair Required");
      return;
    }

    const wsUrl = getWebSocketUrl();
    const safeWsUrl = wsUrl.split("?")[0];
    console.info("PocketMouse connecting WebSocket:", safeWsUrl);
    setConnState("reconnecting", remoteRelayUrl ? "Waking relay..." : "Connecting...");

    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
      console.info("PocketMouse WebSocket open:", safeWsUrl);
      reconnectDelay = 1000;
      if (!isAuthenticated) {
        if (sessionToken) {
          sendWS({ type: "auth", token: sessionToken });
        } else if (urlPin && /^\d{4,6}$/.test(urlPin)) {
          sendWS({ type: "auth", pin: urlPin });
        } else {
          setConnState("reconnecting", "Pair Required");
        }
      }
      startPingLoop();
    };

    ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }

      if (msg.type === "pong") {
        const rtt = Math.max(1, Math.round(performance.now() - msg.t));
        latencyBadge.textContent = `${rtt} ms`;
        return;
      }

      if (msg.type === "auth_ok") {
        isAuthenticated = true;
        sessionToken = msg.token;
        sessionStorage.setItem("pm_token", sessionToken);
        const laptopOnline = msg.online !== false;
        laptopStatusText.textContent = laptopOnline ? "Online" : "Offline (waiting...)";
        setConnState(laptopOnline ? "connected" : "reconnecting", laptopOnline ? "Connected" : "Laptop Offline");
        pairError.classList.add("hidden");
        pairView.classList.add("hidden");
        mainView.classList.remove("hidden");

        if (msg.presets) presets = msg.presets;
        if (msg.config) applyConfig(msg.config);
        isPaused = Boolean(msg.paused);
        isEmergencyStopped = Boolean(msg.emergency_stopped);
        updateEstopUI();
        updateModeUI();
        initSensors();
        requestWakeLock();
        return;
      }

      if (msg.type === "device_status") {
        const online = Boolean(msg.online);
        laptopStatusText.textContent = online ? "Online" : "Offline (reconnecting...)";
        setConnState(online ? "connected" : "reconnecting", online ? "Connected" : "Laptop Offline");
        return;
      }

      if (msg.type === "auth_error") {
        isAuthenticated = false;
        sessionToken = "";
        sessionStorage.removeItem("pm_token");
        setConnState("disconnected", "Auth Failed");
        pairView.classList.remove("hidden");
        mainView.classList.add("hidden");
        pairError.textContent = msg.message || "Invalid PIN";
        pairError.classList.remove("hidden");
        return;
      }

      if (msg.type === "auth_required") {
        isAuthenticated = false;
        pairView.classList.remove("hidden");
        mainView.classList.add("hidden");
        return;
      }

      if (msg.type === "status") {
        isPaused = Boolean(msg.paused);
        isEmergencyStopped = Boolean(msg.emergency_stopped);
        engine.paused = isPaused || isEmergencyStopped;
        updateEstopUI();
        updateMotionStatusUI();
        return;
      }

      if (msg.type === "config" && msg.config) {
        applyConfig(msg.config);
      }
    };

    ws.onclose = (event) => {
      stopPingLoop();
      console.warn("PocketMouse WebSocket closed:", { code: event.code, reason: event.reason, wasClean: event.wasClean });
      const wasAuthenticated = isAuthenticated;
      isAuthenticated = false;
      latencyBadge.textContent = "-- ms";
      if (!wasAuthenticated && !sessionToken) {
        setConnState("disconnected", "Disconnected");
        showPairError(`WebSocket closed before pairing (code ${event.code || 1006}).`);
        return;
      }
      setConnState("reconnecting", "Reconnecting...");
      scheduleReconnect();
    };

    ws.onerror = () => {
      console.error("PocketMouse WebSocket error for:", safeWsUrl);
      if (!isAuthenticated) {
        showPairError(`WebSocket connection to ${safeWsUrl} failed. Verify the backend is online.`);
      }
    };
  }

  function scheduleReconnect() {
    if (reconnectTimer) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      reconnectDelay = Math.min(5000, reconnectDelay * 1.5);
      connectWS();
    }, reconnectDelay);
  }

  function startPingLoop() {
    stopPingLoop();
    pingTimer = setInterval(() => {
      sendWS({ type: "ping", t: performance.now() });
    }, 2000);
  }

  function stopPingLoop() {
    if (pingTimer) {
      clearInterval(pingTimer);
      pingTimer = null;
    }
  }

  pairForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!relayInput.classList.contains("hidden")) {
      const enteredRelay = relayInput.value.trim().replace(/\/+$/, "");
      if (enteredRelay) {
        remoteRelayUrl = enteredRelay;
        localStorage.setItem("pm_relay_url", enteredRelay);
        hostLabel.textContent = `Cloud Relay: ${enteredRelay.replace(/^https?:\/\//, "")}`;
      }
    }
    const pin = pinInput.value.trim();
    if (!/^\d{4,6}$/.test(pin)) {
      showPairError("Enter a 4 or 6-digit PIN");
      return;
    }
    pairError.classList.add("hidden");

    if (remoteRelayUrl) {
      await pairViaHttp(pin);
      return;
    }

    if (!ws || ws.readyState !== WebSocket.OPEN) {
      connectWS();
      setTimeout(() => sendWS({ type: "auth", pin }), 400);
    } else {
      sendWS({ type: "auth", pin });
    }
  });

  // --- Config & Mode ---
  function applyConfig(cfg) {
    engine.updateConfig(cfg);
    if (typeof cfg.pocket_sensitivity === "number") {
      pocketSensSlider.value = cfg.pocket_sensitivity;
      pocketSensVal.textContent = `${cfg.pocket_sensitivity.toFixed(2)}x`;
    }
    if (typeof cfg.touchpad_sensitivity === "number") {
      tpSensSlider.value = cfg.touchpad_sensitivity;
      tpSensVal.textContent = `${cfg.touchpad_sensitivity.toFixed(1)}x`;
      touchpad.setSensitivity(cfg.touchpad_sensitivity);
    }
    if (typeof cfg.scroll_sensitivity === "number") {
      touchpad.setScrollSensitivity(cfg.scroll_sensitivity);
    }
  }

  function updateModeUI() {
    const isPocket = currentMode === "pocket";
    tabPocket.classList.toggle("active", isPocket);
    tabTouchpad.classList.toggle("active", !isPocket);
    pocketPanel.classList.toggle("hidden", !isPocket);
    touchpadPanel.classList.toggle("hidden", isPocket);

    engine.active = isPocket && isAuthenticated && !isPaused && !isEmergencyStopped;
    updateMotionStatusUI();
  }

  tabPocket.addEventListener("click", () => {
    currentMode = "pocket";
    updateModeUI();
    requestWakeLock();
  });

  tabTouchpad.addEventListener("click", () => {
    currentMode = "touchpad";
    updateModeUI();
  });

  function updateEstopUI() {
    estopBanner.classList.toggle("hidden", !isEmergencyStopped);
    pauseBtn.textContent = isPaused ? "RESUME" : "PAUSE";
    engine.active = currentMode === "pocket" && isAuthenticated && !isPaused && !isEmergencyStopped;
    updateMotionStatusUI();
  }

  function updateMotionStatusUI() {
    if (isEmergencyStopped) {
      motionStatusText.textContent = "STOPPED";
      motionStatusText.className = "value status-err";
    } else if (!hasGyro && sensorEventsReceived > 0) {
      motionStatusText.textContent = "UNAVAILABLE";
      motionStatusText.className = "value status-err";
    } else if (isPaused) {
      motionStatusText.textContent = "PAUSED";
      motionStatusText.className = "value status-paused";
    } else if (currentMode === "pocket" && sensorsListening && hasGyro) {
      motionStatusText.textContent = "ON";
      motionStatusText.className = "value status-on";
    } else {
      motionStatusText.textContent = "OFF";
      motionStatusText.className = "value status-off";
    }
  }

  // --- Controls ---
  estopBtn.addEventListener("click", () => {
    isEmergencyStopped = true;
    engine.paused = true;
    sendWS({ type: "emergency_stop" });
    updateEstopUI();
    if (navigator.vibrate) navigator.vibrate([40, 30, 40]);
  });

  resumeEstopBtn.addEventListener("click", () => {
    isEmergencyStopped = false;
    engine.paused = isPaused;
    sendWS({ type: "resume_emergency" });
    updateEstopUI();
  });

  calibrateBtn.addEventListener("click", () => {
    engine.calibrate();
    if (navigator.vibrate) navigator.vibrate(25);
    calibrateBtn.textContent = "CALIBRATED";
    setTimeout(() => {
      calibrateBtn.textContent = "CALIBRATE";
    }, 900);
  });

  recenterBtn.addEventListener("click", () => {
    sendWS({ type: "recenter" });
    if (navigator.vibrate) navigator.vibrate(15);
  });

  pauseBtn.addEventListener("click", () => {
    isPaused = !isPaused;
    engine.paused = isPaused;
    sendWS({ type: "pause", paused: isPaused });
    updateEstopUI();
  });

  pocketLeftClick.addEventListener("click", () => sendWS({ type: "click", button: "left", clicks: 1 }));
  pocketRightClick.addEventListener("click", () => sendWS({ type: "click", button: "right", clicks: 1 }));
  tpLeftClick.addEventListener("click", () => sendWS({ type: "click", button: "left", clicks: 1 }));
  tpRightClick.addEventListener("click", () => sendWS({ type: "click", button: "right", clicks: 1 }));

  pocketSensSlider.addEventListener("input", () => {
    const val = parseFloat(pocketSensSlider.value);
    pocketSensVal.textContent = `${val.toFixed(2)}x`;
    engine.updateConfig({ pocket_sensitivity: val });
    sendWS({ type: "set_config", config: { pocket_sensitivity: val } });
  });

  presetSelect.addEventListener("change", () => {
    const preset = presets[presetSelect.value];
    if (preset) {
      applyConfig(preset);
      sendWS({ type: "set_config", config: preset });
    }
  });

  tpSensSlider.addEventListener("input", () => {
    const val = parseFloat(tpSensSlider.value);
    tpSensVal.textContent = `${val.toFixed(1)}x`;
    touchpad.setSensitivity(val);
    sendWS({ type: "set_config", config: { touchpad_sensitivity: val } });
  });

  // --- Touchpad Controller ---
  const touchpad = new window.TouchpadController(trackpadSurface, {
    onMove: (dx, dy) => {
      if (isAuthenticated && !isEmergencyStopped) {
        sendWS({ type: "move", dx, dy });
      }
    },
    onClick: (button, clicks) => {
      if (isAuthenticated && !isEmergencyStopped) {
        sendWS({ type: "click", button, clicks });
      }
    },
    onScroll: (dy) => {
      if (isAuthenticated && !isEmergencyStopped) {
        sendWS({ type: "scroll", dy });
      }
    },
  });

  // --- Motion Sensors & Android Chrome Compatibility ---
  function showSensorAlert(msg, showBtn = false) {
    sensorAlertMsg.textContent = msg;
    enableSensorsBtn.classList.toggle("hidden", !showBtn);
    sensorAlert.classList.remove("hidden");
  }

  function hideSensorAlert() {
    sensorAlert.classList.add("hidden");
  }

  async function initSensors() {
    if (!window.isSecureContext) {
      sensorStatusText.textContent = "HTTPS Required";
      showSensorAlert(
        "Motion sensors require HTTPS in Android Chrome. Open via https:// or enable chrome://flags/#unsafely-treat-insecure-origin-as-secure.",
        false
      );
      updateMotionStatusUI();
      return;
    }

    if (typeof window.DeviceMotionEvent === "undefined") {
      sensorStatusText.textContent = "Not Supported";
      showSensorAlert("DeviceMotion API is unavailable in this browser.", false);
      updateMotionStatusUI();
      return;
    }

    if (typeof window.DeviceMotionEvent.requestPermission === "function") {
      try {
        const res = await window.DeviceMotionEvent.requestPermission();
        if (res !== "granted") {
          sensorStatusText.textContent = "Permission Denied";
          showSensorAlert("Motion sensor permission was denied.", true);
          updateMotionStatusUI();
          return;
        }
      } catch {
        sensorStatusText.textContent = "Tap to Enable";
        showSensorAlert("Tap Enable Sensors to grant motion access.", true);
        updateMotionStatusUI();
        return;
      }
    }

    startMotionListener();
  }

  enableSensorsBtn.addEventListener("click", () => {
    initSensors();
  });

  function startMotionListener() {
    if (sensorsListening) return;
    sensorsListening = true;
    sensorEventsReceived = 0;

    window.addEventListener("devicemotion", onDeviceMotion, true);

    // Watchdog: never silently pretend sensors are working if none arrive
    clearTimeout(sensorWatchdog);
    sensorWatchdog = setTimeout(() => {
      if (sensorEventsReceived === 0) {
        sensorStatusText.textContent = "No Sensor Data";
        showSensorAlert(
          "No motion events received. Check Chrome site permissions (Motion sensors) or ensure device has a gyroscope.",
          true
        );
        updateMotionStatusUI();
      }
    }, 1800);
  }

  function onDeviceMotion(e) {
    sensorEventsReceived++;
    const rr = e.rotationRate;
    const ag = e.accelerationIncludingGravity;
    const al = e.acceleration;

    const validGyro =
      rr && (typeof rr.alpha === "number" || typeof rr.beta === "number" || typeof rr.gamma === "number");

    if (validGyro) {
      if (!hasGyro) {
        hasGyro = true;
        sensorStatusText.textContent = "Gyro + Accel OK";
        hideSensorAlert();
        updateMotionStatusUI();
      }
    } else if (sensorEventsReceived === 5 && !hasGyro) {
      sensorStatusText.textContent = "No Gyroscope";
      showSensorAlert("Gyroscope data unavailable on this device/browser.", false);
      updateMotionStatusUI();
      return;
    }

    if (!validGyro) return;

    const result = engine.processSample({
      timestampMs: performance.now(),
      accelWithGravity: ag
        ? { x: ag.x || 0, y: ag.y || 0, z: ag.z || 0 }
        : { x: 0, y: -9.81, z: 0 },
      accelLinear: al && typeof al.x === "number" ? { x: al.x || 0, y: al.y || 0, z: al.z || 0 } : null,
      rotationRate: {
        alpha: rr.alpha || 0,
        beta: rr.beta || 0,
        gamma: rr.gamma || 0,
      },
    });

    // Update discreet gait indicator
    if (result.isWalking) {
      gaitStatusText.textContent = "Walking (filtered)";
    } else {
      gaitStatusText.textContent = "Standing";
    }

    if (!engine.active || isEmergencyStopped || isPaused) return;

    pendingDx += result.dx;
    pendingDy += result.dy;

    const now = performance.now();
    if (now - lastSendTime >= SEND_INTERVAL_MS) {
      lastSendTime = now;
      if (Math.abs(pendingDx) >= 0.15 || Math.abs(pendingDy) >= 0.15) {
        sendWS({ type: "move", dx: pendingDx, dy: pendingDy });
        pendingDx = 0;
        pendingDy = 0;
      }
    }
  }

  // --- Screen Wake Lock & Fullscreen ---
  async function requestWakeLock() {
    if (!("wakeLock" in navigator)) {
      wakeStatusText.textContent = "Unsupported";
      return;
    }
    try {
      if (!wakeLock) {
        wakeLock = await navigator.wakeLock.request("screen");
        wakeStatusText.textContent = "Active";
        wakeLock.addEventListener("release", () => {
          wakeLock = null;
          wakeStatusText.textContent = "Released";
        });
      }
    } catch {
      wakeStatusText.textContent = "Blocked";
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && isAuthenticated && currentMode === "pocket") {
      requestWakeLock();
    }
  });

  fullscreenBtn.addEventListener("click", () => {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen?.().catch(() => {});
    } else {
      document.exitFullscreen?.().catch(() => {});
    }
  });

  // Boot: only auto-connect if we already have a sessionToken, a QR ?pin=, or are in Local Wi-Fi mode
  if (sessionToken) {
    connectWS();
  } else if (remoteRelayUrl && urlPin && /^\d{4,6}$/.test(urlPin)) {
    pairViaHttp(urlPin);
  } else if (!remoteRelayUrl) {
    connectWS();
  } else {
    setConnState("disconnected", "Pair Required");
  }
})();
