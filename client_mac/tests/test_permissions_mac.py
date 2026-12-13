import json
import sys

import pytest

pytest.importorskip("ApplicationServices")

from dexter_client.permissions import Permission
from dexter_client.permissions_mac import MacPermissions


def probe_command(script: str) -> list[str]:
    return [sys.executable, "-c", script]


def test_the_probe_answer_lists_the_missing_permissions_in_order():
    answer = json.dumps({"Screen Recording": False, "Accessibility": False})
    assert MacPermissions(probe_command(f"print({answer!r})")).missing() == [
        Permission.SCREEN_RECORDING,
        Permission.ACCESSIBILITY,
    ]


def test_a_failed_probe_raises_with_its_stderr():
    with pytest.raises(RuntimeError, match="exit code 3: broken"):
        MacPermissions(probe_command("import sys; sys.stderr.write('broken'); sys.exit(3)")).missing()


def test_a_probe_that_never_answers_raises(monkeypatch):
    monkeypatch.setattr("dexter_client.permissions_mac.PYOBJC_IMPORT_AND_EXIT_S", 0.05)
    with pytest.raises(RuntimeError, match="did not answer"):
        MacPermissions(probe_command("import time; time.sleep(5)")).missing()
