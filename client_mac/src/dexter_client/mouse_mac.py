import time
from collections.abc import Callable

import Quartz

from dexter_client.config import DRAG_HOLD_S, DRAG_STEP_S, MAX_CLICK_COUNT
from dexter_client.mouse import ButtonName, drag_path
from vla_client.screen import ScreenPoint

BUTTON_EVENTS = {
    "left": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft),
    "right": (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight),
}


def mouse_event(event_type: int, at: ScreenPoint, button: int, click_state: int = 0):
    event = Quartz.CGEventCreateMouseEvent(None, event_type, (at.x, at.y), button)
    if click_state:
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, click_state)
    return event


def post_event(event) -> None:
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


class MacMouse:
    def __init__(
        self, post: Callable[[object], None] = post_event, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self.post = post
        self.sleep = sleep

    def move(self, to: ScreenPoint) -> None:
        self.post(mouse_event(Quartz.kCGEventMouseMoved, to, Quartz.kCGMouseButtonLeft))

    def click(self, at: ScreenPoint, button: ButtonName, count: int) -> None:
        if not 1 <= count <= MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {MAX_CLICK_COUNT}")
        down, up, number = BUTTON_EVENTS[button]
        self.move(at)
        for click_state in range(1, count + 1):
            self.post(mouse_event(down, at, number, click_state))
            self.post(mouse_event(up, at, number, click_state))

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None:
        self.move(start)
        self.post(mouse_event(Quartz.kCGEventLeftMouseDown, start, Quartz.kCGMouseButtonLeft, 1))
        last = start
        try:
            self.sleep(DRAG_HOLD_S)
            for point in drag_path(start, end):
                self.post(mouse_event(Quartz.kCGEventLeftMouseDragged, point, Quartz.kCGMouseButtonLeft))
                last = point
                self.sleep(DRAG_STEP_S)
        finally:
            self.post(mouse_event(Quartz.kCGEventLeftMouseUp, last, Quartz.kCGMouseButtonLeft, 1))
