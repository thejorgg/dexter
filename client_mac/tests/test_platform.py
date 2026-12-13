import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from dexter_client import backend, config
from dexter_client.config import app_support_dir, logs_dir
from dexter_client.filelock import ScreenBusy, ScreenLock, read_holder
from dexter_client.permissions import Permission, WinPermissions, foreground_blocks_input
from dexter_client.session import KeyStatus
from dexter_client.setup import ServerAddress

NEUTRAL_MODULES = (
    "dexter_client.backend",
    "dexter_client.config",
    "dexter_client.filelock",
    "dexter_client.mouse",
    "dexter_client.permissions",
    "dexter_client.player",
    "dexter_client.session",
    "dexter_client.setup",
)


def test_the_neutral_modules_import_without_pyobjc():
    script = textwrap.dedent(
        f"""
        import importlib, sys
        for blocked in ("Quartz", "ApplicationServices", "AppKit", "ScreenCaptureKit"):
            sys.modules[blocked] = None
        for name in {NEUTRAL_MODULES!r}:
            importlib.import_module(name)
        loaded = [name for name in ("vla_client.mac", "dexter_client.mac_backend") if name in sys.modules]
        assert loaded == [], loaded
        """
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60)


def test_dexter_home_holds_the_setup_and_the_logs(monkeypatch, tmp_path):
    monkeypatch.setenv("DEXTER_HOME", str(tmp_path / "home"))
    assert app_support_dir() == tmp_path / "home"
    assert logs_dir() == tmp_path / "home" / "Logs"


def test_an_empty_dexter_home_is_ignored(monkeypatch):
    monkeypatch.setenv("DEXTER_HOME", "")
    assert app_support_dir().name == "Dexter"


def test_windows_keeps_its_files_in_local_app_data(monkeypatch, tmp_path):
    monkeypatch.delenv("DEXTER_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(config, "WINDOWS", True)
    assert app_support_dir() == tmp_path / "Dexter"
    assert logs_dir() == tmp_path / "Dexter" / "Logs"


def test_macos_keeps_its_files_in_the_library(monkeypatch):
    monkeypatch.delenv("DEXTER_HOME", raising=False)
    monkeypatch.setattr(config, "WINDOWS", False)
    assert app_support_dir() == Path.home() / "Library" / "Application Support" / "Dexter"
    assert logs_dir() == Path.home() / "Library" / "Logs" / "Dexter"


def test_windows_asks_for_no_permission():
    permissions = WinPermissions(lambda: False)
    assert permissions.missing() == []
    permissions.request(Permission.ACCESSIBILITY)
    permissions.open_pane(Permission.SCREEN_RECORDING)
    permissions.require_trusted_here()


def test_an_elevated_active_window_is_logged_not_refused(caplog):
    with caplog.at_level(logging.WARNING, logger="dexter_client.permissions"):
        WinPermissions(lambda: True).require_trusted_here()
    assert "runs as administrator" in caplog.text


def test_a_failed_elevation_check_refuses_nothing():
    def broken() -> bool:
        raise OSError("access denied")

    WinPermissions(broken).require_trusted_here()


@pytest.mark.skipif(sys.platform != "win32", reason="reads this Windows desktop")
def test_the_real_elevation_check_answers():
    assert foreground_blocks_input() in (True, False)


def test_the_live_backend_and_the_permissions_follow_the_platform(monkeypatch):
    made = []

    class Module:
        def __init__(self, name: str) -> None:
            self.name = name

        def __getattr__(self, attribute: str):
            def construct(*args):
                made.append((self.name, attribute, args))
                return attribute

            return construct

    monkeypatch.setattr(backend.importlib, "import_module", Module)
    address, key = ServerAddress("ws://127.0.0.1:8765/ws", None), KeyStatus()
    monkeypatch.setattr(backend.sys, "platform", "win32")
    assert backend.make_live_backend(address, key, 1.0) == "WinLiveBackend"
    assert isinstance(backend.default_permissions(), WinPermissions)
    monkeypatch.setattr(backend.sys, "platform", "darwin")
    assert backend.make_live_backend(address, key, 1.0) == "LiveBackend"
    assert backend.default_permissions() == "MacPermissions"
    assert made[0] == ("dexter_client.win_backend", "WinLiveBackend", (address, key, 1.0))
    assert made[1] == ("dexter_client.mac_backend", "LiveBackend", (address, key, 1.0))
    monkeypatch.setattr(backend.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="macOS and Windows"):
        backend.make_live_backend(address, key, 1.0)


def test_the_holder_stays_readable_while_the_lock_is_held(tmp_path):
    held = ScreenLock(tmp_path)
    held.acquire()
    try:
        with pytest.raises(ScreenBusy, match="process \\d+, started "):
            ScreenLock(tmp_path).acquire()
        assert read_holder(held.fd).pid == os.getpid()
    finally:
        held.release()
    again = ScreenLock(tmp_path)
    again.acquire()
    again.release()
