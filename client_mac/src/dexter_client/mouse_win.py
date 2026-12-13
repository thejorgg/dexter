import time
from collections.abc import Callable

from dexter_client.config import DRAG_HOLD_S, DRAG_STEP_S, MAX_CLICK_COUNT
from dexter_client.mouse import ButtonName, drag_path
from vla_client.screen import ScreenPoint
from vla_client.win import WinDesktop
from vla_client.win.win32 import (
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_VIRTUALDESK,
    button_flags,
    buttons_swapped,
    mouse_input,
)

AT_POINT = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK


class WinMouse:
    """The MCP's click, drag and move, sent with SendInput in the desktop's units and tagged as Dexter's own input.

    Every event carries an absolute move to its point, so a press lands where it was aimed even if the cursor moved in
    between. Windows has no click-state field: it sees a double click from two presses close in time and place.
    Buttons are logical, as on macOS: with the user's buttons swapped, "left" is sent as the physical right button.
    """

    def __init__(
        self,
        desktop: WinDesktop,
        sleep: Callable[[float], None] = time.sleep,
        swapped: Callable[[], bool] = buttons_swapped,
    ) -> None:
        self.units = desktop.units
        self.send = desktop.send
        self.sleep = sleep
        self.swapped = swapped

    def event(self, at: ScreenPoint, flags: int = 0):
        nx, ny = self.units.absolute(*self.units.to_physical(at))
        return mouse_input(nx, ny, AT_POINT | flags)

    def post(self, *inputs) -> None:
        sent = self.send(list(inputs))
        if sent != len(inputs):
            raise OSError(
                f"Windows took {sent} of {len(inputs)} mouse events. Input into a program that runs as administrator "
                "is dropped, and so is all input while the lock screen or a UAC prompt is up."
            )

    def move(self, to: ScreenPoint) -> None:
        self.post(self.event(to))

    def click(self, at: ScreenPoint, button: ButtonName, count: int) -> None:
        if not 1 <= count <= MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {MAX_CLICK_COUNT}")
        down, up = button_flags(self.swapped())[button]
        presses = [event for _ in range(count) for event in (self.event(at, down), self.event(at, up))]
        self.post(self.event(at), *presses)

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None:
        down, up = button_flags(self.swapped())["left"]
        self.post(self.event(start), self.event(start, down))
        last = start
        try:
            self.sleep(DRAG_HOLD_S)
            for point in drag_path(start, end):
                self.post(self.event(point))
                last = point
                self.sleep(DRAG_STEP_S)
        finally:
            self.post(self.event(last, up))
