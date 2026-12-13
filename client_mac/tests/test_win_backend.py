import pytest

pytest.importorskip("msvcrt")

import threading
from types import SimpleNamespace

from helpers import wait_until
from pynput._util.win32 import SystemHook

from dexter_client.session import KeyStatus
from dexter_client.setup import ServerAddress
from dexter_client.win_backend import WinLiveBackend, WinUserMouse, hook_installed
from vla_client.win import DEXTER_INPUT_TAG, Units, WinDesktop
from vla_protocol import Rect

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201


class FakeListener(threading.Thread):
    """Stands in for pynput's hook thread: it keeps the filter it was given and never installs a hook."""

    def __init__(self, *, ready: bool = True, **options) -> None:
        super().__init__(daemon=True)
        self.options = options
        self.become_ready = ready
        self.ready = threading.Event()
        self.quit = threading.Event()
        self.stop_count = 0

    def run(self) -> None:
        if self.become_ready:
            self.ready.set()
        self.quit.wait()

    def wait(self) -> None:
        self.ready.wait()

    def stop(self) -> None:
        self.stop_count += 1
        self.quit.set()

    def event(self, msg: int, extra: int):
        return self.options["win32_event_filter"](msg, SimpleNamespace(dwExtraInfo=extra))


def hook_in_place(listener) -> bool:
    return True


def hook_options_used(listener) -> set[str]:
    return set(listener.options)


@pytest.fixture
def seen():
    return []


@pytest.fixture
def watch(seen):
    started = WinUserMouse(seen.append, FakeListener, hooked=hook_in_place)
    started.start()
    yield started
    started.stop()


def test_the_hook_only_listens_and_only_gets_an_event_filter(watch):
    assert hook_options_used(watch.listener) == {"win32_event_filter"}


def test_dexters_own_tagged_input_is_not_the_user(watch, seen):
    assert watch.listener.event(WM_MOUSEMOVE, DEXTER_INPUT_TAG) is False
    assert watch.listener.event(WM_LBUTTONDOWN, DEXTER_INPUT_TAG) is False
    watch.listener.event(WM_MOUSEMOVE, 0)
    assert wait_until(lambda: len(seen) == 1)
    assert seen == sorted(seen)


def test_untagged_input_from_any_source_counts_as_the_user(watch, seen):
    for extra in (0, None, 0x1234, DEXTER_INPUT_TAG + 1):
        watch.listener.event(WM_MOUSEMOVE, extra)
    assert wait_until(lambda: len(seen) == 4)


def test_a_failing_handler_does_not_stop_the_watch():
    calls = []

    def handler(at: float) -> None:
        calls.append(at)
        raise RuntimeError("player gone")

    watch = WinUserMouse(handler, FakeListener, hooked=hook_in_place)
    watch.start()
    watch.listener.event(WM_MOUSEMOVE, 0)
    watch.listener.event(WM_MOUSEMOVE, 0)
    assert wait_until(lambda: len(calls) == 2)
    watch.stop()


def test_stop_ends_both_threads_and_a_second_stop_does_nothing(seen):
    watch = WinUserMouse(seen.append, FakeListener, hooked=hook_in_place)
    watch.start()
    watch.stop()
    watch.stop()
    assert watch.listener.stop_count == 1
    assert not watch.listener.is_alive()
    assert not watch.dispatcher.is_alive()


def test_a_hook_that_never_gets_ready_fails_the_start(monkeypatch, seen):
    monkeypatch.setattr("dexter_client.win_backend.START_TIMEOUT_S", 0.05)
    watch = WinUserMouse(seen.append, lambda **options: FakeListener(ready=False, **options), hooked=hook_in_place)
    with pytest.raises(RuntimeError, match="did not start"):
        watch.start()
    assert watch.listener.stop_count == 1


def test_a_hook_that_windows_refuses_fails_the_start_although_the_listener_runs(seen):
    watch = WinUserMouse(seen.append, FakeListener, hooked=lambda listener: False)
    with pytest.raises(RuntimeError, match="did not install the low-level mouse hook"):
        watch.start()
    assert watch.listener.stop_count == 1
    assert not watch.dispatcher.is_alive()


def test_a_hook_that_never_gets_installed_fails_the_start(monkeypatch, seen):
    monkeypatch.setattr("dexter_client.win_backend.START_TIMEOUT_S", 0.05)
    watch = WinUserMouse(seen.append, FakeListener, hooked=lambda listener: None)
    with pytest.raises(RuntimeError, match="was not installed within"):
        watch.start()
    assert watch.listener.stop_count == 1


def test_the_hook_check_reads_pynputs_handle_for_the_listener_thread(monkeypatch):
    listener = SimpleNamespace(ident=-424242)
    assert hook_installed(listener) is None
    for handle, installed in ((None, None), (0, False), (0x5A0F21, True)):
        monkeypatch.setitem(SystemHook._HOOKS, listener.ident, SimpleNamespace(_hook=handle))
        assert hook_installed(listener) is installed


FOUR_K = Units(1.75, Rect(0, 0, 3840, 2160), Rect(0, 0, 3840, 2160))
FULL_HD = Units(1.25, Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080))


def test_each_new_session_reads_the_screen_again_and_rebuilds_the_desktop_only_when_it_changed(monkeypatch):
    def refuse(inputs: list) -> int:
        raise AssertionError("no input may be sent")

    keyboard = object()

    def desktop(units: Units, keyboard=keyboard) -> WinDesktop:
        return WinDesktop(units, refuse, keyboard)

    monkeypatch.setattr("dexter_client.win_backend.WinDesktop", desktop)
    screens = [FOUR_K, FOUR_K, FULL_HD]
    backend = WinLiveBackend(ServerAddress("ws://127.0.0.1:9", None), KeyStatus(), 1.0, detect=lambda: screens.pop(0))
    first, first_mouse = backend.desktop, backend.mouse
    backend.follow_screen()
    assert backend.desktop is first
    assert backend.mouse is first_mouse
    backend.follow_screen()
    assert backend.desktop.units == FULL_HD
    assert backend.mouse.units == FULL_HD
    assert backend.displays() == (FULL_HD.logical,)
    assert backend.desktop.keyboard is keyboard
