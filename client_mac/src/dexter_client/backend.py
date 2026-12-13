import importlib
import sys

from dexter_client.permissions import WinPermissions
from dexter_client.session import Backend, KeyStatus
from dexter_client.setup import ServerAddress

MAC_BACKEND = "dexter_client.mac_backend"
WINDOWS_BACKEND = "dexter_client.win_backend"
MAC_PERMISSIONS = "dexter_client.permissions_mac"


def make_live_backend(address: ServerAddress, key: KeyStatus, takeover_s: float) -> Backend:
    """The live backend of this platform, imported only here so the other platform's libraries never load."""
    if sys.platform == "win32":
        return importlib.import_module(WINDOWS_BACKEND).WinLiveBackend(address, key, takeover_s)
    if sys.platform == "darwin":
        return importlib.import_module(MAC_BACKEND).LiveBackend(address, key, takeover_s)
    raise RuntimeError(f"Dexter-1 drives macOS and Windows; this is {sys.platform}.")


def default_permissions():
    """The permission check of this platform: macOS TCC, or the no-op WinPermissions."""
    if sys.platform == "win32":
        return WinPermissions()
    return importlib.import_module(MAC_PERMISSIONS).MacPermissions()
