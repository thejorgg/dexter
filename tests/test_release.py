import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import anyio
import pytest
from mcp.client.stdio import stdio_client

from mcp import ClientSession, StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent

PLUGIN = ROOT / "plugin"


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def test_every_manifest_has_the_same_name_and_version():
    marketplace = load(ROOT / ".claude-plugin" / "marketplace.json")
    manifests = {
        "claude plugin": load(PLUGIN / ".claude-plugin" / "plugin.json"),
        "codex plugin": load(PLUGIN / "plugin.json"),
        "pi package": load(ROOT / "package.json"),
    }
    assert [entry["name"] for entry in marketplace["plugins"]] == [marketplace["name"]]
    for label, manifest in manifests.items():
        assert manifest["name"] == marketplace["name"], label
    assert len({manifest["version"] for manifest in manifests.values()}) == 1


def test_the_marketplace_points_at_the_plugin_folder():
    source = load(ROOT / ".claude-plugin" / "marketplace.json")["plugins"][0]["source"]
    assert (ROOT / source).resolve() == PLUGIN


def test_the_pi_package_points_at_the_skill():
    skills = load(ROOT / "package.json")["pi"]["skills"]
    assert skills == ["./plugin/skills"]
    assert (ROOT / skills[0] / "plan-with-the-vla" / "SKILL.md").is_file()


def test_the_codex_mcp_runs_a_script_inside_the_plugin():
    server = load(PLUGIN / "mcp.json")["mcpServers"]["dexter"]
    assert server == {
        "type": "stdio",
        "command": "./bin/run-dexter-mcp-in-data-folder.sh",
        "cwd": "${PLUGIN_DATA}",
    }
    assert (PLUGIN / server["command"]).is_file()
    assert is_executable(PLUGIN / server["command"])


def is_executable(path: Path) -> bool:
    if os.name != "nt":
        return bool(path.stat().st_mode & 0o111)
    entry = subprocess.run(
        ["git", "ls-files", "--stage", "--", path.name],
        cwd=path.parent,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return entry.startswith("100755 ")


PLUGIN_DIR = ROOT / "plugin"
LAUNCHER = PLUGIN_DIR / "bin" / "run-dexter-mcp.sh"
PLAYGROUND = PLUGIN_DIR / "playground.html"
UV_VERSION_LINE = re.compile(r"^UV_VERSION=(?P<version>\S+)$", re.MULTILINE)
SOURCE_LINE = re.compile(
    r'^DEXTER_SOURCE="git\+https://github\.com/Steelman-Labs/dexter@v(?P<version>[^#"]+)#subdirectory=mcp"$',
    re.MULTILINE,
)
CLEAN_MAC_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
FIRST_START_WITHIN_S = 600.0
TOOLS = ["act", "close", "setup"]
WINDOWS_LAUNCHER = PLUGIN_DIR / "bin" / "run-dexter-mcp.ps1"
WINDOWS_UV_VERSION_LINE = re.compile(r'^\$UV_VERSION = "(?P<version>[^"]+)"\r?$', re.MULTILINE)
WINDOWS_SOURCE_LINE = re.compile(
    r'^\$DEXTER_SOURCE = "git\+https://github\.com/Steelman-Labs/dexter@v(?P<version>[^#"]+)#subdirectory=mcp"\r?$',
    re.MULTILINE,
)
WINDOWS_SHA256_LINE = re.compile(r'^ +\$sha256 = "(?P<sha256>[0-9a-f]{64})"\r?$', re.MULTILINE)
POWERSHELL = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
WINDOWS_START_WITHIN_S = 60.0
needs_sh = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="the sh launcher starts the MCP on macOS only")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the PowerShell launcher is for Windows")


def test_the_plugin_starts_its_mcp_through_the_launcher():
    server = json.loads((ROOT / "plugin" / ".mcp.json").read_text())["mcpServers"][
        "dexter"
    ]
    assert server == {
        "command": "sh",
        "args": [
            "${CLAUDE_PLUGIN_ROOT}/bin/run-dexter-mcp.sh",
            "${CLAUDE_PLUGIN_DATA}",
            "${CLAUDE_PLUGIN_ROOT}",
        ],
    }


