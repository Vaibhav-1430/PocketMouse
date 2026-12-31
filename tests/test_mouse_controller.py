"""Unit tests for MouseController."""

from backend.mouse_controller import MouseController


def test_subpixel_accumulation_and_move():
    mc = MouseController(max_delta=85.0, dry_run=True)
    # 0.4 + 0.4 = 0.8 -> 0px, then + 0.4 = 1.2 -> 1px
    assert mc.move_relative(0.4, 0.0) == (0, 0)
    assert mc.move_relative(0.4, 0.0) == (0, 0)
    assert mc.move_relative(0.4, 0.0) == (1, 0)


def test_max_delta_clamping():
    mc = MouseController(max_delta=20.0, dry_run=True)
    assert mc.move_relative(150.0, -200.0) == (20, -20)


def test_emergency_stop_blocks_all_actions():
    mc = MouseController(dry_run=True)
    mc.emergency_stop()
    assert mc.is_stopped is True
    assert mc.move_relative(10.0, 10.0) == (0, 0)
    assert mc.click("left") is False
    assert mc.scroll(3.0) == 0

    mc.reset_emergency_stop()
    assert mc.is_stopped is False
    assert mc.move_relative(5.0, -3.0) == (5, -3)
    assert mc.click("left") is True
    assert mc.scroll(2.0) == 2


def test_pause_and_recenter():
    mc = MouseController(dry_run=True)
    mc.set_paused(True)
    assert mc.move_relative(15.0, 15.0) == (0, 0)
    mc.set_paused(False)
    cx, cy = mc.recenter()
    assert cx == mc.screen_width // 2
    assert cy == mc.screen_height // 2
