/**
 * Automated tests for PocketMotionEngine (Hybrid Pocket Mode)
 * Run with: node tests/test_motion_engine.js
 */
const assert = require("assert");
const PocketMotionEngine = require("../frontend/motion_engine.js");

function runTests() {
  // 1. Standing still produces zero cursor movement
  {
    const engine = new PocketMotionEngine();
    engine.active = true;
    engine.calibrate({ x: 0, y: -9.81, z: 0 });

    let moved = 0;
    for (let i = 0; i < 60; i++) {
      const res = engine.processSample({
        timestampMs: i * 20,
        accelWithGravity: { x: 0.05 * Math.sin(i), y: -9.81, z: 0.05 },
        rotationRate: { alpha: 0.5, beta: -0.4, gamma: 0.3 }, // tiny sensor noise
      });
      moved += Math.abs(res.dx) + Math.abs(res.dy);
    }
    assert.strictEqual(moved, 0, "Standing still noise should not move cursor");
    console.log("PASS: Standing still produces zero movement");
  }

  // 2. Intentional body turn (yaw) moves cursor left/right even if phone is tilted in pocket
  {
    const engine = new PocketMotionEngine();
    engine.active = true;
    // Phone tilted 30 degrees in pocket
    const tiltedG = { x: 2.0, y: -8.5, z: 4.5 };
    engine.calibrate(tiltedG);

    // Rotate around the gravity axis (turning right => negative around upAxis)
    const gNorm = Math.hypot(tiltedG.x, tiltedG.y, tiltedG.z);
    const up = { x: -tiltedG.x / gNorm, y: -tiltedG.y / gNorm, z: -tiltedG.z / gNorm };
    const turnSpeedDps = 45; // turning right at 45 deg/s

    let totalDx = 0;
    let totalDy = 0;
    for (let i = 0; i < 30; i++) {
      const res = engine.processSample({
        timestampMs: i * 20,
        accelWithGravity: tiltedG,
        // DeviceMotion: beta->x, gamma->y, alpha->z
        rotationRate: {
          beta: -up.x * turnSpeedDps,
          gamma: -up.y * turnSpeedDps,
          alpha: -up.z * turnSpeedDps,
        },
      });
      totalDx += res.dx;
      totalDy += res.dy;
    }
    assert(totalDx > 15, `Expected positive dx for right turn, got ${totalDx}`);
    assert(Math.abs(totalDy) < 2, `Expected minimal dy during pure yaw turn, got ${totalDy}`);
    console.log(`PASS: Tilted pocket yaw turn -> dx=${totalDx.toFixed(1)}, dy=${totalDy.toFixed(1)}`);
  }

  // 3. Walking gait detection suppresses leg-swing pitch jitter while preserving intentional yaw turn
  {
    const engine = new PocketMotionEngine();
    engine.active = true;
    engine.calibrate({ x: 0, y: -9.81, z: 0 });

    let walkPitchSum = 0;
    // Simulate 1.5 seconds of walking (2 Hz step cadence) with 18 deg/s leg swing pitch
    for (let i = 0; i < 75; i++) {
      const t = i * 0.02;
      const stepAccel = 3.2 * Math.sin(2 * Math.PI * 2.0 * t);
      const legPitch = 18.0 * Math.cos(2 * Math.PI * 2.0 * t);
      const res = engine.processSample({
        timestampMs: i * 20,
        accelWithGravity: { x: 0.4 * Math.sin(2 * Math.PI * 1.0 * t), y: -9.81 + stepAccel, z: 0.5 },
        rotationRate: { alpha: 0, beta: legPitch, gamma: 0 },
      });
      if (i > 40) {
        walkPitchSum += Math.abs(res.dy);
      }
    }
    assert.strictEqual(engine.isWalking, true, "Walking gait should be detected");
    assert(walkPitchSum < 5.0, `Walking pitch jitter should be heavily suppressed, got ${walkPitchSum}`);

    // Now turn right intentionally while still walking
    let turnDxWhileWalking = 0;
    for (let i = 75; i < 110; i++) {
      const t = i * 0.02;
      const stepAccel = 3.2 * Math.sin(2 * Math.PI * 2.0 * t);
      const res = engine.processSample({
        timestampMs: i * 20,
        accelWithGravity: { x: 0, y: -9.81 + stepAccel, z: 0 },
        rotationRate: { alpha: 0, beta: 0, gamma: -40 }, // -40 around Y (upAxis) = turn right
      });
      turnDxWhileWalking += res.dx;
    }
    assert(turnDxWhileWalking > 10, `Intentional turn while walking should still move cursor, got ${turnDxWhileWalking}`);
    console.log(`PASS: Walking detected & pitch suppressed (${walkPitchSum.toFixed(2)}px), turn preserved (${turnDxWhileWalking.toFixed(1)}px)`);
  }
}

runTests();
