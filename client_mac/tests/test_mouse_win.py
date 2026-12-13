import pytest

pytest.importorskip("msvcrt")

from types import SimpleNamespace

from dexter_client.config import DRAG_STEPS
from dexter_client.mouse_win import WinMouse
from vla_client.screen import ScreenPoint
from vla_client.win.coords import Units as WinUnits
from vla_client.win.win32 import (
    DEXTER_INPUT_TAG,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
)
from vla_protocol import Rect

SCALE = 1.75
AT_POINT = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
BUTTONS = MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP | MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_RIGHTUP


class Units:
    """Logical units at 175 %, and a made-up absolute scale that is easy to read back."""

    def to_physical(self, point: ScreenPoint) -> tuple[int, int]:
        return round(point.x * SCALE), round(point.y * SCALE)

    def absolute(self, px: int, py: int) -> tuple[int, int]:
        return px * 10, py * 10


class Recorder:
    def __init__(self, fail_on_call: int | None = None, short_on_call: int | None = None) -> None:
        self.calls: list[list] = []
        self.fail_on_call = fail_on_call
        self.short_on_call = short_on_call

    def __call__(self, inputs: list) -> int:
        self.calls.append(list(inputs))
        if len(self.calls) == self.fail_on_call:
            raise OSError("SendInput failed")
        if len(self.calls) == self.short_on_call:
            return 0
        return len(inputs)

    @property
    def events(self) -> list:
        return [event for call in self.calls for event in call]


def recorded(swapped: bool = False, **kwargs) -> tuple[WinMouse, Recorder, list[float]]:
    send = Recorder(**kwargs)
    sleeps: list[float] = []
    return WinMouse(SimpleNamespace(units=Units(), send=send), sleeps.append, lambda: swapped), send, sleeps


def button(event) -> int:
    return event.mi.dwFlags & BUTTONS


def place(event) -> ScreenPoint:
    return ScreenPoint(round(event.mi.dx / 10 / SCALE), round(event.mi.dy / 10 / SCALE))


def test_every_event_is_an_absolute_tagged_move_to_its_point_in_physical_pixels():
    mouse, send, _ = recorded()
    mouse.move(ScreenPoint(100, 40))
    (event,) = send.events
    assert (event.mi.dx, event.mi.dy) == (1750, 700)
    assert event.mi.dwFlags == AT_POINT
    assert event.mi.dwExtraInfo == DEXTER_INPUT_TAG


def test_a_double_click_sends_the_move_and_both_presses_back_to_back_in_one_call():
    mouse, send, sleeps = recorded()
    mouse.click(ScreenPoint(40, 50), "left", 2)
    assert len(send.calls) == 1
    down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    assert [0, down, up, down, up] == [button(e) for e in send.events]
    assert {ScreenPoint(40, 50)} == {place(e) for e in send.events}
    assert all(e.mi.dwFlags & AT_POINT == AT_POINT for e in send.events)
    assert {DEXTER_INPUT_TAG} == {e.mi.dwExtraInfo for e in send.events}
    assert sleeps == []


def test_a_right_click_uses_the_right_button():
    mouse, send, _ = recorded()
    mouse.click(ScreenPoint(1, 2), "right", 1)
    assert [0, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP] == [button(e) for e in send.events]


def test_a_click_count_out_of_range_sends_nothing():
    mouse, send, _ = recorded()
    with pytest.raises(ValueError, match="between 1 and 3"):
        mouse.click(ScreenPoint(1, 2), "left", 4)
    assert send.calls == []


def test_a_drag_holds_the_left_button_along_the_path_and_lets_go_at_the_end():
    mouse, send, sleeps = recorded()
    mouse.drag(ScreenPoint(0, 0), ScreenPoint(100, 40))
    buttons = [button(e) for e in send.events]
    assert [0, MOUSEEVENTF_LEFTDOWN] == buttons[:2]
    assert [0] * DRAG_STEPS == buttons[2:-1]
    assert MOUSEEVENTF_LEFTUP == buttons[-1]
    assert ScreenPoint(100, 40) == place(send.events[-1])
    assert ScreenPoint(100, 40) == place(send.events[-2])
    assert len(sleeps) == 1 + DRAG_STEPS
    assert {DEXTER_INPUT_TAG} == {e.mi.dwExtraInfo for e in send.events}


def test_a_drag_lets_go_of_the_button_when_a_move_fails():
    mouse, send, _ = recorded(fail_on_call=3)
    with pytest.raises(OSError, match="SendInput failed"):
        mouse.drag(ScreenPoint(0, 0), ScreenPoint(100, 40))
    assert MOUSEEVENTF_LEFTUP == button(send.events[-1])
    assert place(send.events[2]) == place(send.events[-1])


def test_input_windows_drops_is_an_error():
    mouse, _, _ = recorded(short_on_call=1)
    with pytest.raises(OSError, match="took 0 of 3"):
        mouse.click(ScreenPoint(1, 2), "left", 1)


def test_with_the_real_units_a_click_lands_on_the_physical_pixel_of_its_logical_point():
    units = WinUnits(1.75, Rect(0, 0, 3840, 2160), Rect(0, 0, 3840, 2160))
    send = Recorder()
    WinMouse(SimpleNamespace(units=units, send=send), lambda seconds: None).click(ScreenPoint(1000, 500), "left", 1)
    expected = units.absolute(*units.to_physical(ScreenPoint(1000, 500)))
    assert {(e.mi.dx, e.mi.dy) for e in send.events} == {expected}
    nx, ny = expected
    assert (nx * 3840 // 65536, ny * 2160 // 65536) in {(x, y) for x in (1750, 1751) for y in (875, 876)}


def test_with_swapped_buttons_clicks_and_drags_send_the_physical_button_that_means_left():
    mouse, send, _sleeps = recorded(swapped=True)
    mouse.click(ScreenPoint(10, 10), "left", 1)
    assert [button(e) for e in send.events] == [0, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP]
    mouse, send, _sleeps = recorded(swapped=True)
    mouse.click(ScreenPoint(10, 10), "right", 1)
    assert [button(e) for e in send.events] == [0, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP]
    mouse, send, _sleeps = recorded(swapped=True)
    mouse.drag(ScreenPoint(10, 10), ScreenPoint(40, 40))
    buttons = [button(e) for e in send.events if button(e)]
    assert buttons == [MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP]
