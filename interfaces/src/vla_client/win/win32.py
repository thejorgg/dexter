"""Thin ctypes bindings for the Win32 calls the Windows desktop needs. No pywin32."""

import ctypes
import threading
from ctypes import wintypes

import numpy as np

from vla_protocol import Rect

DEXTER_INPUT_TAG = 0x0DE7E701

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_MOVE_NOCOALESCE = 0x2000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_SWAPBUTTON = 23

MONITOR_DEFAULTTONULL = 0
MONITOR_DEFAULTTOPRIMARY = 1
MONITORINFOF_PRIMARY = 1
MDT_EFFECTIVE_DPI = 0

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
DPI_AWARENESS_PER_MONITOR_AWARE = 2
PROCESS_PER_MONITOR_DPI_AWARE = 2

GA_ROOT = 2
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

SPI_GETWHEELSCROLLLINES = 0x0068
WHEEL_PAGESCROLL = 0xFFFFFFFF

CURSOR_SHOWING = 0x00000001
BI_RGB = 0
DIB_RGB_COLORS = 0

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    # mouseData is a DWORD in the SDK; a LONG has the same layout and keeps wheel deltas signed.
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = (("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD))


class _INPUTUNION(ctypes.Union):
    _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", wintypes.DWORD), ("u", _INPUTUNION))


class MONITORINFO(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    )


class CURSORINFO(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", wintypes.POINT),
    )


class ICONINFO(ctypes.Structure):
    _fields_ = (
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    )


class BITMAP(ctypes.Structure):
    _fields_ = (
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    )


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = (
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    )


class BITMAPINFO(ctypes.Structure):
    _fields_ = (("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 256))


user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _bind(library: ctypes.WinDLL, name: str, restype, *argtypes) -> ctypes._CFuncPtr:
    function = getattr(library, name)
    function.restype = restype
    function.argtypes = argtypes
    return function


SendInput = _bind(user32, "SendInput", wintypes.UINT, wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
GetCursorPos = _bind(user32, "GetCursorPos", wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
GetSystemMetrics = _bind(user32, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
MonitorFromPoint = _bind(user32, "MonitorFromPoint", wintypes.HMONITOR, wintypes.POINT, wintypes.DWORD)
MonitorFromWindow = _bind(user32, "MonitorFromWindow", wintypes.HMONITOR, wintypes.HWND, wintypes.DWORD)
GetMonitorInfoW = _bind(user32, "GetMonitorInfoW", wintypes.BOOL, wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
SetProcessDpiAwarenessContext = _bind(user32, "SetProcessDpiAwarenessContext", wintypes.BOOL, wintypes.HANDLE)
GetThreadDpiAwarenessContext = _bind(user32, "GetThreadDpiAwarenessContext", wintypes.HANDLE)
GetAwarenessFromDpiAwarenessContext = _bind(
    user32, "GetAwarenessFromDpiAwarenessContext", ctypes.c_int, wintypes.HANDLE
)
EnumWindows = _bind(user32, "EnumWindows", wintypes.BOOL, WNDENUMPROC, wintypes.LPARAM)
IsWindowVisible = _bind(user32, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)
IsIconic = _bind(user32, "IsIconic", wintypes.BOOL, wintypes.HWND)
GetAncestor = _bind(user32, "GetAncestor", wintypes.HWND, wintypes.HWND, wintypes.UINT)
GetWindowTextLengthW = _bind(user32, "GetWindowTextLengthW", ctypes.c_int, wintypes.HWND)
GetWindowTextW = _bind(user32, "GetWindowTextW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
GetClassNameW = _bind(user32, "GetClassNameW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
GetWindowLongPtrW = _bind(user32, "GetWindowLongPtrW", ctypes.c_ssize_t, wintypes.HWND, ctypes.c_int)
GetWindowThreadProcessId = _bind(
    user32, "GetWindowThreadProcessId", wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
)
SystemParametersInfoW = _bind(
    user32, "SystemParametersInfoW", wintypes.BOOL, wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT
)
GetCursorInfo = _bind(user32, "GetCursorInfo", wintypes.BOOL, ctypes.POINTER(CURSORINFO))
GetIconInfo = _bind(user32, "GetIconInfo", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(ICONINFO))
GetDC = _bind(user32, "GetDC", wintypes.HDC, wintypes.HWND)
ReleaseDC = _bind(user32, "ReleaseDC", ctypes.c_int, wintypes.HWND, wintypes.HDC)
GetObjectW = _bind(gdi32, "GetObjectW", ctypes.c_int, wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID)
GetDIBits = _bind(
    gdi32,
    "GetDIBits",
    ctypes.c_int,
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.LPVOID,
    ctypes.POINTER(BITMAPINFO),
    wintypes.UINT,
)
DeleteObject = _bind(gdi32, "DeleteObject", wintypes.BOOL, wintypes.HGDIOBJ)
GetDpiForMonitor = _bind(
    shcore,
    "GetDpiForMonitor",
    ctypes.HRESULT,
    wintypes.HMONITOR,
    ctypes.c_int,
    ctypes.POINTER(wintypes.UINT),
    ctypes.POINTER(wintypes.UINT),
)
SetProcessDpiAwareness = _bind(shcore, "SetProcessDpiAwareness", ctypes.c_long, ctypes.c_int)
DwmGetWindowAttribute = _bind(
    dwmapi, "DwmGetWindowAttribute", ctypes.c_long, wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD
)
OpenProcess = _bind(kernel32, "OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
CloseHandle = _bind(kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
QueryFullProcessImageNameW = _bind(
    kernel32,
    "QueryFullProcessImageNameW",
    wintypes.BOOL,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
GetConsoleWindow = _bind(kernel32, "GetConsoleWindow", wintypes.HWND)


def mouse_input(dx: int, dy: int, flags: int, data: int = 0) -> INPUT:
    event = INPUT(type=INPUT_MOUSE)
    event.mi = MOUSEINPUT(dx, dy, data, flags, 0, DEXTER_INPUT_TAG)
    return event


def send_inputs(inputs: list) -> int:
    if not inputs:
        return 0
    events = (INPUT * len(inputs))(*inputs)
    sent = SendInput(len(inputs), events, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        error = ctypes.get_last_error()
        raise OSError(error, f"SendInput inserted {sent} of {len(inputs)} inputs: {ctypes.FormatError(error)}")
    return sent


_dpi_lock = threading.Lock()
_dpi_aware = False


def per_monitor_aware() -> bool:
    return GetAwarenessFromDpiAwarenessContext(GetThreadDpiAwarenessContext()) == DPI_AWARENESS_PER_MONITOR_AWARE


def ensure_dpi_aware() -> None:
    global _dpi_aware
    with _dpi_lock:
        if _dpi_aware:
            return
        if not SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE)
        if not per_monitor_aware():
            raise RuntimeError(
                "this process is not per-monitor DPI aware, so screen coordinates would be scaled; "
                "something set another DPI awareness before vla_client.win was imported"
            )
        _dpi_aware = True


def wheel_lines() -> int:
    lines = wintypes.UINT()
    if not SystemParametersInfoW(SPI_GETWHEELSCROLLLINES, 0, ctypes.byref(lines), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return lines.value


def buttons_swapped() -> bool:
    """Whether the user swapped the primary and secondary mouse buttons in Settings."""
    return bool(GetSystemMetrics(SM_SWAPBUTTON))


def button_flags(swapped: bool) -> dict[str, tuple[int, int]]:
    """The (down, up) flags that make Windows see each logical button.

    SendInput's LEFT and RIGHT flags name physical buttons, and Windows applies the user's swap to them. So with the
    buttons swapped, a left click is sent as the physical right button.
    """
    left = (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
    right = (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
    return {"left": right, "right": left} if swapped else {"left": left, "right": right}


def rect_of(rect: wintypes.RECT) -> Rect:
    return Rect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)


def primary_monitor() -> tuple[int, Rect]:
    monitor = MonitorFromPoint(wintypes.POINT(0, 0), MONITOR_DEFAULTTOPRIMARY)
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    if not monitor or not GetMonitorInfoW(monitor, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not info.dwFlags & MONITORINFOF_PRIMARY:
        raise RuntimeError("the monitor at (0, 0) is not the primary monitor")
    return monitor, rect_of(info.rcMonitor)


def monitor_dpi(monitor: int) -> int:
    dpi_x, dpi_y = wintypes.UINT(), wintypes.UINT()
    GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
    return dpi_x.value


def virtual_screen() -> Rect:
    return Rect(
        GetSystemMetrics(SM_XVIRTUALSCREEN),
        GetSystemMetrics(SM_YVIRTUALSCREEN),
        GetSystemMetrics(SM_CXVIRTUALSCREEN),
        GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


def cursor_position() -> tuple[int, int]:
    point = wintypes.POINT()
    if not GetCursorPos(ctypes.byref(point)):
        raise ctypes.WinError(ctypes.get_last_error())
    return point.x, point.y


def top_level_windows() -> list[int]:
    found: list[int] = []

    def collect(hwnd: int, _param: int) -> bool:
        found.append(hwnd)
        return True

    EnumWindows(WNDENUMPROC(collect), 0)
    return found


def window_text(hwnd: int) -> str:
    length = GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    GetClassNameW(hwnd, buffer, 256)
    return buffer.value


def ex_style(hwnd: int) -> int:
    return GetWindowLongPtrW(hwnd, GWL_EXSTYLE)


def is_cloaked(hwnd: int) -> bool:
    cloaked = wintypes.DWORD()
    result = DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return result == 0 and cloaked.value != 0


def frame_bounds(hwnd: int) -> Rect | None:
    rect = wintypes.RECT()
    result = DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect))
    return rect_of(rect) if result == 0 else None


def window_process_id(hwnd: int) -> int:
    pid = wintypes.DWORD()
    GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_image(pid: int) -> str:
    process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return ""
        return buffer.value
    finally:
        CloseHandle(process)


def cursor_info() -> CURSORINFO | None:
    info = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
    if not GetCursorInfo(ctypes.byref(info)):
        return None
    return info


def icon_info(cursor: int) -> ICONINFO:
    info = ICONINFO()
    if not GetIconInfo(cursor, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info


def bitmap_bgra(bitmap: int) -> np.ndarray:
    """The bitmap's pixels as top-down 32-bit BGRA; a 1-bit mask comes back as black and white."""
    described = BITMAP()
    if not GetObjectW(bitmap, ctypes.sizeof(BITMAP), ctypes.byref(described)):
        raise ctypes.WinError(ctypes.get_last_error())
    width, height = described.bmWidth, abs(described.bmHeight)
    info = BITMAPINFO()
    info.bmiHeader = BITMAPINFOHEADER(
        biSize=ctypes.sizeof(BITMAPINFOHEADER),
        biWidth=width,
        biHeight=-height,
        biPlanes=1,
        biBitCount=32,
        biCompression=BI_RGB,
    )
    pixels = np.zeros((height, width, 4), dtype=np.uint8)
    screen = GetDC(None)
    try:
        lines = GetDIBits(screen, bitmap, 0, height, pixels.ctypes.data, ctypes.byref(info), DIB_RGB_COLORS)
    finally:
        ReleaseDC(None, screen)
    if lines != height:
        raise RuntimeError(f"GetDIBits read {lines} of {height} lines of the cursor bitmap")
    return pixels


def delete_object(handle: int | None) -> None:
    if handle:
        DeleteObject(handle)
