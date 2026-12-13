import ctypes
import importlib
import logging
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import PureWindowsPath

from dexter_client.config import APP_SUFFIX, NO_RESTART_TEXT, PS_TIMEOUT_S, UIPI_TEXT, WINDOWS_NOT_APPS

log = logging.getLogger(__name__)

TH32CS_SNAPPROCESS = 0x2
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
MAX_PATH = 260
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20


class Permission(Enum):
    SCREEN_RECORDING = "Screen Recording"
    ACCESSIBILITY = "Accessibility"

    @property
    def pane_url(self) -> str:
        names = {
            Permission.SCREEN_RECORDING: "Privacy_ScreenCapture",
            Permission.ACCESSIBILITY: "Privacy_Accessibility",
        }
        return f"x-apple.systempreferences:com.apple.preference.security?{names[self]}"


class PermissionMissing(Exception):
    pass


@dataclass(frozen=True)
class ProcessInfo:
    parent_pid: int
    command: str


ProcessLookup = Callable[[int], ProcessInfo]
AppNameOf = Callable[[str], str | None]


def lookup_process(pid: int) -> ProcessInfo:
    out = subprocess.run(
        ["ps", "-o", "ppid=,command=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=True,
        timeout=PS_TIMEOUT_S,
    ).stdout.strip()
    parent, _, command = out.partition(" ")
    return ProcessInfo(int(parent), command.strip())


def app_name_of(command: str) -> str | None:
    for part in command.split("/"):
        if part.endswith(APP_SUFFIX):
            return part.removesuffix(APP_SUFFIX)
    return None


def windows_app_name_of(command: str) -> str | None:
    stem = PureWindowsPath(command).stem
    if not stem or stem.lower() in WINDOWS_NOT_APPS:
        return None
    return stem


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = (
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * MAX_PATH),
    )


def kernel32():
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    library.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    library.CreateToolhelp32Snapshot.argtypes = (ctypes.c_uint32, ctypes.c_uint32)
    library.Process32FirstW.argtypes = (ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W))
    library.Process32NextW.argtypes = (ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W))
    library.CloseHandle.argtypes = (ctypes.c_void_p,)
    library.OpenProcess.restype = ctypes.c_void_p
    library.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    return library


def windows_processes() -> dict[int, ProcessInfo]:
    library = kernel32()
    snapshot = library.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, INVALID_HANDLE_VALUE):
        raise ctypes.WinError(ctypes.get_last_error())
    table: dict[int, ProcessInfo] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        more = library.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            table[entry.th32ProcessID] = ProcessInfo(entry.th32ParentProcessID, entry.szExeFile)
            more = library.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        library.CloseHandle(snapshot)
    return table


def find_launcher_app(pid: int, lookup: ProcessLookup | None = None, name_of: AppNameOf | None = None) -> str | None:
    windows = sys.platform == "win32"
    if lookup is None:
        lookup = windows_processes().__getitem__ if windows else lookup_process
    if name_of is None:
        name_of = windows_app_name_of if windows else app_name_of
    seen: set[int] = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            info = lookup(pid)
        except LookupError:
            return None
        name = name_of(info.command)
        if name is not None:
            return name
        pid = info.parent_pid
    return None


def process_elevated(pid: int) -> bool | None:
    library = kernel32()
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.OpenProcessToken.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))
    advapi.GetTokenInformation.argtypes = (
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    )
    process = library.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    try:
        token = ctypes.c_void_p()
        if not advapi.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            elevated = ctypes.c_uint32()
            size = ctypes.c_uint32()
            if not advapi.GetTokenInformation(
                token, TOKEN_ELEVATION, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(size)
            ):
                return None
            return bool(elevated.value)
        finally:
            library.CloseHandle(token)
    finally:
        library.CloseHandle(process)


def foreground_pid() -> int | None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
    window = user32.GetForegroundWindow()
    if not window:
        return None
    pid = ctypes.c_uint32()
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    return pid.value or None


def foreground_blocks_input() -> bool:
    pid = foreground_pid()
    if pid is None or process_elevated(os.getpid()):
        return False
    return process_elevated(pid) is True


class WinPermissions:
    """Windows asks no permission for screen capture or SendInput, so nothing is ever missing.

    The one real limit is UIPI: input sent into a window of an elevated program is dropped. That is logged, not refused.
    """

    def __init__(self, blocks_input: Callable[[], bool] = foreground_blocks_input) -> None:
        self.blocks_input = blocks_input

    def missing(self) -> list[Permission]:
        return []

    def request(self, permission: Permission) -> None:
        pass

    def open_pane(self, permission: Permission) -> None:
        pass

    def require_trusted_here(self) -> None:
        try:
            blocked = self.blocks_input()
        except OSError:
            log.debug("Could not check whether the active window runs as administrator", exc_info=True)
            return
        if blocked:
            log.warning(UIPI_TEXT)


def app_target(app: str | None) -> str:
    return f"the app {app}" if app is not None else "the app that started this MCP, such as your terminal or Claude"


def refusal_text(missing: Sequence[Permission], app: str | None) -> str:
    names = " and ".join(permission.value for permission in missing)
    target = app_target(app)
    return (
        f"{names} {'is' if len(missing) == 1 else 'are'} off for {target}. I opened System Settings. "
        f"Switch {names} on for {target}. {NO_RESTART_TEXT} Then call act again."
    )


def __getattr__(name: str):
    if name == "MacPermissions":
        return importlib.import_module("dexter_client.permissions_mac").MacPermissions
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
