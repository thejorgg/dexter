import json
import subprocess
import sys
from collections.abc import Sequence

from ApplicationServices import (
    AXIsProcessTrusted,
    AXIsProcessTrustedWithOptions,
    kAXTrustedCheckOptionPrompt,
)
from Quartz import CGPreflightScreenCaptureAccess, CGRequestScreenCaptureAccess

from dexter_client.config import PROBE_MODULE, PS_TIMEOUT_S, PYOBJC_IMPORT_AND_EXIT_S, RECONNECT_TEXT
from dexter_client.permissions import Permission, PermissionMissing


class MacPermissions:
    def __init__(self, probe_command: Sequence[str] = (sys.executable, "-m", PROBE_MODULE)) -> None:
        self.probe_command = tuple(probe_command)

    def missing(self) -> list[Permission]:
        try:
            done = subprocess.run(
                self.probe_command,
                capture_output=True,
                text=True,
                timeout=PYOBJC_IMPORT_AND_EXIT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"The permission check did not answer within {PYOBJC_IMPORT_AND_EXIT_S:g} s.") from error
        if done.returncode != 0:
            raise RuntimeError(f"The permission check failed with exit code {done.returncode}: {done.stderr.strip()}")
        granted = json.loads(done.stdout)
        return [permission for permission in Permission if not granted[permission.value]]

    def request(self, permission: Permission) -> None:
        if permission is Permission.SCREEN_RECORDING:
            CGRequestScreenCaptureAccess()
        else:
            AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})

    def open_pane(self, permission: Permission) -> None:
        subprocess.run(["open", permission.pane_url], check=True, timeout=PS_TIMEOUT_S)

    def require_trusted_here(self) -> None:
        if not AXIsProcessTrusted():
            raise PermissionMissing(RECONNECT_TEXT)


def main() -> None:
    granted = {
        Permission.SCREEN_RECORDING.value: bool(CGPreflightScreenCaptureAccess()),
        Permission.ACCESSIBILITY.value: bool(AXIsProcessTrusted()),
    }
    sys.stdout.write(json.dumps(granted) + "\n")


if __name__ == "__main__":
    main()
