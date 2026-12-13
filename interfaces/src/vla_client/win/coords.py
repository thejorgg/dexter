"""Logical and physical screen units on Windows.

The process is per-monitor DPI aware, so Win32 reports physical pixels. The client works in logical units
(one unit = scale physical pixels on the primary monitor, like macOS points) unless DEXTER_WIN_UNITS=physical.
"""

import math
import os
from dataclasses import dataclass

from vla_client.config import ABSOLUTE_SPAN, BASE_DPI, WIN_UNITS_VARIABLE
from vla_client.screen import ScreenPoint
from vla_client.win import win32
from vla_protocol import Rect

UNIT_MODES = ("logical", "physical")
EPSILON = 1e-9
MAX_ABSOLUTE = ABSOLUTE_SPAN - 1
# Aim a quarter pixel inside the target, so the pixel is hit whether Windows truncates or rounds
# normalized * span / 65536, as long as the virtual desktop is narrower than 32768 pixels.
PIXEL_AIM = 0.25


def floor_div(value: float) -> int:
    return math.floor(value + EPSILON)


def ceil_div(value: float) -> int:
    return math.ceil(value - EPSILON)


def unit_to_pixel(unit: int, scale: float) -> int:
    first = ceil_div(unit * scale)
    last = ceil_div((unit + 1) * scale) - 1
    nearest_centre = round((unit + 0.5) * scale - 0.5)
    return min(max(nearest_centre, first), last)


def absolute_axis(pixel: int, origin: int, span: int) -> int:
    normalized = round((pixel - origin + PIXEL_AIM) * ABSOLUTE_SPAN / span)
    return min(max(normalized, 0), MAX_ABSOLUTE)


@dataclass(frozen=True)
class Units:
    scale: float
    primary: Rect
    virtual: Rect
    mode: str = "logical"

    def __post_init__(self) -> None:
        if self.scale < 1:
            raise ValueError(f"the unit scale must be at least 1, got {self.scale}")
        if self.primary.w <= 0 or self.primary.h <= 0 or self.virtual.w <= 0 or self.virtual.h <= 0:
            raise ValueError(f"empty screen: primary {self.primary}, virtual desktop {self.virtual}")

    @property
    def logical(self) -> Rect:
        return Rect(0, 0, floor_div(self.primary.w / self.scale), floor_div(self.primary.h / self.scale))

    def to_physical(self, point: ScreenPoint) -> tuple[int, int]:
        return (
            self.primary.x + unit_to_pixel(point.x, self.scale),
            self.primary.y + unit_to_pixel(point.y, self.scale),
        )

    def to_logical(self, px: int, py: int) -> ScreenPoint:
        return ScreenPoint(floor_div((px - self.primary.x) / self.scale), floor_div((py - self.primary.y) / self.scale))

    def rect_to_logical(self, rect: Rect) -> Rect:
        """The logical units that lie wholly inside a physical rect."""
        left = ceil_div((rect.x - self.primary.x) / self.scale)
        top = ceil_div((rect.y - self.primary.y) / self.scale)
        right = floor_div((rect.x + rect.w - self.primary.x) / self.scale)
        bottom = floor_div((rect.y + rect.h - self.primary.y) / self.scale)
        return Rect(left, top, max(0, right - left), max(0, bottom - top))

    def absolute(self, px: int, py: int) -> tuple[int, int]:
        """Normalized coordinates of a physical pixel for MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK."""
        return (
            absolute_axis(px, self.virtual.x, self.virtual.w),
            absolute_axis(py, self.virtual.y, self.virtual.h),
        )


def unit_mode(mode: str | None) -> str:
    chosen = (mode or os.environ.get(WIN_UNITS_VARIABLE) or "logical").strip().lower()
    if chosen not in UNIT_MODES:
        raise ValueError(f"{WIN_UNITS_VARIABLE} must be one of {', '.join(UNIT_MODES)}, got {chosen!r}")
    return chosen


def detect_units(mode: str | None = None) -> Units:
    chosen = unit_mode(mode)
    win32.ensure_dpi_aware()
    monitor, primary = win32.primary_monitor()
    scale = win32.monitor_dpi(monitor) / BASE_DPI if chosen == "logical" else 1.0
    return Units(max(scale, 1.0), primary, win32.virtual_screen(), chosen)


def described(units: Units) -> str:
    return f"{units.primary.w}x{units.primary.h} px at scale {units.scale:g}, desktop {units.virtual}"


def screen_change(units: Units) -> str | None:
    """How the screen differs from the one units were read from, or None while it is the same.

    A changed resolution, scaling or monitor layout makes every unit land on a different pixel.
    """
    now = detect_units(units.mode)
    if now == units:
        return None
    return f"the screen changed from {described(units)} to {described(now)}"
