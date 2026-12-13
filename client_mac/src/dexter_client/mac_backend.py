import importlib.metadata
import os
import threading
import time
from functools import reduce

import Quartz

from dexter_client.config import DISTRIBUTION, START_TIMEOUT_S, STOP_JOIN_S
from dexter_client.mouse_mac import MacMouse
from dexter_client.session import KeyStatus, KeyWatchingApi, UserMouseHandler
from dexter_client.setup import ServerAddress
from vla_client.mac import MacDesktop, SckFrameSource
from vla_client.screen import WindowInfo
from vla_client.session import Session, ThinSession
from vla_protocol import Platform, Rect

WATCHED_EVENTS = (
    Quartz.kCGEventMouseMoved,
    Quartz.kCGEventLeftMouseDown,
    Quartz.kCGEventLeftMouseUp,
    Quartz.kCGEventLeftMouseDragged,
    Quartz.kCGEventRightMouseDown,
    Quartz.kCGEventRightMouseUp,
    Quartz.kCGEventRightMouseDragged,
    Quartz.kCGEventOtherMouseDown,
    Quartz.kCGEventOtherMouseUp,
    Quartz.kCGEventOtherMouseDragged,
    Quartz.kCGEventScrollWheel,
)
TAP_DISABLED_EVENTS = (
    Quartz.kCGEventTapDisabledByTimeout,
    Quartz.kCGEventTapDisabledByUserInput,
)


class MacUserMouse:
    def __init__(self, on_user_mouse: UserMouseHandler) -> None:
        self.on_user_mouse = on_user_mouse
        self.own_pid = os.getpid()
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.tap = None
        self.loop = None
        self.stopped = False
        self.thread = threading.Thread(target=self.run, name="user-mouse", daemon=True)

    def start(self) -> None:
        self.thread.start()
        if not self.ready.wait(START_TIMEOUT_S):
            raise RuntimeError(f"the mouse watch did not start within {START_TIMEOUT_S:g} s")
        if self.tap is None:
            raise RuntimeError("macOS refused the event tap that tells the user's mouse from the model's")

    def run(self) -> None:
        mask = reduce(lambda bits, event: bits | Quartz.CGEventMaskBit(event), WATCHED_EVENTS, 0)
        tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap,
            Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionListenOnly,
            mask,
            self.seen,
            None,
        )
        if tap is None:
            self.ready.set()
            return
        loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(
            loop,
            Quartz.CFMachPortCreateRunLoopSource(None, tap, 0),
            Quartz.kCFRunLoopCommonModes,
        )
        Quartz.CGEventTapEnable(tap, True)
        with self.lock:
            self.tap, self.loop = tap, loop
            stopped = self.stopped
        self.ready.set()
        if stopped:
            close_tap(tap, loop)
            return
        Quartz.CFRunLoopRun()

    def seen(self, proxy, event_type: int, event, refcon):
        if event_type in TAP_DISABLED_EVENTS:
            Quartz.CGEventTapEnable(self.tap, True)
        elif Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUnixProcessID) != self.own_pid:
            self.on_user_mouse(time.monotonic())
        return event

    def stop(self) -> None:
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
            tap, loop = self.tap, self.loop
        if tap is not None:
            close_tap(tap, loop)
        if self.thread.is_alive():
            self.thread.join(STOP_JOIN_S)
            if self.thread.is_alive():
                raise RuntimeError(f"the mouse watch did not stop within {STOP_JOIN_S:g} s")


def close_tap(tap, loop) -> None:
    Quartz.CGEventTapEnable(tap, False)
    Quartz.CFMachPortInvalidate(tap)
    Quartz.CFRunLoopStop(loop)


class LiveBackend:

    def __init__(self, address: ServerAddress, key: KeyStatus, takeover_s: float) -> None:
        self.address = address
        self.api = KeyWatchingApi(address.url, address.key, key) if address.hosted else None
        self.desktop = MacDesktop()
        self.mouse = MacMouse()
        self.key = key
        self.takeover_s = takeover_s

    def displays(self) -> tuple[Rect, ...]:
        return self.desktop.display_rects()

    def windows(self) -> tuple[WindowInfo, ...]:
        return self.desktop.list_windows()

    def watch_user_mouse(self, on_user_mouse: UserMouseHandler) -> MacUserMouse:
        watch = MacUserMouse(on_user_mouse)
        watch.start()
        return watch

    def new_session(self) -> Session:
        return ThinSession(
            self.address.endpoint(self.api),
            self.desktop,
            SckFrameSource(),
            Platform.MACOS,
            importlib.metadata.version(DISTRIBUTION),
        )


MacLiveBackend = LiveBackend
