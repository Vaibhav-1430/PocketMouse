/**
 * PocketMouse Hybrid Pocket Mode Motion Engine
 *
 * Processes DeviceMotion (gyroscope + accelerometer) and DeviceOrientation
 * using gravity-aligned yaw projection, complementary filtering, gyro bias
 * drift correction, and walking-gait detection/suppression.
 *
 * Exported for both browser (<script>) and Node.js unit testing.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.PocketMotionEngine = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const DEG_TO_RAD = Math.PI / 180;
  const RAD_TO_DEG = 180 / Math.PI;

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function vecNorm(v) {
    return Math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z);
  }

  function vecNormalize(v) {
    const n = vecNorm(v);
    if (n < 1e-6) return { x: 0, y: 0, z: 1 };
    return { x: v.x / n, y: v.y / n, z: v.z / n };
  }

  function vecDot(a, b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
  }

  function vecCross(a, b) {
    return {
      x: a.y * b.z - a.z * b.y,
      y: a.z * b.x - a.x * b.z,
      z: a.x * b.y - a.y * b.x,
    };
  }

  class PocketMotionEngine {
    constructor(config = {}) {
      this.config = Object.assign(
        {
          pocket_sensitivity: 1.0,
          max_delta_per_tick: 85.0,
          yaw_deadzone_dps: 4.5,
          pitch_deadzone_dps: 5.5,
          gyro_lpf_alpha: 0.28,
          complementary_alpha: 0.96,
          acceleration_exponent: 1.35,
          base_pixels_per_deg: 14.0,
          walking_accel_std_threshold: 0.85,
          walking_cadence_min_hz: 1.2,
          walking_cadence_max_hz: 2.8,
          walking_yaw_deadzone_boost: 1.65,
          walking_pitch_suppression: 0.25,
          walking_yaw_preservation: 0.9,
          stationary_gyro_threshold_dps: 2.2,
          gyro_bias_adapt_rate: 0.02,
          neutral_recenter_rate: 0.005,
        },
        config
      );

      this.reset();
    }

    reset() {
      this.calibrated = false;
      this.active = false;
      this.paused = false;

      // Gravity estimate in phone body frame (points toward Earth)
      this.gravityLPF = { x: 0, y: -9.81, z: 0 };
      // Calibrated orthonormal basis in phone body frame:
      // upAxis: opposite gravity; lateralAxis: pitch rotation axis; forwardAxis: roll axis
      this.upAxis = { x: 0, y: 1, z: 0 };
      this.lateralAxis = { x: 1, y: 0, z: 0 };
      this.forwardAxis = { x: 0, y: 0, z: 1 };

      // Gyroscope bias estimate (deg/s) for drift correction
      this.gyroBias = { x: 0, y: 0, z: 0 };

      // Filtered angular velocities (deg/s)
      this.filteredYawDps = 0;
      this.filteredPitchDps = 0;

      // Complementary-filtered pitch angle relative to neutral (deg)
      this.pitchAngleDeg = 0;
      this.neutralPitchDeg = 0;

      // Walking gait detection state
      this.accelWindow = [];
      this.windowSize = 45; // ~0.9s at 50Hz
      this.isWalking = false;
      this.walkingConfidence = 0;
      this.estimatedCadenceHz = 0;

      // Inversion options
      this.invertX = false;
      this.invertY = false;

      this.lastTimestampMs = null;
      this.sampleCount = 0;
    }

    updateConfig(newConfig) {
      if (!newConfig || typeof newConfig !== "object") return;
      Object.assign(this.config, newConfig);
    }

    /**
     * Calibrate neutral orientation from the current gravity vector.
     * Works regardless of pocket orientation (left/right, tilted, upright).
     */
    calibrate(gravityVec = null) {
      const g = gravityVec || this.gravityLPF;
      const gNorm = vecNorm(g);
      if (gNorm < 2.0) {
        // Fallback if no gravity reading yet
        this.upAxis = { x: 0, y: 1, z: 0 };
      } else {
        // Up is opposite gravity
        this.upAxis = { x: -g.x / gNorm, y: -g.y / gNorm, z: -g.z / gNorm };
      }

      // Build lateral axis perpendicular to upAxis and phone's Z (screen normal) or X
      let ref = { x: 0, y: 0, z: 1 };
      if (Math.abs(vecDot(this.upAxis, ref)) > 0.9) {
        ref = { x: 1, y: 0, z: 0 };
      }
      this.lateralAxis = vecNormalize(vecCross(this.upAxis, ref));
      this.forwardAxis = vecNormalize(vecCross(this.lateralAxis, this.upAxis));

      this.filteredYawDps = 0;
      this.filteredPitchDps = 0;
      this.pitchAngleDeg = 0;
      this.neutralPitchDeg = 0;
      this.calibrated = true;
    }

    /**
     * Detect periodic walking gait from dynamic acceleration history.
     * Uses dynamic magnitude for RMS energy and signed vertical accel for true step cadence.
     */
    _updateWalkingDetector(dynAccelMag, dynUpAccel, dtSec) {
      this.accelWindow.push({ mag: dynAccelMag, vert: dynUpAccel, dt: dtSec });
      if (this.accelWindow.length > this.windowSize) {
        this.accelWindow.shift();
      }

      if (this.accelWindow.length < 15) {
        this.isWalking = false;
        this.walkingConfidence = 0;
        return;
      }

      let magSum = 0;
      let vertSum = 0;
      let totalTime = 0;
      for (let i = 0; i < this.accelWindow.length; i++) {
        magSum += this.accelWindow[i].mag;
        vertSum += this.accelWindow[i].vert;
        totalTime += this.accelWindow[i].dt;
      }
      const magMean = magSum / this.accelWindow.length;
      const vertMean = vertSum / this.accelWindow.length;

      let sqSum = 0;
      let crossings = 0;
      let prevAbove = this.accelWindow[0].vert > vertMean;
      for (let i = 0; i < this.accelWindow.length; i++) {
        const diffVert = this.accelWindow[i].vert - vertMean;
        sqSum += diffVert * diffVert;
        const above = this.accelWindow[i].vert > vertMean;
        if (above !== prevAbove) {
          crossings++;
          prevAbove = above;
        }
      }

      const std = Math.sqrt(sqSum / this.accelWindow.length);
      const cadenceHz = totalTime > 0.1 ? crossings / (2 * totalTime) : 0;
      this.estimatedCadenceHz = cadenceHz;

      const cadenceMatch =
        cadenceHz >= this.config.walking_cadence_min_hz &&
        cadenceHz <= this.config.walking_cadence_max_hz;
      const highMotion = std > this.config.walking_accel_std_threshold;

      // Smooth confidence envelope (fast attack, slower release)
      const target = highMotion && (cadenceMatch || std > this.config.walking_accel_std_threshold * 1.4) ? 1.0 : 0.0;
      const rate = target > this.walkingConfidence ? 0.25 : 0.08;
      this.walkingConfidence = this.walkingConfidence + rate * (target - this.walkingConfidence);
      this.isWalking = this.walkingConfidence > 0.45;
    }

    /**
     * Apply soft dead-zone and non-linear acceleration curve to angular velocity (deg/s).
     */
    _rateToPixels(rateDps, deadzoneDps, dtSec, sensitivityScale) {
      const absRate = Math.abs(rateDps);
      if (absRate <= deadzoneDps) {
        return 0;
      }
      const effective = absRate - deadzoneDps;
      const normalized = effective / 30.0; // Normalize around 30 deg/s reference
      const curved = Math.pow(normalized, this.config.acceleration_exponent) * 30.0;
      const sign = rateDps >= 0 ? 1 : -1;
      const pxPerSec = curved * this.config.base_pixels_per_deg * 0.12 * this.config.pocket_sensitivity * sensitivityScale;
      return sign * pxPerSec * dtSec;
    }

    /**
     * Process a single motion sample.
     *
     * @param {Object} sample
     *   - timestampMs: number
     *   - accelWithGravity: {x, y, z} in m/s^2
     *   - accelLinear: {x, y, z} in m/s^2 (optional)
     *   - rotationRate: {alpha, beta, gamma} in deg/s (DeviceMotion convention:
     *       alpha = Z axis, beta = X axis, gamma = Y axis)
     * @returns {{dx: number, dy: number, isWalking: boolean, walkingConfidence: number, yawDps: number, pitchDps: number}}
     */
    processSample(sample) {
      const ts = typeof sample.timestampMs === "number" ? sample.timestampMs : performance.now();
      let dtSec = this.lastTimestampMs !== null ? (ts - this.lastTimestampMs) / 1000.0 : 0.02;
      this.lastTimestampMs = ts;
      dtSec = clamp(dtSec, 0.005, 0.1);
      this.sampleCount++;

      const ag = sample.accelWithGravity || { x: 0, y: -9.81, z: 0 };

      // 1. Low-pass filter gravity vector
      const gAlpha = 0.12;
      this.gravityLPF.x += gAlpha * (ag.x - this.gravityLPF.x);
      this.gravityLPF.y += gAlpha * (ag.y - this.gravityLPF.y);
      this.gravityLPF.z += gAlpha * (ag.z - this.gravityLPF.z);

      // Auto-calibrate on first valid gravity sample if not yet calibrated
      if (!this.calibrated && vecNorm(this.gravityLPF) > 4.0) {
        this.calibrate(this.gravityLPF);
      }

      // 2. Dynamic acceleration for walking detection
      const gNorm = vecNorm(this.gravityLPF);
      const liveUp =
        gNorm > 4.0
          ? { x: -this.gravityLPF.x / gNorm, y: -this.gravityLPF.y / gNorm, z: -this.gravityLPF.z / gNorm }
          : this.upAxis;

      const dynVec =
        sample.accelLinear && typeof sample.accelLinear.x === "number"
          ? sample.accelLinear
          : {
              x: ag.x - this.gravityLPF.x,
              y: ag.y - this.gravityLPF.y,
              z: ag.z - this.gravityLPF.z,
            };
      const dynAccelMag = vecNorm(dynVec);
      const dynUpAccel = vecDot(dynVec, liveUp);
      this._updateWalkingDetector(dynAccelMag, dynUpAccel, dtSec);

      // 3. Extract angular velocity vector in phone body frame (deg/s)
      // DeviceMotion rotationRate: beta -> X, gamma -> Y, alpha -> Z
      const rr = sample.rotationRate || { alpha: 0, beta: 0, gamma: 0 };
      const rawGyro = {
        x: rr.beta || 0,
        y: rr.gamma || 0,
        z: rr.alpha || 0,
      };

      // 4. Stationary gyro bias / drift correction
      const gyroMag = vecNorm(rawGyro);
      if (gyroMag < this.config.stationary_gyro_threshold_dps && !this.isWalking) {
        const bRate = this.config.gyro_bias_adapt_rate;
        this.gyroBias.x += bRate * (rawGyro.x - this.gyroBias.x);
        this.gyroBias.y += bRate * (rawGyro.y - this.gyroBias.y);
        this.gyroBias.z += bRate * (rawGyro.z - this.gyroBias.z);
      }

      const gyro = {
        x: rawGyro.x - this.gyroBias.x,
        y: rawGyro.y - this.gyroBias.y,
        z: rawGyro.z - this.gyroBias.z,
      };

      // 5. Project angular velocity onto live gravity-aligned Up axis (for Yaw)
      //    and calibrated Lateral axis (for Pitch)
      // Turning right (clockwise from above) produces negative angular velocity around Up
      const rawYawDps = -vecDot(gyro, liveUp);
      const rawPitchDps = -vecDot(gyro, this.lateralAxis);

      // 6. Complementary filter for pitch tracking & drift awareness
      const accelPitchDeg =
        Math.atan2(vecDot(this.gravityLPF, this.forwardAxis), -vecDot(this.gravityLPF, this.upAxis)) * RAD_TO_DEG;
      const compAlpha = this.config.complementary_alpha;
      this.pitchAngleDeg = compAlpha * (this.pitchAngleDeg + rawPitchDps * dtSec) + (1 - compAlpha) * accelPitchDeg;

      // 7. Adaptive low-pass smoothing (stronger smoothing when walking)
      const lpfAlpha = this.isWalking ? this.config.gyro_lpf_alpha * 0.55 : this.config.gyro_lpf_alpha;
      this.filteredYawDps += lpfAlpha * (rawYawDps - this.filteredYawDps);
      this.filteredPitchDps += lpfAlpha * (rawPitchDps - this.filteredPitchDps);

      if (!this.active || this.paused) {
        return {
          dx: 0,
          dy: 0,
          isWalking: this.isWalking,
          walkingConfidence: this.walkingConfidence,
          yawDps: this.filteredYawDps,
          pitchDps: this.filteredPitchDps,
        };
      }

      // 8. Walking-aware dead-zone & scaling
      const yawDeadzone = this.isWalking
        ? this.config.yaw_deadzone_dps * this.config.walking_yaw_deadzone_boost
        : this.config.yaw_deadzone_dps;

      const pitchDeadzone = this.isWalking
        ? this.config.pitch_deadzone_dps * 2.1
        : this.config.pitch_deadzone_dps;

      const yawScale = this.isWalking ? this.config.walking_yaw_preservation : 1.0;
      const pitchScale = this.isWalking ? this.config.walking_pitch_suppression : 1.0;

      let dx = this._rateToPixels(this.filteredYawDps, yawDeadzone, dtSec, yawScale);
      let dy = this._rateToPixels(this.filteredPitchDps, pitchDeadzone, dtSec, pitchScale);

      if (this.invertX) dx = -dx;
      if (this.invertY) dy = -dy;

      const maxD = this.config.max_delta_per_tick;
      dx = clamp(dx, -maxD, maxD);
      dy = clamp(dy, -maxD, maxD);

      return {
        dx,
        dy,
        isWalking: this.isWalking,
        walkingConfidence: this.walkingConfidence,
        yawDps: this.filteredYawDps,
        pitchDps: this.filteredPitchDps,
      };
    }
  }

  return PocketMotionEngine;
});
