"""Configuration and presets for PocketMouse motion processing and cursor control."""

from dataclasses import dataclass, asdict
from typing import Dict, Any


@dataclass
class MotionConfig:
    """Tunable parameters for Hybrid Pocket Mode and Touchpad Mode."""

    # General cursor settings
    pocket_sensitivity: float = 1.0          # 0.2 to 3.0 multiplier
    touchpad_sensitivity: float = 1.4        # 0.3 to 3.5 multiplier
    max_delta_per_tick: float = 85.0         # Clamp per-event pixel delta to prevent jumps
    scroll_sensitivity: float = 1.0          # Two-finger scroll multiplier

    # Dead-zone & noise filtering (deg/s for gyro-based angular velocity)
    yaw_deadzone_dps: float = 4.5            # Ignore tiny yaw jitter below this deg/s
    pitch_deadzone_dps: float = 5.5          # Ignore tiny pitch jitter below this deg/s
    gyro_lpf_alpha: float = 0.28             # Low-pass filter smoothing factor (0..1)
    complementary_alpha: float = 0.96        # Gyro vs accel trust for pitch/roll fusion

    # Motion acceleration curve (power > 1 gives precision at low speed, fast flicks at high speed)
    acceleration_exponent: float = 1.35
    base_pixels_per_deg: float = 14.0        # Base cursor speed for angular rate

    # Walking gait detection & suppression
    walking_accel_std_threshold: float = 0.85   # m/s^2 dynamic accel RMS threshold for walking
    walking_cadence_min_hz: float = 1.2         # Typical human step frequency lower bound
    walking_cadence_max_hz: float = 2.8         # Typical human step frequency upper bound
    walking_yaw_deadzone_boost: float = 1.65    # Multiplier on yaw deadzone while walking
    walking_pitch_suppression: float = 0.25     # Scale pitch sensitivity down to 25% while walking (leg swing!)
    walking_yaw_preservation: float = 0.90      # Keep 90% of intentional body turn while walking

    # Drift & neutral tracking
    stationary_gyro_threshold_dps: float = 2.2  # Below this, update gyro bias estimate
    gyro_bias_adapt_rate: float = 0.02          # Slow bias adaptation when stationary
    neutral_recenter_rate: float = 0.005        # Very slow neutral-pitch drift correction when idle

    # Network & throttling
    sensor_send_hz: int = 50                    # Target WebSocket send rate (20ms interval)
    ping_interval_ms: int = 2000                # Latency check interval

    def to_dict(self) -> Dict[str, Any]:
        """Return configuration as a JSON-serializable dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MotionConfig":
        """Create a MotionConfig from a partial dict, clamping to safe ranges."""
        defaults = cls()
        kwargs = {}
        for field_name in defaults.__dataclass_fields__:
            if field_name in data:
                kwargs[field_name] = data[field_name]
        cfg = cls(**kwargs)
        cfg.pocket_sensitivity = max(0.2, min(3.5, float(cfg.pocket_sensitivity)))
        cfg.touchpad_sensitivity = max(0.2, min(4.0, float(cfg.touchpad_sensitivity)))
        cfg.scroll_sensitivity = max(0.2, min(3.0, float(cfg.scroll_sensitivity)))
        cfg.max_delta_per_tick = max(10.0, min(200.0, float(cfg.max_delta_per_tick)))
        return cfg


PRESETS: Dict[str, Dict[str, Any]] = {
    "balanced": MotionConfig().to_dict(),
    "walking_stable": MotionConfig(
        pocket_sensitivity=0.9,
        yaw_deadzone_dps=6.0,
        pitch_deadzone_dps=7.5,
        walking_yaw_deadzone_boost=2.0,
        walking_pitch_suppression=0.15,
    ).to_dict(),
    "precision": MotionConfig(
        pocket_sensitivity=0.75,
        yaw_deadzone_dps=3.5,
        pitch_deadzone_dps=4.0,
        acceleration_exponent=1.5,
    ).to_dict(),
    "fast": MotionConfig(
        pocket_sensitivity=1.5,
        yaw_deadzone_dps=4.0,
        pitch_deadzone_dps=5.0,
        acceleration_exponent=1.25,
    ).to_dict(),
}
