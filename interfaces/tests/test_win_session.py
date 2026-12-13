"""A whole pointer action on Windows without the model: ThinSession, WinDesktop and WinFrameSource against the fake server.

Input goes to a recorder and is never sent. The frames come from the real screen, read only.
"""

import ctypes
import io
import sys
import threading

import pytest
from PIL import Image

if sys.platform != "win32":
    pytest.skip("the Windows desktop runs on Windows only", allow_module_level=True)

from interfaces.tests.fakes import FakeSessionServer, release_after_first_image, wait_until
from vla_client.keys import PynputKeyboard
from vla_client.screen import ScreenPoint
from vla_client.session import FixedEndpoint, Phase, PointerHow, ThinSession
from vla_client.win import DEXTER_INPUT_TAG, WinDesktop, WinFrameSource
from vla_client.win.win32 import (
    INPUT,
    INPUT_MOUSE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
)
from vla_protocol import ObsMessage, Platform, Rect, WarmupMessage

POINTER = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
# The largest view the server's fit gives, placed inside even a 1280 x 720 logical display.
VIEW = Rect(10, 10, 1260, 700)


class Recorder:
    def __init__(self) -> None:
        self.inputs: list[INPUT] = []
        self.lock = threading.Lock()

    def __call__(self, inputs: list) -> int:
        with self.lock:
            for event in inputs:
                copied = INPUT()
                ctypes.memmove(ctypes.byref(copied), ctypes.byref(event), ctypes.sizeof(INPUT))
                self.inputs.append(copied)
        return len(inputs)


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


class RecordingSource(WinFrameSource):
    """The real frame source, noting each rect it was asked for and the JPEG it gave."""

    def __init__(self, units) -> None:
        super().__init__(units)
        self.given: list[tuple[Rect, bytes]] = []

    def newest(self, rect: Rect) -> bytes:
        jpeg = super().newest(rect)
        self.given.append((rect, jpeg))
        return jpeg


def logical_point(desktop: WinDesktop, event: INPUT) -> ScreenPoint:
    """The logical unit an absolute event reaches, if Windows truncates normalized * span / 65536."""
    virtual = desktop.units.virtual
    px = virtual.x + event.mi.dx * virtual.w // 65536
    py = virtual.y + event.mi.dy * virtual.h // 65536
    return desktop.units.to_logical(px, py)


def test_a_scripted_press_and_release_reaches_sendinput_tagged_and_the_server_gets_view_sized_jpegs():
    recorder, keyboard = Recorder(), FakeKeyboard()
    desktop = WinDesktop(send=recorder, keyboard=keyboard)
    desktop.buttons_swapped = lambda: False
    display = desktop.display_rects()[0]
    assert display.x == 0
    assert display.y == 0
    assert VIEW.x + VIEW.w <= display.w
    assert VIEW.y + VIEW.h <= display.h
    with FakeSessionServer(on_message=release_after_first_image()) as server:
        source = RecordingSource(desktop.units)
        session = ThinSession(FixedEndpoint(server.url, "k"), desktop, source, Platform.WINDOWS, "0.1.0")
        session.open()
        try:
            assert wait_until(lambda: session.state().phase is Phase.READY, 30), session.state().shown()
            end = session.play_pointer("click the button", VIEW, 15.0, threading.Event())
        finally:
            session.close()
    assert end.how is PointerHow.RELEASED

    messages = server.connections[0].received
    assert messages[0].platform.value == "windows"
    sent = [m.jpeg for m in messages if isinstance(m, WarmupMessage | ObsMessage) and m.jpeg is not None]
    assert any(isinstance(m, WarmupMessage) for m in messages)
    assert any(isinstance(m, ObsMessage) and m.jpeg is not None for m in messages)
    assert set(sent) <= {jpeg for _, jpeg in source.given}
    for rect, jpeg in source.given:
        assert Image.open(io.BytesIO(jpeg)).size == (rect.w, rect.h), rect
    assert VIEW in {rect for rect, _ in source.given}

    events = recorder.inputs
    assert events, "the play moved the pointer"
    assert all(event.type == INPUT_MOUSE for event in events)
    assert all(event.mi.dwExtraInfo == DEXTER_INPUT_TAG for event in events)
    assert all(event.mi.dwFlags & POINTER == POINTER for event in events)
    assert not any(
        event.mi.dwFlags & (MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_RIGHTUP | MOUSEEVENTF_WHEEL) for event in events
    )
    edges = [event for event in events if event.mi.dwFlags & (MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP)]
    assert [bool(event.mi.dwFlags & MOUSEEVENTF_LEFTDOWN) for event in edges] == [True, False]
    centre = ScreenPoint(VIEW.x + VIEW.w // 2, VIEW.y + VIEW.h // 2)
    for event in events:
        point = logical_point(desktop, event)
        assert VIEW.x <= point.x < VIEW.x + VIEW.w, point
        assert VIEW.y <= point.y < VIEW.y + VIEW.h, point
    for edge in edges:
        point = logical_point(desktop, edge)
        assert abs(point.x - centre.x) <= 2, point
        assert abs(point.y - centre.y) <= 2, point
    assert desktop.left_down is False
    assert not keyboard.log
