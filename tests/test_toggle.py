"""scripts/dexter.ps1 turns the local server on and off. These tests run it against a stand-in server on a free port.

They never touch port 8765, where a real server may run, and stop only processes they started.
"""

import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "dexter.ps1"
WRAPPER = ROOT / "scripts" / "dexter.cmd"
REAL_PORT = 8765
POWERSHELL = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)]
FAKE_SERVER = """
import socket
import sys
import time

port = int(sys.argv[sys.argv.index("--port") + 1])
time.sleep(float(sys.argv[1]))
listener = socket.create_server(("127.0.0.1", port))
while True:
    time.sleep(1)
"""

windows_only = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell.exe") is None, reason="the toggle script is for Windows"
)


def test_the_toggle_script_is_ascii_and_defaults_to_the_local_cuda_server():
    text = SCRIPT.read_text(encoding="utf-8")
    assert text.isascii()
    assert WRAPPER.read_bytes().isascii()
    assert f"[int]$Port = {REAL_PORT}" in text
    assert '[string]$Device = "cuda:0"' in text
    assert "server\\.venv\\Scripts\\dexter-server.exe" in text
    assert "scripts\\dexter.ps1" in (ROOT / "README.md").read_text(encoding="utf-8")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert port != REAL_PORT
    return port


def fake_server(folder: Path, exit_code: int | None = None, load_s: float = 0.5) -> Path:
    """A dexter-server.cmd in a venv-shaped folder that listens after load_s, or exits at once with exit_code."""
    scripts = folder / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    program = folder / "dexter-server-fake.py"
    program.write_text(FAKE_SERVER, encoding="ascii")
    body = f"exit /b {exit_code}" if exit_code is not None else f'"{sys.executable}" "{program}" {load_s} %*'
    command = scripts / "dexter-server.cmd"
    command.write_text(f"@echo off\r\n{body}\r\n", encoding="ascii")
    return command


def toggle(action: str, port: int, server: Path, wait_s: int = 30) -> subprocess.CompletedProcess:
    assert port != REAL_PORT
    command = [*POWERSHELL, action, "-Port", str(port), "-Server", str(server), "-WaitSeconds", str(wait_s)]
    return subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def stop_leftovers(folder: Path) -> None:
    script = (
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*" + str(folder) + "*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], capture_output=True, timeout=60, check=False)


@windows_only
def test_on_off_and_toggle_start_and_stop_the_server(tmp_path):
    port, server = free_port(), fake_server(tmp_path / "fake")
    try:
        assert "is off: nothing listens" in toggle("status", port, server).stdout
        started = toggle("on", port, server)
        assert started.returncode == 0, started.stdout + started.stderr
        assert f"listens on 127.0.0.1:{port}" in started.stdout
        assert listening(port)
        assert "already on" in toggle("on", port, server).stdout
        assert "is on" in toggle("status", port, server).stdout

        stopped = toggle("toggle", port, server)
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert "is off" in stopped.stdout
        assert not listening(port)
        assert "already off" in toggle("off", port, server).stdout

        assert "is on" in toggle("toggle", port, server).stdout
        assert "is off" in toggle("off", port, server).stdout
        assert not listening(port)
    finally:
        stop_leftovers(tmp_path)


@windows_only
def test_a_listener_that_is_not_the_dexter_server_is_left_alone(tmp_path):
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        stopped = toggle("off", port, fake_server(tmp_path / "fake"))
        assert stopped.returncode == 0
        assert "not the Dexter server. Nothing was stopped." in stopped.stdout
        started = toggle("on", port, fake_server(tmp_path / "other"))
        assert started.returncode == 1
        assert "cannot start" in started.stdout
        assert listening(port)


@windows_only
def test_a_server_that_exits_before_it_listens_is_reported(tmp_path):
    port = free_port()
    started = toggle("on", port, fake_server(tmp_path / "bad", exit_code=3), wait_s=20)
    assert started.returncode == 1
    assert "exited with code 3 before it listened" in started.stdout
    missing = toggle("on", port, tmp_path / "missing" / "dexter-server.exe")
    assert missing.returncode == 1
    assert "No server at" in missing.stdout


@windows_only
def test_a_server_that_is_still_loading_counts_as_on_and_off_stops_it(tmp_path):
    port, other_port = free_port(), free_port()
    server = fake_server(tmp_path / "slow", load_s=600)
    try:
        assert "Starting the Dexter server" in toggle("on", port, server, wait_s=0).stdout
        assert "Starting the Dexter server" in toggle("on", other_port, server, wait_s=0).stdout
        assert "is starting" in toggle("status", port, server).stdout
        again = toggle("on", port, server, wait_s=0)
        assert "already starting" in again.stdout, again.stdout + again.stderr

        stopped = toggle("toggle", port, server)
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert "still loading the model; it stopped" in stopped.stdout
        assert "is off: nothing listens" in toggle("status", port, server).stdout
        assert "already off" in toggle("off", port, server).stdout
        assert "is starting" in toggle("status", other_port, server).stdout, "a server for another port is left alone"
        assert "still loading" in toggle("off", other_port, server).stdout
        assert not listening(port)
        assert not listening(other_port)
    finally:
        stop_leftovers(tmp_path)
