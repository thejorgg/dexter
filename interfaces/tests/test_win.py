import ctypes
import io
import math
import os
import sys
import threading
import time

import numpy as np
import pytest
from PIL import Image
from pynput.keyboard import Key

if sys.platform != "win32":
    pytest.skip("the Windows desktop runs on Windows only", allow_module_level=True)

from vla_client.keys import PynputKeyboard
from vla_client.screen import CaptureLost, MouseCommand, ScreenPoint
from vla_client.win import (
    DEXTER_INPUT_TAG,
    RawWindow,
    WinDesktop,
    WinFrameSource,
    WinScreenStream,
    capture,
    detect_units,
    ensure_dpi_aware,
    line_delta,
    shown_window,
    win32,
    window_info,
)
from vla_client.win.capture import (
    CursorSnapshot,
    CursorSprite,
    Shot,
    color_sprite,
    monochrome_sprite,
    paint_cursor,
    primary_output,
    scale_sprite,
)
from vla_client.win.coords import Units, unit_mode
from vla_client.win.win32 import (
    INPUT,
    INPUT_MOUSE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_MOVE_NOCOALESCE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    WHEEL_PAGESCROLL,
    mouse_input,
)
from vla_protocol import Rect

FOUR_K = Units(1.75, Rect(0, 0, 3840, 2160), Rect(0, 0, 3840, 2160))
# Primary 4K at (0, 0); a 1080p monitor to its left and a 1440p one above, so the virtual desktop starts negative.
MULTI = Units(1.75, Rect(0, 0, 3840, 2160), Rect(-1920, -1440, 5760, 3600))
POINTER = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | MOUSEEVENTF_MOVE_NOCOALESCE
BUTTONS = MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP | MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_RIGHTUP


def truncating(normalized: int, origin: int, span: int) -> int:
    return origin + normalized * span // 65536


def rounding(normalized: int, origin: int, span: int) -> int:
    return origin + math.floor(normalized * span / 65536 + 0.5)


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[list[INPUT]] = []
        self.fail = fail

    def __call__(self, inputs: list) -> int:
        if self.fail:
            raise OSError(5, "SendInput inserted 0 of 1 inputs")
        self.calls.append([copy_input(event) for event in inputs])
        return len(inputs)

    @property
    def inputs(self) -> list[INPUT]:
        return [event for call in self.calls for event in call]


def copy_input(event: INPUT) -> INPUT:
    copied = INPUT()
    ctypes.memmove(ctypes.byref(copied), ctypes.byref(event), ctypes.sizeof(INPUT))
    return copied


class FakeKeyboard(PynputKeyboard):
    def __init__(self) -> None:
        super().__init__(controller=self)
        self.log: list[tuple[str, object]] = []

    def press(self, key) -> None:
        self.log.append(("press", key))

    def release(self, key) -> None:
        self.log.append(("release", key))

    def type(self, text: str) -> None:
        self.log.append(("type", text))


def desktop(units: Units = FOUR_K, lines: int = 3, swapped: bool = False) -> tuple[WinDesktop, Recorder, FakeKeyboard]:
    recorder, keyboard = Recorder(), FakeKeyboard()
    made = WinDesktop(units, recorder, keyboard)
    made.wheel_lines = lambda: lines
    made.buttons_swapped = lambda: swapped
    return made, recorder, keyboard


def lands_on(units: Units, event: INPUT) -> tuple[int, int]:
    """The physical pixel an absolute event reaches, if Windows truncates."""
    return (
        truncating(event.mi.dx, units.virtual.x, units.virtual.w),
        truncating(event.mi.dy, units.virtual.y, units.virtual.h),
    )


# Units


def test_the_4k_screen_at_175_percent_is_2194_by_1234_logical_units():
    assert FOUR_K.logical == Rect(0, 0, 2194, 1234)
    assert Units(1.0, Rect(0, 0, 3840, 2160), Rect(0, 0, 3840, 2160)).logical == Rect(0, 0, 3840, 2160)
    assert Units(1.25, Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080)).logical == Rect(0, 0, 1536, 864)
    assert Units(1.5, Rect(0, 0, 2560, 1440), Rect(0, 0, 2560, 1440)).logical == Rect(0, 0, 1706, 960)


@pytest.mark.parametrize("scale", [1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.25, 3.0])
def test_every_logical_unit_round_trips_through_a_physical_pixel_inside_it(scale):
    units = Units(scale, Rect(0, 0, 3840, 2160), Rect(-1920, 0, 5760, 2160))
    logical = units.logical
    for x in range(logical.w):
        px, _py = units.to_physical(ScreenPoint(x, 0))
        assert 0 <= px < units.primary.w
        assert x * scale - 1e-9 <= px < (x + 1) * scale
        assert units.to_logical(px, 0).x == x
    for y in range(logical.h):
        _px, py = units.to_physical(ScreenPoint(0, y))
        assert units.to_logical(0, py).y == y


