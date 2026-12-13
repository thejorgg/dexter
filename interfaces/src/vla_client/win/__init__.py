"""The Windows desktop: SendInput for the mouse, pynput for keys, and the primary monitor in logical units."""

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import PureWindowsPath

from vla_client.config import WHEEL_DELTA
from vla_client.keys import PynputKeyboard
from vla_client.screen import MouseCommand, ScreenPoint, WindowInfo, sizeable
from vla_client.win import win32
from vla_client.win.win32 import (
    DEXTER_INPUT_TAG,
    INPUT,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_MOVE_NOCOALESCE,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    button_flags,
    ensure_dpi_aware,
    send_inputs,
)

ensure_dpi_aware()

from vla_client.win.capture import WinFrameSource, WinScreenStream  # noqa: E402
from vla_client.win.coords import Units, detect_units  # noqa: E402
from vla_protocol import Rect  # noqa: E402

__all__ = [
    "DEXTER_INPUT_TAG",
    "Units",
    "WinDesktop",
    "WinFrameSource",
    "WinScreenStream",
    "detect_units",
    "ensure_dpi_aware",
    "send_inputs",
]

log = logging.getLogger(__name__)

POINTER_FLAGS = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | MOUSEEVENTF_MOVE_NOCOALESCE
SHELL_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
HIDDEN_EX_STYLES = win32.WS_EX_TOOLWINDOW | win32.WS_EX_NOACTIVATE


def line_delta(lines: int) -> int:
    """Wheel delta for one line, so one tick scrolls one line as kCGScrollEventUnitLine does on macOS."""
    if lines <= 0 or lines > WHEEL_DELTA:
        return WHEEL_DELTA
    return max(1, round(WHEEL_DELTA / lines))


@dataclass(frozen=True)
class RawWindow:
    hwnd: int
    title: str
    class_name: str
    ex_style: int
    visible: bool
    iconic: bool
    cloaked: bool
    monitor: int | None
    bounds: Rect | None
    image: str


def shown_window(raw: RawWindow, primary_monitor: int, own_console: int | None) -> bool:
    return (
        raw.visible
        and not raw.iconic
        and not raw.cloaked
        and raw.hwnd != own_console
        and raw.monitor == primary_monitor
        and raw.bounds is not None
        and not raw.ex_style & HIDDEN_EX_STYLES
        and raw.class_name not in SHELL_CLASSES
    )


def clip(rect: Rect, bounds: Rect) -> Rect:
    left, top = max(rect.x, bounds.x), max(rect.y, bounds.y)
    right = min(rect.x + rect.w, bounds.x + bounds.w)
    bottom = min(rect.y + rect.h, bounds.y + bounds.h)
    return Rect(left, top, max(0, right - left), max(0, bottom - top))


def window_info(raw: RawWindow, units: Units) -> WindowInfo:
    if raw.bounds is None:
        raise ValueError(f"window {raw.hwnd} has no frame bounds")
    rect = clip(units.rect_to_logical(raw.bounds), units.logical)
    return WindowInfo(raw.hwnd, PureWindowsPath(raw.image).stem if raw.image else "", raw.title, rect)


def read_window(hwnd: int) -> RawWindow:
    visible = bool(win32.IsWindowVisible(hwnd))
    return RawWindow(
        hwnd=hwnd,
        title=win32.window_text(hwnd) if visible else "",
        class_name=win32.class_name(hwnd),
        ex_style=win32.ex_style(hwnd),
        visible=visible,
        iconic=bool(win32.IsIconic(hwnd)),
        cloaked=visible and win32.is_cloaked(hwnd),
        monitor=win32.MonitorFromWindow(hwnd, win32.MONITOR_DEFAULTTONULL),
        bounds=win32.frame_bounds(hwnd) if visible else None,
        image=win32.process_image(win32.window_process_id(hwnd)) if visible else "",
    )


class WinDesktop:
    def __init__(
        self,
        units: Units | None = None,
        send: Callable[[list], int] = send_inputs,
        keyboard: PynputKeyboard | None = None,
    ) -> None:
        ensure_dpi_aware()
        self.units = units if units is not None else detect_units()
        self.send = send
        self.keyboard = keyboard if keyboard is not None else PynputKeyboard()
        self.wheel_lines: Callable[[], int] = win32.wheel_lines
        self.buttons_swapped: Callable[[], bool] = win32.buttons_swapped
        self.lock = threading.Lock()
        self.left_down = False
        self.right_down = False
        # The up flag for each held button, chosen with its down flag, so a swap made while it is held cannot strand it.
        self.release_flags: dict[str, int] = {}
        self.last_commanded_point: ScreenPoint | None = None

    def display_rects(self) -> tuple[Rect, ...]:
        return (self.units.logical,)

    def list_windows(self) -> tuple[WindowInfo, ...]:
        primary, _rect = win32.primary_monitor()
        own_console = win32.GetConsoleWindow()
        shown = []
        for hwnd in win32.top_level_windows():
            try:
                raw = read_window(hwnd)
            except OSError as error:
                log.debug("Window %s could not be read: %s", hwnd, error)
                continue
            if shown_window(raw, primary, own_console):
                shown.append(window_info(raw, self.units))
        return sizeable(shown)

    def position(self) -> ScreenPoint:
        return self.units.to_logical(*win32.cursor_position())

    def pointer_input(self, point: ScreenPoint, flags: int = 0, data: int = 0) -> INPUT:
        dx, dy = self.units.absolute(*self.units.to_physical(point))
        return win32.mouse_input(dx, dy, POINTER_FLAGS | flags, data)

    def apply(self, command: MouseCommand) -> None:
        with self.lock:
            point = command.position
            inputs = [self.pointer_input(point)]
            release_flags = dict(self.release_flags)
            wanted = {"left": command.left_down, "right": command.right_down}
            held = {"left": self.left_down, "right": self.right_down}
            flags = button_flags(self.buttons_swapped()) if wanted != held else {}
            for button in ("left", "right"):
                if wanted[button] and not held[button]:
                    down, release_flags[button] = flags[button]
                    inputs.append(self.pointer_input(point, down))
                elif held[button] and not wanted[button]:
                    inputs.append(self.pointer_input(point, release_flags.pop(button, flags[button][1])))
            if command.scroll_ticks:
                delta = command.scroll_ticks * line_delta(self.wheel_lines())
                inputs.append(self.pointer_input(point, MOUSEEVENTF_WHEEL, delta))
            self.last_commanded_point = point
            self.send(inputs)
            self.release_flags = release_flags
            self.left_down = command.left_down
            self.right_down = command.right_down

    def release_all(self) -> None:
        try:
            with self.lock:
                inputs = []
                held = [button for button, down in (("left", self.left_down), ("right", self.right_down)) if down]
                if held:
                    flags = button_flags(self.buttons_swapped())
                    for button in held:
                        up = self.release_flags.get(button, flags[button][1])
                        inputs.append(self.pointer_input(self.commanded_point(), up))
                    self.send(inputs)
                self.left_down = self.right_down = False
                self.release_flags = {}
        finally:
            self.keyboard.release_keys()

    def commanded_point(self) -> ScreenPoint:
        if self.last_commanded_point is None:
            raise RuntimeError("a button edge needs a commanded point first")
        return self.last_commanded_point

    def type_text(self, text: str) -> None:
        self.keyboard.type_text(text)

    def press_keys(self, keys: Sequence[str]) -> None:
        self.keyboard.press_keys(keys)
