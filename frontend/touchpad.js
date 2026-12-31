/**
 * PocketMouse Touchpad Controller
 * Handles 1-finger cursor movement, tap-to-click, 2-finger scroll, and 2-finger tap right-click.
 */
(function (root) {
  "use strict";

  class TouchpadController {
    constructor(surfaceEl, callbacks) {
      this.surface = surfaceEl;
      this.onMove = callbacks.onMove || (() => {});
      this.onClick = callbacks.onClick || (() => {});
      this.onScroll = callbacks.onScroll || (() => {});

      this.sensitivity = 1.4;
      this.scrollSensitivity = 1.0;

      this.activeTouches = new Map();
      this.gestureStartTime = 0;
      this.maxTouchCount = 0;
      this.totalMoved = 0;
      this.prevSingle = null;
      this.prevTwoCenterY = null;
      this.scrollAccum = 0;

      this._bindEvents();
    }

    setSensitivity(val) {
      this.sensitivity = Math.max(0.2, Math.min(4.0, Number(val) || 1.4));
    }

    setScrollSensitivity(val) {
      this.scrollSensitivity = Math.max(0.2, Math.min(3.0, Number(val) || 1.0));
    }

    _bindEvents() {
      this.surface.addEventListener("touchstart", (e) => this._onTouchStart(e), { passive: false });
      this.surface.addEventListener("touchmove", (e) => this._onTouchMove(e), { passive: false });
      this.surface.addEventListener("touchend", (e) => this._onTouchEnd(e), { passive: false });
      this.surface.addEventListener("touchcancel", (e) => this._onTouchEnd(e), { passive: false });

      // Desktop mouse fallback for testing in browser
      let mouseDown = false;
      let lastMouse = null;
      this.surface.addEventListener("mousedown", (e) => {
        mouseDown = true;
        lastMouse = { x: e.clientX, y: e.clientY };
        this.totalMoved = 0;
        this.gestureStartTime = performance.now();
      });
      window.addEventListener("mousemove", (e) => {
        if (!mouseDown || !lastMouse) return;
        const dx = e.clientX - lastMouse.x;
        const dy = e.clientY - lastMouse.y;
        lastMouse = { x: e.clientX, y: e.clientY };
        this.totalMoved += Math.hypot(dx, dy);
        this._emitMove(dx, dy);
      });
      window.addEventListener("mouseup", () => {
        if (!mouseDown) return;
        mouseDown = false;
        const elapsed = performance.now() - this.gestureStartTime;
        if (elapsed < 220 && this.totalMoved < 8) {
          this.onClick("left", 1);
        }
        lastMouse = null;
      });
    }

    _emitMove(rawDx, rawDy) {
      const speed = Math.hypot(rawDx, rawDy);
      // Subtle pointer acceleration for fast swipes
      const accel = 1.0 + Math.min(1.4, speed * 0.035);
      const dx = rawDx * this.sensitivity * accel;
      const dy = rawDy * this.sensitivity * accel;
      if (Math.abs(dx) > 0.01 || Math.abs(dy) > 0.01) {
        this.onMove(dx, dy);
      }
    }

    _onTouchStart(e) {
      e.preventDefault();
      if (this.activeTouches.size === 0) {
        this.gestureStartTime = performance.now();
        this.maxTouchCount = 0;
        this.totalMoved = 0;
        this.scrollAccum = 0;
      }

      for (const t of e.changedTouches) {
        this.activeTouches.set(t.identifier, { x: t.clientX, y: t.clientY });
      }
      this.maxTouchCount = Math.max(this.maxTouchCount, this.activeTouches.size);

      if (this.activeTouches.size === 1) {
        const only = Array.from(this.activeTouches.values())[0];
        this.prevSingle = { x: only.x, y: only.y };
        this.prevTwoCenterY = null;
      } else if (this.activeTouches.size === 2) {
        const pts = Array.from(this.activeTouches.values());
        this.prevTwoCenterY = (pts[0].y + pts[1].y) / 2;
        this.prevSingle = null;
      }
    }

    _onTouchMove(e) {
      e.preventDefault();
      for (const t of e.changedTouches) {
        this.activeTouches.set(t.identifier, { x: t.clientX, y: t.clientY });
      }

      if (this.activeTouches.size === 1 && this.prevSingle) {
        const cur = Array.from(this.activeTouches.values())[0];
        const dx = cur.x - this.prevSingle.x;
        const dy = cur.y - this.prevSingle.y;
        this.prevSingle = { x: cur.x, y: cur.y };
        this.totalMoved += Math.hypot(dx, dy);
        this._emitMove(dx, dy);
      } else if (this.activeTouches.size === 2 && this.prevTwoCenterY !== null) {
        const pts = Array.from(this.activeTouches.values());
        const centerY = (pts[0].y + pts[1].y) / 2;
        const dy = centerY - this.prevTwoCenterY;
        this.prevTwoCenterY = centerY;
        this.totalMoved += Math.abs(dy);

        // Two-finger natural scroll: moving fingers down scrolls up or down
        this.scrollAccum += (-dy * 0.14 * this.scrollSensitivity);
        if (Math.abs(this.scrollAccum) >= 1) {
          const steps = Math.trunc(this.scrollAccum);
          this.scrollAccum -= steps;
          this.onScroll(steps);
        }
      }
    }

    _onTouchEnd(e) {
      e.preventDefault();
      for (const t of e.changedTouches) {
        this.activeTouches.delete(t.identifier);
      }

      if (this.activeTouches.size === 1) {
        const only = Array.from(this.activeTouches.values())[0];
        this.prevSingle = { x: only.x, y: only.y };
        this.prevTwoCenterY = null;
      } else if (this.activeTouches.size === 0) {
        const elapsed = performance.now() - this.gestureStartTime;
        if (elapsed < 230 && this.totalMoved < 10) {
          if (this.maxTouchCount === 1) {
            this.onClick("left", 1);
          } else if (this.maxTouchCount === 2) {
            this.onClick("right", 1);
          }
        }
        this.prevSingle = null;
        this.prevTwoCenterY = null;
      }
    }
  }

  root.TouchpadController = TouchpadController;
})(window);