def test_the_physical_pixel_is_the_one_nearest_the_unit_centre():
    assert FOUR_K.to_physical(ScreenPoint(0, 0)) == (0, 0)
    assert FOUR_K.to_physical(ScreenPoint(1, 1)) == (2, 2)
    assert FOUR_K.to_physical(ScreenPoint(4, 4)) == (7, 7)
    assert FOUR_K.to_physical(ScreenPoint(2193, 1233)) == (3838, 2158)
    assert FOUR_K.to_logical(3839, 2159) == ScreenPoint(2193, 1233)


def test_points_off_the_primary_monitor_map_outside_the_logical_display():
    assert MULTI.to_logical(-1, -1) == ScreenPoint(-1, -1)
    assert MULTI.to_logical(-1920, 0) == ScreenPoint(-1098, 0)
    assert MULTI.to_logical(3840, 2160) == ScreenPoint(2194, 1234)


def test_a_window_rect_becomes_the_logical_units_wholly_inside_it():
    assert FOUR_K.rect_to_logical(FOUR_K.primary) == FOUR_K.logical
    assert FOUR_K.rect_to_logical(Rect(0, 0, 3840, 2076)) == Rect(0, 0, 2194, 1186)
    assert FOUR_K.rect_to_logical(Rect(100, 200, 700, 350)) == Rect(58, 115, 399, 199)
    assert FOUR_K.rect_to_logical(Rect(1, 1, 1, 1)) == Rect(1, 1, 0, 0)


def test_the_unit_mode_comes_from_the_argument_or_the_environment(monkeypatch):
    monkeypatch.delenv("DEXTER_WIN_UNITS", raising=False)
    assert unit_mode(None) == "logical"
    monkeypatch.setenv("DEXTER_WIN_UNITS", "Physical")
    assert unit_mode(None) == "physical"
    assert unit_mode("logical") == "logical"
    monkeypatch.setenv("DEXTER_WIN_UNITS", "points")
    with pytest.raises(ValueError, match="DEXTER_WIN_UNITS must be one of logical, physical, got 'points'"):
        unit_mode(None)
    with pytest.raises(ValueError, match="at least 1"):
        Units(0.5, Rect(0, 0, 10, 10), Rect(0, 0, 10, 10))


@pytest.mark.parametrize("units", [FOUR_K, MULTI], ids=["4k", "multi-monitor"])
def test_absolute_coordinates_reach_every_pixel_whether_windows_truncates_or_rounds(units):
    virtual = units.virtual
    for px in range(virtual.x, virtual.x + virtual.w):
        nx, _ny = units.absolute(px, 0)
        assert 0 <= nx <= 65535
        assert truncating(nx, virtual.x, virtual.w) == px
        assert rounding(nx, virtual.x, virtual.w) == px
    for py in range(virtual.y, virtual.y + virtual.h):
        _nx, ny = units.absolute(0, py)
        assert truncating(ny, virtual.y, virtual.h) == py
        assert rounding(ny, virtual.y, virtual.h) == py


def test_absolute_coordinates_are_relative_to_a_negative_virtual_origin():
    assert MULTI.absolute(-1920, -1440) == (3, 5)
    assert MULTI.absolute(0, 0) == (21848, 26219)
    assert MULTI.absolute(3839, 2159) == (65527, 65522)
    assert FOUR_K.absolute(0, 0) == (4, 8)
    assert FOUR_K.absolute(3839, 2159) == (65523, 65513)


def test_the_plain_65535_over_span_minus_one_formula_misses_pixels_when_windows_truncates():
    span = 3840
    missed = [px for px in range(span) if truncating(round(px * 65535 / (span - 1)), 0, span) != px]
    assert missed, "if this ever passes, the quarter-pixel aim is no longer needed"
    assert 1 in missed


# The desktop: recorded INPUTs, never sent


def test_a_move_is_one_tagged_absolute_input_at_the_commanded_point():
    made, recorder, _keys = desktop()
    made.apply(MouseCommand(ScreenPoint(1000, 500), False, False, 0))
    (event,) = recorder.inputs
    assert event.type == INPUT_MOUSE
    assert event.mi.dwFlags == POINTER
    assert event.mi.dwExtraInfo == DEXTER_INPUT_TAG
    assert (event.mi.dx, event.mi.dy) == FOUR_K.absolute(*FOUR_K.to_physical(ScreenPoint(1000, 500)))
    assert lands_on(FOUR_K, event) == FOUR_K.to_physical(ScreenPoint(1000, 500)) == (1750, 875)
    assert event.mi.mouseData == 0


