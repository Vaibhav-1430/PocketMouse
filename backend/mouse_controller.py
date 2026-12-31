"""Thread-safe Windows/cross-platform mouse controller backed by PyAutoGUI."""

import threading
import logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

try:
    import pyautogui

    pyautogui.PAUSE = 0
    pyautogui.FAILSAFE = False
    _PYAUTOGUI_AVAILABLE = True
except Exception as exc:  # pragma: no cover - headless or missing display
    pyautogui = None
    _PYAUTOGUI_AVAILABLE = False
    logger.warning("PyAutoGUI unavailable: %s", exc)


class MouseController:
    """Executes relative cursor movements, clicks, and scrolls safely."""

    def __init__(self, max_delta: float = 85.0, dry_run: bool = False) -> None:
        self._lock = threading.Lock()
        self._max_delta = max_delta
        self._dry_run = dry_run or not _PYAUTOGUI_AVAILABLE
        self._emergency_stopped = False
        self._paused = False
        self._accum_x = 0.0
        self._accum_y = 0.0
        self._accum_scroll = 0.0

        if not self._dry_run and pyautogui is not None:
            size = pyautogui.size()
            self.screen_width = int(size.width)
            self.screen_height = int(size.height)
        else:
            self.screen_width = 1920
            self.screen_height = 1080

        # Track virtual position for dry-run / testing
        self._virtual_x = self.screen_width / 2.0
        self._virtual_y = self.screen_height / 2.0

    @property
    def is_stopped(self) -> bool:
        return self._emergency_stopped

    @property
    def is_paused(self) -> bool:
        return self._paused

    def set_max_delta(self, max_delta: float) -> None:
        with self._lock:
            self._max_delta = max(10.0, min(200.0, float(max_delta)))

    def emergency_stop(self) -> None:
        """Immediately halt all mouse actions until reset."""
        with self._lock:
            self._emergency_stopped = True
            self._accum_x = 0.0
            self._accum_y = 0.0
            self._accum_scroll = 0.0
        logger.warning("Emergency stop activated")

    def reset_emergency_stop(self) -> None:
        """Clear emergency stop state."""
        with self._lock:
            self._emergency_stopped = False
        logger.info("Emergency stop cleared")

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)
            if self._paused:
                self._accum_x = 0.0
                self._accum_y = 0.0
                self._accum_scroll = 0.0

    def move_relative(self, dx: float, dy: float) -> Tuple[int, int]:
        """Move the cursor by (dx, dy) with sub-pixel accumulation and clamping.

        Returns the integer (ix, iy) delta actually applied.
        """
        with self._lock:
            if self._emergency_stopped or self._paused:
                return (0, 0)

            # Clamp per-tick delta
            dx = max(-self._max_delta, min(self._max_delta, float(dx)))
            dy = max(-self._max_delta, min(self._max_delta, float(dy)))

            self._accum_x += dx
            self._accum_y += dy

            ix = int(self._accum_x)
            iy = int(self._accum_y)

            if ix == 0 and iy == 0:
                return (0, 0)

            self._accum_x -= ix
            self._accum_y -= iy

            self._virtual_x = max(0.0, min(self.screen_width - 1, self._virtual_x + ix))
            self._virtual_y = max(0.0, min(self.screen_height - 1, self._virtual_y + iy))

            if not self._dry_run and pyautogui is not None:
                pyautogui.moveRel(ix, iy, _pause=False)

            return (ix, iy)

    def recenter(self) -> Tuple[int, int]:
        """Move cursor to the center of the primary screen."""
        with self._lock:
            if self._emergency_stopped:
                return (int(self._virtual_x), int(self._virtual_y))

            self._accum_x = 0.0
            self._accum_y = 0.0
            cx = self.screen_width // 2
            cy = self.screen_height // 2
            self._virtual_x = float(cx)
            self._virtual_y = float(cy)

            if not self._dry_run and pyautogui is not None:
                pyautogui.moveTo(cx, cy, _pause=False)

            return (cx, cy)

    def click(self, button: str = "left", clicks: int = 1) -> bool:
        """Perform a mouse click ('left', 'right', or 'middle')."""
        if button not in ("left", "right", "middle"):
            return False
        with self._lock:
            if self._emergency_stopped or self._paused:
                return False
            if not self._dry_run and pyautogui is not None:
                pyautogui.click(button=button, clicks=clicks, _pause=False)
            return True

    def mouse_down(self, button: str = "left") -> bool:
        if button not in ("left", "right", "middle"):
            return False
        with self._lock:
            if self._emergency_stopped or self._paused:
                return False
            if not self._dry_run and pyautogui is not None:
                pyautogui.mouseDown(button=button, _pause=False)
            return True

    def mouse_up(self, button: str = "left") -> bool:
        if button not in ("left", "right", "middle"):
            return False
        with self._lock:
            if self._emergency_stopped or self._paused:
                return False
            if not self._dry_run and pyautogui is not None:
                pyautogui.mouseUp(button=button, _pause=False)
            return True

    def scroll(self, dy: float) -> int:
        """Scroll vertically. Positive dy scrolls up, negative scrolls down."""
        with self._lock:
            if self._emergency_stopped or self._paused:
                return 0
            self._accum_scroll += float(dy)
            steps = int(self._accum_scroll)
            if steps == 0:
                return 0
            self._accum_scroll -= steps
            if not self._dry_run and pyautogui is not None:
                pyautogui.scroll(steps, _pause=False)
            return steps

    def get_position(self) -> Tuple[int, int]:
        if not self._dry_run and pyautogui is not None:
            pos = pyautogui.position()
            return (int(pos.x), int(pos.y))
        return (int(self._virtual_x), int(self._virtual_y))