def test_the_launcher_installs_the_release_of_the_plugin_version():
    launcher_version = SOURCE_LINE.search(LAUNCHER.read_text())["version"]
    plugin_version = json.loads(
        (ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text()
    )["version"]
    mcp_version = tomllib.loads((ROOT / "mcp" / "pyproject.toml").read_text())[
        "project"
    ]["version"]
    assert launcher_version == plugin_version == mcp_version


@needs_sh
def test_the_launcher_refuses_a_missing_data_folder():
    result = subprocess.run(
        ["sh", str(LAUNCHER)], capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert "plugin data folder" in result.stderr


@needs_sh
def test_the_launcher_refuses_a_missing_plugin_folder(tmp_path):
    result = subprocess.run(
        ["sh", str(LAUNCHER), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert "plugin folder" in result.stderr


def test_the_plugin_ships_the_playground_page():
    assert "<title>Dexter-1 playground</title>" in PLAYGROUND.read_text()


def fake_open(folder: Path, exit_code: int) -> Path:
    bin_dir = folder / "fake-bin"
    bin_dir.mkdir()
    opener = bin_dir / "open"
    opener.write_text(f'#!/bin/sh\necho "$@" >> "{folder}/opened"\nexit {exit_code}\n')
    opener.chmod(0o755)
    return bin_dir


def fake_uv(data_dir: Path, folder: Path) -> None:
    uv_dir = data_dir / f"uv-{UV_VERSION_LINE.search(LAUNCHER.read_text())['version']}"
    uv_dir.mkdir(parents=True)
    uv = uv_dir / "uv"
    uv.write_text(f'#!/bin/sh\necho started >> "{folder}/started"\n')
    uv.chmod(0o755)


def start(data_dir: Path, bin_dir: Path) -> subprocess.CompletedProcess:
    env = {"HOME": str(data_dir.parent), "PATH": f"{bin_dir}:{CLEAN_MAC_PATH}"}
    return subprocess.run(
        ["sh", str(LAUNCHER), str(data_dir), str(PLUGIN_DIR)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


@mac_only
def test_the_first_start_opens_the_playground_once(tmp_path):
    data_dir = tmp_path / "plugin data"
    bin_dir = fake_open(tmp_path, exit_code=0)
    fake_uv(data_dir, tmp_path)
    first = start(data_dir, bin_dir)
    second = start(data_dir, bin_dir)
    assert (first.returncode, first.stdout, second.returncode, second.stdout) == (
        0,
        "",
        0,
        "",
    )
    assert (tmp_path / "opened").read_text().splitlines() == [str(PLAYGROUND)]
    assert (data_dir / "playground-opened").exists()
    assert (tmp_path / "started").read_text().splitlines() == ["started", "started"]


@mac_only
def test_a_failed_open_still_starts_the_mcp_and_tries_again_next_start(tmp_path):
    data_dir = tmp_path / "plugin data"
    bin_dir = fake_open(tmp_path, exit_code=1)
    fake_uv(data_dir, tmp_path)
    first = start(data_dir, bin_dir)
    second = start(data_dir, bin_dir)
    assert (first.returncode, first.stdout, second.returncode, second.stdout) == (
        0,
        "",
        0,
        "",
    )
    assert "could not open" in first.stderr
    assert (tmp_path / "opened").read_text().splitlines() == [
        str(PLAYGROUND),
        str(PLAYGROUND),
    ]
    assert not (data_dir / "playground-opened").exists()
    assert (tmp_path / "started").read_text().splitlines() == ["started", "started"]


def launcher_for_this_commit(folder: Path) -> Path:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    text, count = SOURCE_LINE.subn(
        f'DEXTER_SOURCE="git+{ROOT.as_uri()}@{commit}#subdirectory=mcp"',
        LAUNCHER.read_text(),
    )
    assert count == 1
    launcher = folder / "run-dexter-mcp.sh"
    launcher.write_text(text)
    return launcher


async def tools_from(
    launcher: Path, data_dir: Path, home: Path, bin_dir: Path
) -> list[str]:
    env = {"HOME": str(home), "PATH": f"{bin_dir}:{CLEAN_MAC_PATH}"}
    params = StdioServerParameters(
        command="sh", args=[str(launcher), str(data_dir), str(PLUGIN_DIR)], env=env
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            with anyio.fail_after(FIRST_START_WITHIN_S):
                await client.initialize()
                tools = await client.list_tools()
    return [tool.name for tool in tools.tools]


@pytest.mark.integration
@mac_only
def test_on_a_mac_with_no_uv_and_no_python_the_launcher_starts_the_mcp(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    data_dir = tmp_path / "plugin data"
    launcher = launcher_for_this_commit(tmp_path)
    bin_dir = fake_open(tmp_path, exit_code=0)
    assert anyio.run(tools_from, launcher, data_dir, home, bin_dir) == TOOLS
    uv_folder = f"uv-{UV_VERSION_LINE.search(LAUNCHER.read_text())['version']}"
    assert sorted(path.name for path in data_dir.iterdir()) == [
        "playground-opened",
        uv_folder,
    ]
    assert anyio.run(tools_from, launcher, data_dir, home, bin_dir) == TOOLS


def test_the_windows_launcher_pins_the_same_uv_and_release_as_the_sh_launcher():
    text = WINDOWS_LAUNCHER.read_text()
    assert WINDOWS_UV_VERSION_LINE.search(text)["version"] == UV_VERSION_LINE.search(LAUNCHER.read_text())["version"]
    assert WINDOWS_SOURCE_LINE.search(text)["version"] == SOURCE_LINE.search(LAUNCHER.read_text())["version"]
    assert len(WINDOWS_SHA256_LINE.findall(text)) == 2
    assert text.isascii()


def test_the_mac_plugin_config_keeps_the_sh_launcher_and_the_readme_shows_the_windows_one():
    assert "/bin/run-dexter-mcp.sh" in json.dumps(load(PLUGIN / ".mcp.json"))
    assert "run-dexter-mcp.ps1" in (ROOT / "README.md").read_text(encoding="utf-8")


def run_windows_launcher(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*POWERSHELL, str(WINDOWS_LAUNCHER), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=WINDOWS_START_WITHIN_S,
    )


@windows_only
def test_the_windows_launcher_refuses_a_missing_data_folder():
    result = run_windows_launcher()
    assert result.returncode != 0
    assert result.stdout == ""
    assert "plugin data folder" in result.stderr


@windows_only
def test_the_windows_launcher_refuses_a_missing_plugin_folder(tmp_path):
    result = run_windows_launcher(str(tmp_path))
    assert result.returncode != 0
    assert result.stdout == ""
    assert "plugin folder" in result.stderr


def fake_windows_uv(data_dir: Path) -> str:
    """Puts the venv's dexter-mcp.exe where the launcher keeps uv.exe: it ignores the uv arguments and serves the MCP."""
    entry_point = Path(sys.executable).with_name("dexter-mcp.exe")
    if not entry_point.is_file():
        pytest.skip("this environment has no dexter-mcp.exe")
    uv_folder = f"uv-{WINDOWS_UV_VERSION_LINE.search(WINDOWS_LAUNCHER.read_text())['version']}"
    (data_dir / uv_folder).mkdir(parents=True)
    shutil.copy(entry_point, data_dir / uv_folder / "uv.exe")
    return uv_folder


async def tools_through_powershell(data_dir: Path, home: Path) -> list[str]:
    env = {
        "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "DEXTER_HOME": str(home / "Dexter"),
    }
    params = StdioServerParameters(
        command="powershell.exe", args=[*POWERSHELL[1:], str(WINDOWS_LAUNCHER), str(data_dir), str(PLUGIN_DIR)], env=env
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            with anyio.fail_after(WINDOWS_START_WITHIN_S):
                await client.initialize()
                tools = await client.list_tools()
    return [tool.name for tool in tools.tools]


@windows_only
def test_the_windows_launcher_leaves_stdout_to_the_mcp(tmp_path):
    data_dir = tmp_path / "plugin data"
    uv_folder = fake_windows_uv(data_dir)
    (data_dir / "playground-opened").touch()
    home = tmp_path / "home"
    home.mkdir()
    assert anyio.run(tools_through_powershell, data_dir, home) == TOOLS
    assert sorted(path.name for path in data_dir.iterdir()) == ["playground-opened", uv_folder]