def test_button_edges_are_sent_only_when_the_state_changes_and_at_the_commanded_point():
    made, recorder, _keys = desktop(MULTI)
    made.apply(MouseCommand(ScreenPoint(10, 20), True, False, 0))
    made.apply(MouseCommand(ScreenPoint(30, 40), True, False, 0))
    made.apply(MouseCommand(ScreenPoint(50, 60), False, True, 0))
    made.apply(MouseCommand(ScreenPoint(70, 80), False, False, 0))
    flags = [[event.mi.dwFlags & ~POINTER for event in call] for call in recorder.calls]
    assert flags == [
        [0, MOUSEEVENTF_LEFTDOWN],
        [0],
        [0, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTDOWN],
        [0, MOUSEEVENTF_RIGHTUP],
    ]
    points = [ScreenPoint(10, 20), ScreenPoint(30, 40), ScreenPoint(50, 60), ScreenPoint(70, 80)]
    for call, point in zip(recorder.calls, points, strict=True):
        for event in call:
            assert event.mi.dwFlags & POINTER == POINTER
            assert lands_on(MULTI, event) == MULTI.to_physical(point)
    assert (made.left_down, made.right_down) == (False, False)


def test_with_swapped_buttons_a_left_press_is_sent_as_the_physical_right_button():
    assert win32.button_flags(False)["left"] == (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
    assert win32.button_flags(True)["left"] == (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
    assert win32.button_flags(True)["right"] == (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
    made, recorder, _keys = desktop(swapped=True)
    made.apply(MouseCommand(ScreenPoint(10, 20), True, False, 0))
    made.apply(MouseCommand(ScreenPoint(10, 20), False, True, 0))
    made.buttons_swapped = lambda: False
    made.apply(MouseCommand(ScreenPoint(10, 20), True, False, 0))
    made.release_all()
    flags = [[event.mi.dwFlags & BUTTONS for event in call] for call in recorder.calls]
    assert flags == [
        [0, MOUSEEVENTF_RIGHTDOWN],
        [0, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_LEFTDOWN],
        [0, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP],
        [MOUSEEVENTF_LEFTUP],
    ], "a button held across a change of the setting is lifted with the flag it was pressed with"


@pytest.mark.parametrize(
    ("lines", "ticks", "data"),
    [(3, 1, 40), (3, -3, -120), (1, 2, 240), (7, 1, 17), (0, 1, 120), (WHEEL_PAGESCROLL, -2, -240), (200, 1, 120)],
)
def test_the_wheel_scrolls_one_line_per_tick_at_the_commanded_point(lines, ticks, data):
    made, recorder, _keys = desktop(lines=lines)
    made.apply(MouseCommand(ScreenPoint(10, 21), False, False, ticks))
    move, wheel = recorder.inputs
    assert wheel.mi.dwFlags == POINTER | MOUSEEVENTF_WHEEL
    assert wheel.mi.mouseData == data
    assert lands_on(FOUR_K, wheel) == lands_on(FOUR_K, move) == FOUR_K.to_physical(ScreenPoint(10, 21))
    assert line_delta(3) * 3 == 120


def test_every_input_of_a_drag_carries_the_tag():
    made, recorder, _keys = desktop(lines=3)
    for step in range(10):
        made.apply(MouseCommand(ScreenPoint(100 + step, 100), step < 9, step == 4, 1 if step == 5 else 0))
    made.release_all()
    assert len(recorder.inputs) == 10 + 2 + 2 + 1
    assert all(event.mi.dwExtraInfo == DEXTER_INPUT_TAG for event in recorder.inputs)
    assert all(event.type == INPUT_MOUSE for event in recorder.inputs)
    assert mouse_input(1, 2, MOUSEEVENTF_MOVE).mi.dwExtraInfo == DEXTER_INPUT_TAG


def test_release_all_lifts_held_buttons_at_the_last_commanded_point_and_releases_keys():
    made, recorder, keys = desktop()
    made.apply(MouseCommand(ScreenPoint(300, 400), True, True, 0))
    with made.keyboard.pressed(["shift"]):
        made.release_all()
        assert made.keyboard.held_keys == []
    up = recorder.calls[-1]
    assert [event.mi.dwFlags & BUTTONS for event in up] == [MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP]
    assert all(lands_on(FOUR_K, event) == FOUR_K.to_physical(ScreenPoint(300, 400)) for event in up)
    assert (made.left_down, made.right_down) == (False, False)
    assert keys.log[-1] == ("release", Key.shift)
    calls = len(recorder.calls)
    made.release_all()
    assert len(recorder.calls) == calls


def test_release_all_releases_keys_even_when_the_mouse_send_fails():
    made, recorder, keys = desktop()
    made.apply(MouseCommand(ScreenPoint(1, 1), True, False, 0))
    recorder.fail = True
    with made.keyboard.pressed(["ctrl"]), pytest.raises(OSError, match="SendInput"):
        made.release_all()
    assert made.keyboard.held_keys == []
    assert keys.log[-1][0] == "release"
    assert made.left_down


def test_a_failed_send_keeps_the_button_state():
    made, recorder, _keys = desktop()
    recorder.fail = True
    with pytest.raises(OSError, match="SendInput"):
        made.apply(MouseCommand(ScreenPoint(5, 5), True, False, 0))
    assert not made.left_down
    recorder.fail = False
    made.apply(MouseCommand(ScreenPoint(5, 5), True, False, 0))
    assert [event.mi.dwFlags & BUTTONS for event in recorder.inputs] == [0, MOUSEEVENTF_LEFTDOWN]


def test_apply_and_release_all_from_two_threads_never_lose_an_up_edge():
    made, recorder, _keys = desktop()
    stop = threading.Event()

    def release() -> None:
        while not stop.is_set():
            made.release_all()

    releaser = threading.Thread(target=release)
    releaser.start()
    for step in range(300):
        made.apply(MouseCommand(ScreenPoint(step, step), step % 2 == 0, False, 0))
    stop.set()
    releaser.join(5)
    made.release_all()
    edges = [event.mi.dwFlags & BUTTONS for event in recorder.inputs if event.mi.dwFlags & BUTTONS]
    assert edges
    assert edges[::2] == [MOUSEEVENTF_LEFTDOWN] * len(edges[::2])
    assert edges[1::2] == [MOUSEEVENTF_LEFTUP] * len(edges[1::2])
    assert len(edges) % 2 == 0


def test_keys_and_text_go_to_the_keyboard():
    made, _recorder, keys = desktop()
    made.type_text("hello")
    made.press_keys(["ctrl", "a"])
    assert keys.log[0] == ("type", "hello")
    assert [action for action, _key in keys.log[1:]] == ["press", "press", "release", "release"]


def test_the_display_is_the_primary_monitor_in_units():
    made, _recorder, _keys = desktop(MULTI)
    assert made.display_rects() == (Rect(0, 0, 2194, 1234),)


# Windows


def raw_window(**changes) -> RawWindow:
    fields = {
        "hwnd": 42,
        "title": "Untitled - Notepad",
        "class_name": "Notepad",
        "ex_style": 0,
        "visible": True,
        "iconic": False,
        "cloaked": False,
        "monitor": 7,
        "bounds": Rect(-10, 100, 1000, 700),
        "image": r"C:\Windows\System32\notepad.exe",
    }
    fields.update(changes)
    return RawWindow(**fields)


def test_only_visible_normal_windows_on_the_primary_monitor_are_listed():
    assert shown_window(raw_window(), 7, None)
    for changes in (
        {"visible": False},
        {"iconic": True},
        {"cloaked": True},
        {"monitor": 8},
        {"monitor": None},
        {"bounds": None},
        {"ex_style": win32.WS_EX_TOOLWINDOW},
        {"ex_style": win32.WS_EX_NOACTIVATE},
        {"class_name": "Shell_TrayWnd"},
        {"class_name": "Progman"},
    ):
        assert not shown_window(raw_window(**changes), 7, None), changes
    assert not shown_window(raw_window(hwnd=99), 7, 99)


def test_a_window_is_listed_in_units_clipped_to_the_display_with_its_exe_as_owner():
    info = window_info(raw_window(), FOUR_K)
    assert (info.id, info.owner, info.title) == (42, "notepad", "Untitled - Notepad")
    assert info.rect == Rect(0, 58, 565, 399)
    assert info.label == "notepad - Untitled - Notepad"
    assert window_info(raw_window(image=""), FOUR_K).owner == ""


# Cursor


def test_a_monochrome_cursor_has_black_white_transparent_and_inverting_pixels():
    and_mask = np.array([[0, 0, 1, 1]], dtype=np.uint8) * 255
    xor_mask = np.array([[0, 1, 0, 1]], dtype=np.uint8) * 255
    mask = np.zeros((2, 4, 4), dtype=np.uint8)
    mask[0, :, :3] = and_mask[0][:, None]
    mask[1, :, :3] = xor_mask[0][:, None]
    sprite = monochrome_sprite(mask, (1, 0))
    assert sprite.bgra[0, :, 3].tolist() == [255, 255, 0, 0]
    assert sprite.bgra[0, :, 0].tolist() == [0, 255, 0, 0]
    assert sprite.invert[0].tolist() == [False, False, False, True]
    assert sprite.hotspot == (1, 0)
    frame = np.full((1, 4, 4), 100, dtype=np.uint8)
    paint_cursor(frame, sprite, 0, 0)
    assert frame[0, :, 0].tolist() == [0, 255, 100, 155]


def test_a_colour_cursor_uses_its_alpha_or_else_its_mask():
    color = np.zeros((2, 2, 4), dtype=np.uint8)
    color[..., 2] = 200
    color[0, 0, 3] = 255
    sprite = color_sprite(color, None, (0, 0))
    assert sprite.bgra[..., 3].tolist() == [[255, 0], [0, 0]]
    assert not sprite.invert.any()
    no_alpha = np.zeros((2, 2, 4), dtype=np.uint8)
    no_alpha[0, :, 2] = 200
    mask = np.zeros((2, 2, 4), dtype=np.uint8)
    mask[:, 1, :3] = 255
    sprite = color_sprite(no_alpha, mask, (0, 0))
    assert sprite.bgra[..., 3].tolist() == [[255, 0], [255, 0]]
    assert sprite.invert.tolist() == [[False, True], [False, False]]


def test_painting_blends_by_alpha_and_clips_at_the_frame_edges():
    bgra = np.zeros((3, 3, 4), dtype=np.uint8)
    bgra[..., 1] = 255
    bgra[..., 3] = 128
    sprite = CursorSprite(bgra, np.zeros((3, 3), dtype=bool), (1, 1))
    frame = np.zeros((4, 4, 4), dtype=np.uint8)
    frame[..., 1] = 100
    paint_cursor(frame, sprite, 2, -1)
    assert frame[0, 2, 1] == round((255 * 128 + 100 * 127) / 255)
    assert frame[2, 2, 1] == 100
    assert frame[0, 1, 1] == 100
    assert frame[1, 3, 1] == frame[0, 2, 1]
    untouched = frame.copy()
    paint_cursor(frame, sprite, 10, 10)
    paint_cursor(frame, sprite, -3, -3)
    assert np.array_equal(frame, untouched)


def test_a_scaled_sprite_keeps_its_hotspot_in_proportion():
    bgra = np.full((56, 56, 4), 255, dtype=np.uint8)
    sprite = CursorSprite(bgra, np.zeros((56, 56), dtype=bool), (28, 14))
    scaled = scale_sprite(sprite, 1 / 1.75, 1 / 1.75)
    assert scaled.bgra.shape == (32, 32, 4)
    assert scaled.invert.shape == (32, 32)
    assert scaled.hotspot == (16, 8)
    assert scale_sprite(sprite, 1.0, 1.0) is sprite


def test_the_primary_dxgi_output_is_found_in_the_output_list():
    listed = (
        "Device[0] Output[0]: Res:(1920, 1080) Rot:0 Primary:False\n"
        "Device[1] Output[0]: Res:(1920, 1080) Rot:0 Primary:False\n"
        "Device[1] Output[1]: Res:(3840, 2160) Rot:0 Primary:True\n"
    )
    assert primary_output(listed) == (1, 1)
    with pytest.raises(RuntimeError, match="no primary output"):
        primary_output("Device[0] Output[0]: Res:(1920, 1080) Rot:0 Primary:False\n")


# The stream, with fake grabbers


class FakeGrabber:
    name = "fake"

    def __init__(self, frames: list, primary: Rect) -> None:
        self.frames = frames
        self.primary = primary
        self.closed = False
        self.grabs = 0

    def grab(self):
        self.grabs += 1
        item = self.frames.pop(0) if self.frames else None
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item()
        return item


def screen(value: int, units: Units = FOUR_K) -> np.ndarray:
    return np.full((units.primary.h // 40, units.primary.w // 40, 4), value, dtype=np.uint8)


SMALL = Units(1.75, Rect(0, 0, 96, 54), Rect(0, 0, 96, 54))


def small_screen(value: int) -> np.ndarray:
    return np.full((54, 96, 4), value, dtype=np.uint8)


class Grabbers:
    def __init__(self, *scripts: list) -> None:
        self.scripts = list(scripts)
        self.opened: list[FakeGrabber] = []

    def __call__(self, primary: Rect) -> FakeGrabber:
        if not self.scripts:
            raise RuntimeError("no more grabbers")
        script = self.scripts.pop(0)
        if isinstance(script, BaseException):
            raise script
        grabber = FakeGrabber(script, primary)
        grabber.close = lambda grabber=grabber: setattr(grabber, "closed", True)
        self.opened.append(grabber)
        return grabber


@pytest.fixture
def quick_restarts(monkeypatch):
    monkeypatch.setattr(capture, "START_WAITS_S", (0.0, 0.01, 0.01))
    monkeypatch.setattr(capture, "START_JITTER_S", 0.0)


def stream_of(grabbers: Grabbers, cursor=None) -> WinScreenStream:
    return WinScreenStream(SMALL, fps=200.0, open_grabber=grabbers, read_cursor=lambda: cursor)


def wait_for(condition, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


def test_the_stream_keeps_the_last_pixels_while_the_screen_is_unchanged():
    grabbers = Grabbers([small_screen(1), None, None, small_screen(2)])
    stream = stream_of(grabbers)
    stream.start(SMALL.logical)
    first = stream.shot()
    assert first.pixels[0, 0, 0] in (1, 2)
    assert wait_for(lambda: stream.shot().pixels[0, 0, 0] == 2)
    assert wait_for(lambda: stream.shot().number > 4)
    frame = stream.latest()
    assert frame.display == SMALL.logical
    assert frame.pixels.shape == (54, 96, 4)
    stream.check()
    stream.stop()
    stream.stop()
    assert grabbers.opened[0].closed
    with pytest.raises(RuntimeError, match="not started"):
        stream.shot()


def test_only_the_primary_display_can_be_streamed():
    stream = stream_of(Grabbers([small_screen(1)]))
    with pytest.raises(ValueError, match="only the primary display"):
        stream.start(Rect(0, 0, 10, 10))


def test_a_failing_grab_restarts_the_grabber_and_notes_why(quick_restarts):
    ended = capture.StreamEndedBySystem("the GDI screen grab failed: secure desktop")
    grabbers = Grabbers([small_screen(1), ended], [small_screen(3)])
    stream = stream_of(grabbers)
    stream.start(SMALL.logical)
    assert wait_for(lambda: stream.restarts())
    (restart,) = stream.restarts()
    assert restart.ended_by_system
    assert "secure desktop" in restart.reason
    assert restart.shown().startswith("screen capture restarted after the system ended it, in ")
    assert wait_for(lambda: stream.shot().pixels[0, 0, 0] == 3)
    assert grabbers.opened[0].closed
    stream.stop()
    assert grabbers.opened[1].closed


def test_a_grabber_that_will_not_restart_loses_the_capture(quick_restarts):
    grabbers = Grabbers([small_screen(1), RuntimeError("device removed")], RuntimeError("no output"))
    stream = stream_of(grabbers)
    stream.start(SMALL.logical)
    assert wait_for(lambda: stream.run.failure is not None)
    with pytest.raises(CaptureLost, match="screen capture lost: the grabber failed with device removed"):
        stream.check()
    with pytest.raises(CaptureLost, match="no output"):
        stream.shot()
    assert stream.restarts() == ()
    stream.stop()


def test_a_stalled_grab_is_noted_as_a_system_restart(monkeypatch):
    monkeypatch.setattr(capture, "CAPTURE_STALL_S", 0.05)

    def slow() -> np.ndarray:
        time.sleep(0.2)
        return small_screen(5)

    grabbers = Grabbers([small_screen(1), slow])
    stream = stream_of(grabbers)
    stream.start(SMALL.logical)
    assert wait_for(lambda: stream.restarts())
    (restart,) = stream.restarts()
    assert restart.ended_by_system
    assert "stalled" in restart.reason
    stream.stop()


def test_a_reader_waits_through_a_stall_and_gets_the_frame_after_it(monkeypatch):
    monkeypatch.setattr(capture, "CAPTURE_STALL_S", 0.05)
    release = threading.Event()

    def stuck() -> np.ndarray:
        release.wait(5)
        return small_screen(9)

    stream = stream_of(Grabbers([small_screen(1), stuck]))
    stream.start(SMALL.logical)
    time.sleep(0.15)
    threading.Timer(0.1, release.set).start()
    assert stream.shot().pixels[0, 0, 0] == 9
    stream.stop()


def test_a_start_with_no_grabber_fails_with_the_reason():
    stream = stream_of(Grabbers(RuntimeError("DXGI and GDI are both unavailable")))
    with pytest.raises(RuntimeError, match="screen capture did not start: RuntimeError: DXGI and GDI"):
        stream.start(SMALL.logical)
    assert stream.run is None


def test_a_grabber_that_sees_a_new_screen_size_loses_the_capture_without_a_restart(quick_restarts):
    changed = capture.ScreenChanged("the DXGI frame is 1920x1080, but the stream expects 96x54")
    grabbers = Grabbers([small_screen(1), changed], [small_screen(3)])
    stream = stream_of(grabbers)
    stream.start(SMALL.logical)
    assert wait_for(lambda: stream.run.failure is not None)
    with pytest.raises(CaptureLost, match="1920x1080.*start a new session"):
        stream.shot()
    assert len(grabbers.opened) == 1, "a restart would grab the old rect again"
    assert stream.restarts() == ()
    stream.stop()
    assert grabbers.opened[0].closed


def test_a_restart_that_meets_a_new_screen_size_does_not_retry(quick_restarts):
    changed = capture.ScreenChanged("the DXGI primary output is 1920x1080, but the stream expects 96x54")
    grabbers = Grabbers([small_screen(1), RuntimeError("access lost")], changed, [small_screen(3)])
    stream = stream_of(grabbers)
    stream.start(SMALL.logical)
    assert wait_for(lambda: stream.run.failure is not None)
    with pytest.raises(CaptureLost, match="start a new session"):
        stream.shot()
    assert len(grabbers.scripts) == 1
    stream.stop()


def test_a_changed_scale_or_layout_ends_the_stream_and_fails_a_start():
    changes = [*[None] * 20, "the screen changed from A to B"]
    stream = WinScreenStream(
        SMALL,
        fps=200.0,
        open_grabber=Grabbers([small_screen(1)] * 50),
        read_cursor=lambda: None,
        screen_change=lambda: changes.pop(0) if len(changes) > 1 else changes[0],
    )
    stream.start(SMALL.logical)
    assert wait_for(lambda: stream.run.failure is not None)
    with pytest.raises(CaptureLost, match="from A to B; start a new session"):
        stream.check()
    stream.stop()
    stale = WinScreenStream(
        SMALL, fps=200.0, open_grabber=Grabbers([small_screen(1)]), screen_change=lambda: "the screen changed"
    )
    with pytest.raises(RuntimeError, match="did not start: ScreenChanged: the screen changed"):
        stale.start(SMALL.logical)


def test_a_failing_screen_check_does_not_end_the_stream():
    def broken() -> str | None:
        raise OSError("GetMonitorInfoW failed")

    stream = WinScreenStream(
        SMALL, fps=200.0, open_grabber=Grabbers([small_screen(1)]), read_cursor=lambda: None, screen_change=broken
    )
    stream.start(SMALL.logical)
    assert wait_for(lambda: stream.shot().number > 3)
    stream.check()
    stream.stop()


def test_the_screen_change_check_compares_a_fresh_reading(monkeypatch):
    now = detect_units()
    assert capture.screen_change(now) is None
    assert now.mode == "logical"
    assert capture.screen_change(detect_units("physical")) is None
    smaller = Units(now.scale, Rect(0, 0, 1920, 1080), now.virtual)
    assert "the screen changed from 1920x1080 px" in capture.screen_change(smaller)
    rescaled = Units(now.scale + 0.25, now.primary, now.virtual)
    assert capture.screen_change(rescaled) is not None


class FakeCamera:
    def __init__(self, width: int = 96, height: int = 54) -> None:
        self.width, self.height = width, height
        self.frame: np.ndarray | None = None
        self.released = 0

    def grab(self) -> np.ndarray | None:
        return self.frame

    def release(self) -> None:
        self.released += 1


@pytest.fixture
def one_camera(monkeypatch):
    """dxcam as it behaves: create() returns the existing camera for an output until it is released."""
    camera = FakeCamera()
    fake = type(sys)("dxcam")
    fake.output_info = lambda: "Device[0] Output[0]: Res:(96, 54) Rot:0 Primary:True"
    fake.create = lambda **options: camera
    monkeypatch.setitem(sys.modules, "dxcam", fake)
    return camera


def test_a_dxgi_frame_of_another_size_means_the_screen_changed(one_camera):
    grabber = capture.DxgiGrabber(SMALL.primary)
    assert grabber.grab() is None
    one_camera.frame = small_screen(4)
    assert grabber.grab()[0, 0, 0] == 4
    one_camera.frame = np.zeros((1080, 1920, 4), dtype=np.uint8)
    with pytest.raises(capture.ScreenChanged, match="1920x1080"):
        grabber.grab()
    grabber.close()


def test_a_dxgi_output_of_another_size_is_not_hidden_by_the_gdi_fallback(one_camera, monkeypatch):
    monkeypatch.setattr(capture, "GdiGrabber", lambda primary: pytest.fail("GDI would grab the stale rect"))
    with pytest.raises(capture.ScreenChanged, match="96x54, but the stream expects 3840x2160"):
        capture.open_grabber(FOUR_K.primary, "auto")
    assert one_camera.released == 1


def test_a_camera_held_by_a_stuck_thread_is_not_shared_with_a_new_run(one_camera, monkeypatch):
    monkeypatch.setattr(capture, "GdiGrabber", lambda primary: "gdi")
    stuck = capture.DxgiGrabber(SMALL.primary)
    with pytest.raises(RuntimeError, match="still holds the camera"):
        capture.DxgiGrabber(SMALL.primary)
    assert capture.open_grabber(SMALL.primary, "auto") == "gdi"
    with pytest.raises(RuntimeError, match="still holds the camera"):
        capture.open_grabber(SMALL.primary, "dxgi")
    assert one_camera.released == 0, "the stuck thread's camera is never released by another run"
    stuck.close()
    fresh = capture.DxgiGrabber(SMALL.primary)
    assert fresh.camera is one_camera
    fresh.close()


def test_a_cursor_that_cannot_be_read_leaves_frames_without_one():
    def broken():
        raise OSError("GetIconInfo failed")

    stream = WinScreenStream(SMALL, fps=200.0, open_grabber=Grabbers([small_screen(1)]), read_cursor=broken)
    stream.start(SMALL.logical)
    assert stream.shot().cursor is None
    stream.stop()


# The frame source


class StillStream:
    def __init__(self, shot: Shot) -> None:
        self.held = shot
        self.started: list[Rect] = []
        self.stopped = False

    def start(self, display: Rect) -> None:
        self.started.append(display)

    def shot(self) -> Shot:
        return self.held

    def check(self) -> None:
        return None

    def stop(self) -> None:
        self.stopped = True

    def restarts(self) -> tuple:
        return ()


def cursor_at(px: int, py: int, size: int = 14) -> CursorSnapshot:
    bgra = np.zeros((size, size, 4), dtype=np.uint8)
    bgra[..., 2] = 255
    bgra[..., 3] = 255
    sprite = CursorSprite(bgra, np.zeros((size, size), dtype=bool), (0, 0))
    return CursorSnapshot(sprite, px, py)


def test_newest_sends_one_pixel_per_unit_with_the_cursor_where_it_was():
    pixels = np.zeros((2160, 3840, 4), dtype=np.uint8)
    pixels[..., 1] = 160
    shot = Shot(pixels, cursor_at(*FOUR_K.to_physical(ScreenPoint(1000, 600)), size=28), 0.0, 1)
    source = WinFrameSource(FOUR_K, stream=StillStream(shot))
    source.start(FOUR_K.logical)
    for rect in (Rect(341, 126, 1512, 982), FOUR_K.logical, Rect(900, 500, 300, 200)):
        image = Image.open(io.BytesIO(source.newest(rect))).convert("RGB")
        assert image.size == (rect.w, rect.h)
        red = image.getpixel((1000 - rect.x + 8, 600 - rect.y + 8))
        green = image.getpixel((1000 - rect.x - 20, 600 - rect.y - 20))
        assert red == pytest.approx((255, 0, 0), abs=40), rect
        assert green == pytest.approx((0, 160, 0), abs=40), rect
    assert pixels[1050, 1750, 2] == 0, "the shared frame is never painted"
    source.stop()
    assert source.stream.stopped


def test_newest_in_physical_units_needs_no_resize_and_still_copies():
    physical = Units(1.0, Rect(0, 0, 400, 300), Rect(0, 0, 400, 300))
    pixels = np.zeros((300, 400, 4), dtype=np.uint8)
    shot = Shot(pixels, cursor_at(50, 60, size=10), 0.0, 1)
    source = WinFrameSource(physical, stream=StillStream(shot))
    view = source.view(shot, Rect(40, 50, 100, 100))
    assert view.shape == (100, 100, 4)
    assert tuple(view[15, 15, :3]) == (0, 0, 255)
    assert not pixels.any()
    assert source.view(shot, Rect(0, 0, 400, 300)).shape == (300, 400, 4)


def test_a_view_resized_by_pillow_is_writable_so_the_cursor_can_be_painted():
    pixels = np.zeros((2160, 3840, 4), dtype=np.uint8)
    shot = Shot(pixels, cursor_at(*FOUR_K.to_physical(ScreenPoint(100, 100)), size=28), 0.0, 1)
    source = WinFrameSource(FOUR_K, stream=StillStream(shot))
    source.resize = capture.resize_pixels
    assert not capture.resize_pixels(pixels[:8, :8], 4, 4).flags.writeable
    view = source.view(shot, Rect(0, 0, 400, 300))
    assert view.shape == (300, 400, 4)
    assert view[108, 108, 2] > 200
    assert not pixels.any()


def test_without_opencv_the_view_is_resized_with_pillow(monkeypatch):
    monkeypatch.setitem(sys.modules, "cv2", None)
    resize = capture.area_resize()
    assert resize is capture.resize_pixels
    assert resize(np.zeros((175, 350, 4), dtype=np.uint8), 200, 100).shape == (100, 200, 4)


# Read-only checks of this machine. They read the screen and the cursor but never send input.


def test_this_process_is_per_monitor_dpi_aware():
    ensure_dpi_aware()
    ensure_dpi_aware()
    assert win32.per_monitor_aware()


def test_the_detected_units_describe_the_primary_monitor():
    units = detect_units()
    assert (units.primary.x, units.primary.y) == (0, 0)
    assert units.logical.w <= units.primary.w
    assert units.virtual.w >= units.primary.w
    physical = detect_units("physical")
    assert physical.logical == Rect(0, 0, physical.primary.w, physical.primary.h)
    assert 0 <= win32.wheel_lines() <= WHEEL_PAGESCROLL


def test_the_real_desktop_lists_windows_and_reads_the_cursor_without_sending_input():
    def refuse(inputs: list) -> int:
        raise AssertionError("no input may be sent")

    made = WinDesktop(send=refuse, keyboard=FakeKeyboard())
    display = made.display_rects()[0]
    for window in made.list_windows():
        assert window.rect.w >= 100
        assert window.rect.h >= 100
        assert display.x <= window.rect.x
        assert window.rect.x + window.rect.w <= display.x + display.w
    assert isinstance(made.position(), ScreenPoint)
    made.release_all()


@pytest.mark.skipif(
    os.environ.get("DEXTER_WINDOWS_LIVE") != "1", reason="moves the real mouse; set DEXTER_WINDOWS_LIVE=1"
)
def test_live_moves_round_trip_through_the_real_cursor():
    made = WinDesktop(keyboard=FakeKeyboard())
    display = made.display_rects()[0]
    start = made.position()
    try:
        for point in (ScreenPoint(0, 0), ScreenPoint(display.w - 1, display.h - 1), ScreenPoint(display.w // 3, 7)):
            made.apply(MouseCommand(point, False, False, 0))
            time.sleep(0.05)
            moved = made.position()
            assert abs(moved.x - point.x) <= 1, (point, moved)
            assert abs(moved.y - point.y) <= 1, (point, moved)
    finally:
        made.apply(MouseCommand(start, False, False, 0))


@pytest.mark.skipif(
    os.environ.get("DEXTER_WINDOWS_LIVE") != "1", reason="captures the real screen; set DEXTER_WINDOWS_LIVE=1"
)
def test_live_capture_sends_jpegs_of_the_view_size():
    units = detect_units()
    source = WinFrameSource(units)
    source.start(units.logical)
    try:
        rect = Rect(0, 0, min(1512, units.logical.w), min(982, units.logical.h))
        assert Image.open(io.BytesIO(source.newest(rect))).size == (rect.w, rect.h)
        source.check()
    finally:
        source.stop()
