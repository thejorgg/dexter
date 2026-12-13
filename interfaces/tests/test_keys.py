import sys
import threading

import pytest

pytest.importorskip("pynput")

from pynput.keyboard import Controller, Key, KeyCode

from vla_client.keys import PynputKeyboard, resolve_key, resolve_keys


class FakeKeys:
    def __init__(self, fail_on: object = None) -> None:
        self.log: list[tuple[str, object]] = []
        self.fail_on = fail_on

    def press(self, key) -> None:
        if key == self.fail_on:
            raise RuntimeError(f"cannot press {key}")
        self.log.append(("press", key))

    def release(self, key) -> None:
        self.log.append(("release", key))

    def type(self, text: str) -> None:
        for index, character in enumerate(text):
            if character == "\x00":
                raise Controller.InvalidCharacterException(index, character)
            self.log.append(("type", character))


def test_names_resolve_to_pynput_keys():
    assert resolve_key("cmd") is Key.cmd
    assert resolve_key("enter") is Key.enter
    assert resolve_key("a") == KeyCode.from_char("a")
    assert resolve_keys(["ctrl", "c"]) == [Key.ctrl, KeyCode.from_char("c")]
    with pytest.raises(ValueError, match="unknown key 'ctl'"):
        resolve_key("ctl")
    with pytest.raises(ValueError, match="no keys given"):
        resolve_keys([])


def test_press_keys_presses_in_order_and_releases_in_reverse():
    keys = FakeKeys()
    keyboard = PynputKeyboard(keys)
    keyboard.press_keys(["ctrl", "shift", "a"])
    letter = resolve_key("a")
    assert keys.log == [
        ("press", Key.ctrl),
        ("press", Key.shift),
        ("press", letter),
        ("release", letter),
        ("release", Key.shift),
        ("release", Key.ctrl),
    ]
    assert keyboard.held_keys == []


def test_keys_pressed_before_a_failing_press_are_released():
    keys = FakeKeys(fail_on=Key.shift)
    keyboard = PynputKeyboard(keys)
    with pytest.raises(RuntimeError, match="cannot press"):
        keyboard.press_keys(["ctrl", "shift", "a"])
    assert keys.log == [("press", Key.ctrl), ("release", Key.ctrl)]
    assert keyboard.held_keys == []


def test_an_unknown_key_presses_nothing():
    keys = FakeKeys()
    with pytest.raises(ValueError, match="unknown key"):
        PynputKeyboard(keys).press_keys(["ctrl", "nope"])
    assert keys.log == []


def test_release_keys_without_arguments_releases_what_another_thread_holds():
    keys = FakeKeys()
    keyboard = PynputKeyboard(keys)
    entered, leave = threading.Event(), threading.Event()

    def hold() -> None:
        with keyboard.pressed(["alt", "tab"]):
            entered.set()
            leave.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    assert entered.wait(5)
    assert keyboard.held_keys == [Key.alt, Key.tab]
    keyboard.release_keys()
    assert keyboard.held_keys == []
    assert keys.log[-2:] == [("release", Key.tab), ("release", Key.alt)]
    leave.set()
    holder.join(5)
    assert keyboard.held_keys == []


def test_typing_reports_how_far_it_got():
    keys = FakeKeys()
    keyboard = PynputKeyboard(keys)
    keyboard.type_text("hi")
    assert keys.log == [("type", "h"), ("type", "i")]
    with pytest.raises(ValueError, match=r"cannot type '\\x00' at position 2; the 2 characters before it were typed"):
        keyboard.type_text("ok\x00")


@pytest.mark.skipif(sys.platform != "darwin", reason="the Mac desktop runs on macOS only")
def test_the_mac_desktop_keeps_the_moved_key_names_and_methods():
    from vla_client import mac  # noqa: PLC0415

    assert mac.resolve_key is resolve_key
    assert issubclass(mac.MacDesktop, PynputKeyboard)
