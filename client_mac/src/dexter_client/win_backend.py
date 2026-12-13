import importlib.metadata
import logging
import queue
import threading
import time
from collections.abc import Callable

from pynput import mouse
from pynput._util.win32 import SystemHook

from dexter_client.config import DISTRIBUTION, START_TIMEOUT_S, STOP_JOIN_S
from dexter_client.mouse_win import WinMouse
from dexter_client.session import KeyStatus, KeyWatchingApi, UserMouseHandler
from dexter_client.setup import ServerAddress
from vla_client.screen import WindowInfo
from vla_client.session import Session, ThinSession
from vla_client.win import DEXTER_INPUT_TAG, Units, WinDesktop, WinFrameSource, detect_units
from vla_protocol import Platform, Rect

log = logging.getLogger(__name__)

STOP_SIGNAL = None
HOOK_POLL_S = 0.01


def hook_installed(listener: mouse.Listener) -> bool | None:
    """Whether pynput's listener thread got its low-level hook: None while SetWindowsHookEx has not returned yet.

    pynput marks the listener ready before it installs the hook, and if SetWindowsHookEx fails it just pumps messages
    with no hook, so wait() and is_alive() cannot tell. Its SystemHook keeps the handle per thread.
    """
    hook = SystemHook._HOOKS.get(listener.ident)
    if hook is None or hook._hook is None:
        return None
    return bool(hook._hook)


class WinUserMouse:
    """Tells the user's hand on the mouse from Dexter's own input, through a low-level mouse hook.

    pynput's listener runs the hook. Its event filter sees every mouse event with its MSLLHOOKSTRUCT. Events that carry
    Dexter's SendInput tag in dwExtraInfo are the model's; every other event counts as the user's. The filter only
    queues a timestamp: Windows silently removes a low-level hook whose callback runs past LowLevelHooksTimeout, so the
    handler runs on a separate thread. The hook only listens; it never suppresses an event.
    """

    def __init__(
        self,
        on_user_mouse: UserMouseHandler,
        listener: Callable[..., mouse.Listener] = mouse.Listener,
        tag: int = DEXTER_INPUT_TAG,
        hooked: Callable[[mouse.Listener], bool | None] = hook_installed,
    ) -> None:
        self.on_user_mouse = on_user_mouse
        self.tag = tag
        self.hooked = hooked
        self.seen: queue.SimpleQueue[float | None] = queue.SimpleQueue()
        self.listener = listener(win32_event_filter=self.filter)
        self.dispatcher = threading.Thread(target=self.dispatch, name="user-mouse", daemon=True)
        self.lock = threading.Lock()
        self.stopped = False

    def filter(self, msg: int, data) -> bool:
        if data.dwExtraInfo != self.tag:
            self.seen.put(time.monotonic())
        return False

    def dispatch(self) -> None:
        while (at := self.seen.get()) is not STOP_SIGNAL:
            try:
                self.on_user_mouse(at)
            except Exception:
                log.exception("The user-mouse handler failed")

    def start(self) -> None:
        self.dispatcher.start()
        self.listener.start()
        ready = threading.Event()
        threading.Thread(target=lambda: (self.listener.wait(), ready.set()), name="user-mouse-start", daemon=True).start()
        deadline = time.monotonic() + START_TIMEOUT_S
        if not ready.wait(START_TIMEOUT_S) or not self.listener.is_alive():
            self.stop()
            raise RuntimeError(f"the mouse watch did not start within {START_TIMEOUT_S:g} s")
        while (hooked := self.hooked(self.listener)) is None and time.monotonic() < deadline:
            time.sleep(HOOK_POLL_S)
        if not hooked:
            self.stop()
            raise RuntimeError(
                "Windows did not install the low-level mouse hook, so taking over with the mouse would not be noticed"
                if hooked is False
                else f"the low-level mouse hook was not installed within {START_TIMEOUT_S:g} s"
            )

    def stop(self) -> None:
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
        self.listener.stop()
        self.seen.put(STOP_SIGNAL)
        for thread in (self.listener, self.dispatcher):
            if thread.is_alive():
                thread.join(STOP_JOIN_S)
                if thread.is_alive():
                    raise RuntimeError(f"the mouse watch did not stop within {STOP_JOIN_S:g} s")


class WinLiveBackend:

    def __init__(
        self,
        address: ServerAddress,
        key: KeyStatus,
        takeover_s: float,
        detect: Callable[[], Units] = detect_units,
    ) -> None:
        self.address = address
        self.api = KeyWatchingApi(address.url, address.key, key) if address.hosted else None
        self.detect = detect
        self.desktop = WinDesktop(detect())
        self.mouse = WinMouse(self.desktop)
        self.key = key
        self.takeover_s = takeover_s

    def displays(self) -> tuple[Rect, ...]:
        return self.desktop.display_rects()

    def windows(self) -> tuple[WindowInfo, ...]:
        return self.desktop.list_windows()

    def watch_user_mouse(self, on_user_mouse: UserMouseHandler) -> WinUserMouse:
        watch = WinUserMouse(on_user_mouse)
        watch.start()
        return watch

    def follow_screen(self) -> None:
        """Read the screen again, so a resolution, scaling or layout change since the last session is used."""
        units = self.detect()
        if units != self.desktop.units:
            log.info("The screen is now %s, so the desktop is rebuilt for it", units)
            self.desktop = WinDesktop(units, keyboard=self.desktop.keyboard)
            self.mouse = WinMouse(self.desktop)

    def new_session(self) -> Session:
        self.follow_screen()
        return ThinSession(
            self.address.endpoint(self.api),
            self.desktop,
            WinFrameSource(self.desktop.units),
            Platform.WINDOWS,
            importlib.metadata.version(DISTRIBUTION),
        )
