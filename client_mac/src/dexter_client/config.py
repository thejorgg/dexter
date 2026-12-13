import os
import sys
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from vla_client.session import Phase, SessionState

APP_NAME = "Dexter"
LOG_RETENTION_S = 7 * 24 * 3600
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
HOME_VARIABLE = "DEXTER_HOME"
WINDOWS = sys.platform == "win32"


def local_app_data() -> Path:
    folder = os.environ.get("LOCALAPPDATA")
    return Path(folder) if folder else Path.home() / "AppData" / "Local"


def app_support_dir() -> Path:
    home = os.environ.get(HOME_VARIABLE)
    if home:
        return Path(home)
    if WINDOWS:
        return local_app_data() / APP_NAME
    return Path.home() / "Library" / "Application Support" / APP_NAME


def logs_dir() -> Path:
    home = os.environ.get(HOME_VARIABLE)
    if home:
        return Path(home) / "Logs"
    if WINDOWS:
        return local_app_data() / APP_NAME / "Logs"
    return Path.home() / "Library" / "Logs" / APP_NAME


class Settings(BaseSettings):

    model_config = SettingsConfigDict(env_prefix="DEXTER_", extra="ignore")

    server_url: str | None = None
    api_key: str | None = None
    takeover_s: float = Field(default=1.0, gt=0)
    local_server_from: str | None = None
    local_start_s: float = Field(default=1800.0, gt=0)

    @field_validator("server_url", "api_key", "local_server_from")
    @classmethod
    def read_empty_as_none(cls, value: str | None) -> str | None:
        return value or None


SELF_HOSTED_SCHEMES = ("ws://", "wss://")
API_SCHEME = "https://"
HOSTED_URL = "https://api.steelmanlabs.com"
WAITLIST_URL = "https://demo.steelmanlabs.com/waitlist"
WAITLIST_TIMEOUT_S = 15.0
DEFAULT_OWN_URL = "ws://127.0.0.1:8765/ws"

SETUP_FILE = "server.json"
USAGE_FILE = "usage.json"
KEYCHAIN_SERVICE = "Dexter"
KEYCHAIN_ACCOUNT = "api-key"
RUNS_HERE = "runs_here"

SERVER_SOURCE = "git+https://github.com/Steelman-Labs/dexter@v{version}#subdirectory=server"
SERVER_PYTHON = "3.13"
UV_VARIABLE = "UV"
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 8765
MLX_DEVICE = "mlx"
MLX_MIN_MACOS = 14
LOCAL_SERVER_POLL_S = 2.0
STOP_WITHIN_S = 10.0

DISTRIBUTION = "dexter-client"
LOCK_FILE_NAME = "screen.lock"
HOLDER_SEPARATOR = " "
KEY_REFUSED_TEXT = (
    "The server refused the API key. Call setup to enter a new key. "
    "If DEXTER_API_KEY is set in the environment of the dexter-mcp command, change it there instead and restart the MCP."
)
START_TIMEOUT_S = 5.0
STOP_JOIN_S = 5.0

APP_SUFFIX = ".app"
PS_TIMEOUT_S = 5.0
PROBE_MODULE = "dexter_client.permissions_mac"
PYOBJC_IMPORT_AND_EXIT_S = 10.0
MAC_NO_RESTART_TEXT = "If macOS offers Quit & Reopen, choose Later. Dexter-1 needs no restart."
MAC_RECONNECT_TEXT = (
    "Accessibility is on, but this running MCP started before it was on and cannot move the mouse yet. "
    "Reconnect the dexter MCP: in Claude Code, run /mcp, pick dexter and choose Reconnect. The conversation stays. "
    "Then call act again."
)
WINDOWS_NO_RESTART_TEXT = "Dexter-1 needs no restart."
WINDOWS_RECONNECT_TEXT = (
    "This running MCP cannot move the mouse yet. "
    "Reconnect the dexter MCP: in Claude Code, run /mcp, pick dexter and choose Reconnect. The conversation stays. "
    "Then call act again."
)
NO_RESTART_TEXT = WINDOWS_NO_RESTART_TEXT if WINDOWS else MAC_NO_RESTART_TEXT
RECONNECT_TEXT = WINDOWS_RECONNECT_TEXT if WINDOWS else MAC_RECONNECT_TEXT
WINDOWS_NOT_APPS = frozenset({
    "bash", "cmd", "conhost", "csrss", "dexter-mcp", "explorer", "git", "node", "openconsole", "powershell", "pwsh",
    "py", "python", "pythonw", "services", "sh", "smss", "svchost", "uv", "uvx", "userinit", "wininit", "winlogon",
    "wsl", "zsh",
})  # fmt: skip
UIPI_TEXT = (
    "The active window belongs to a program that runs as administrator, and this MCP does not. "
    "Windows drops the mouse and key input Dexter-1 sends to it."
)

MAX_WAIT_S = 20.0
MAX_POINTER_TIMEOUT_S = 60.0
SHUTDOWN_JOIN_S = 10.0
PLAYER_POLL_S = 0.05
OPENING_PHASES = (Phase.OPENING, Phase.RECONNECTING)
SHOWN_SIDE = 1280
IMAGE_MAX_SIDE = 2576
IMAGE_MAX_TOKENS = 4784
IMAGE_TOKEN_SIDE = 28
HAND_STOPPED_GAP_S = 0.25
TOOK_CONTROL = SessionState(
    Phase.CLOSED,
    "the user took control of the mouse. Ask the user before you go on. Then call close, and the next act opens a new "
    "session",
)

MAX_CLICK_COUNT = 3
DRAG_STEPS = 20
DRAG_STEP_S = 0.01
DRAG_HOLD_S = 0.1
