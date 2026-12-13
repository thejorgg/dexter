import importlib.util
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import numpy as np
import pytest

if sys.platform != "darwin":
    pytest.skip("the ScreenCaptureKit capture child runs on macOS only", allow_module_level=True)

from interfaces.tests.fake_capture_child import (
    FAILING_STARTS_VARIABLE,
    MODE_VARIABLE,
    SCREEN_SHAPE,
    STARTS_FILE_VARIABLE,
    FakeMode,
    screen,
)
from interfaces.tests.fakes import FakeClock
from vla_client import mac as child_capture
from vla_client.mac import NO_FRAME_HELD, ChildCapture
from vla_client.screen import (
    SILENT_FRAME_INTERVALS,
    CaptureLost,
    FrameSlot,
    SampleWatch,
    StreamEndedBySystem,
    StreamSilent,
)
from vla_protocol import Rect

CHILD_DISPLAY = Rect(0, 0, 8, 6)
_HAS_SCK = importlib.util.find_spec("ScreenCaptureKit") is not None
if _HAS_SCK:
    import Foundation
    import libdispatch
    import ScreenCaptureKit as SCK

    from vla_client.mac.capture import SckStream


@pytest.fixture(autouse=True)
def fake_child(monkeypatch, tmp_path):
    monkeypatch.setattr(child_capture, "CHILD_MODULE", "fake_capture_child")
    monkeypatch.setattr(child_capture, "START_WAITS_S", (0.0, 0.01, 0.01, 0.01, 0.01))
    monkeypatch.setattr(child_capture, "START_JITTER_S", 0.0)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    monkeypatch.setenv(STARTS_FILE_VARIABLE, str(tmp_path / "starts"))
    return tmp_path / "starts"


def _capture(monkeypatch, mode: FakeMode, failing_starts: str = "") -> ChildCapture:
    monkeypatch.setenv(MODE_VARIABLE, mode.value)
    monkeypatch.setenv(FAILING_STARTS_VARIABLE, failing_starts)
    return ChildCapture(child_capture.STREAM_FPS)


@pytest.fixture
def started(monkeypatch):
    stream = _capture(monkeypatch, FakeMode.OK)
    stream.start(CHILD_DISPLAY)
    yield stream
    stream.stop()


def test_the_newest_frame_comes_from_the_child_and_an_unchanged_screen_is_reused(started):
    frame = started.latest()
    assert np.array_equal(frame.pixels, screen(1))
    assert frame.pixels.shape == SCREEN_SHAPE
    assert (frame.number, frame.display) == (1, CHILD_DISPLAY)
    assert frame.number > NO_FRAME_HELD
    assert 0 <= time.monotonic() - frame.captured_at < 5
    assert started.latest() is frame
    assert started.restarts() == ()
    slot = FrameSlot(CHILD_DISPLAY)
    slot.put(screen(1), time.monotonic())
    assert slot.get().number > NO_FRAME_HELD


def test_a_child_that_only_sends_broken_frames_loses_the_capture_after_every_start_failed(monkeypatch, fake_child):
    stream = _capture(monkeypatch, FakeMode.BROKEN_FRAME)
    with pytest.raises(
        CaptureLost,
        match="screen capture lost: 5 capture children failed to start within 30 s, the last with: .*broken frame",
    ):
        stream.start(CHILD_DISPLAY)
    with pytest.raises(CaptureLost, match="broken frame"):
        stream.latest()
    stream.stop()
    assert stream.child is None


def test_a_stream_macos_ends_is_restarted_every_time_with_the_new_childs_frame(monkeypatch, fake_child):
    stream = _capture(monkeypatch, FakeMode.ENDED_BY_SYSTEM_ON_SECOND_READ)
    stream.start(CHILD_DISPLAY)
    first_child = stream.child.process
    frames = [stream.latest() for _ in range(3)]
    stream.stop()
    assert [int(frame.pixels[0, 0, 0]) for frame in frames] == [2, 3, 4]
    assert [frame.number for frame in frames] == [2, 3, 4]
    assert first_child.returncode is not None
    restarts = stream.restarts()
    assert [restart.ended_by_system for restart in restarts] == [True, True, True]
    assert all(
        restart.shown().startswith("screen capture restarted after the system ended it, in ") for restart in restarts
    )
    assert "macOS ended it" in restarts[0].reason


def test_a_child_that_fails_for_another_reason_is_restarted_and_the_note_says_why(monkeypatch, fake_child):
    stream = _capture(monkeypatch, FakeMode.FAIL_ON_SECOND_READ)
    stream.start(CHILD_DISPLAY)
    frame = stream.latest()
    stream.stop()
    assert int(frame.pixels[0, 0, 0]) == 2
    (restart,) = stream.restarts()
    assert not restart.ended_by_system
    assert "screen capture restarted after it failed: " in restart.shown()
    assert "display went away" in restart.shown()


def test_a_first_start_that_gets_no_frame_is_tried_again(monkeypatch, fake_child):
    stream = _capture(monkeypatch, FakeMode.OK, failing_starts="1,2")
    stream.start(CHILD_DISPLAY)
    frame = stream.latest()
    stream.stop()
    assert int(frame.pixels[0, 0, 0]) == 3
    assert frame.number == 1
    assert stream.restarts() == ()
    assert fake_child.read_text() == "3"


def test_a_restart_that_gets_no_frame_is_tried_again(monkeypatch, fake_child):
    stream = _capture(monkeypatch, FakeMode.ENDED_BY_SYSTEM_ON_SECOND_READ, failing_starts="2")
    stream.start(CHILD_DISPLAY)
    frame = stream.latest()
    stream.stop()
    assert int(frame.pixels[0, 0, 0]) == 3
    assert len(stream.restarts()) == 1


def test_a_restart_whose_every_start_fails_loses_the_capture_and_says_why(monkeypatch, fake_child):
    stream = _capture(monkeypatch, FakeMode.FAIL_ON_SECOND_READ, failing_starts="2,3,4,5,6")
    stream.start(CHILD_DISPLAY)
    lost = (
        "screen capture lost: 5 capture children failed to start within 30 s, the last with: .*at start 6; "
        "the running child had failed with: .*display went away"
    )
    for _ in range(2):
        with pytest.raises(CaptureLost, match=lost):
            stream.latest()
    stream.stop()
    assert fake_child.read_text() == "6"
    assert stream.restarts() == ()


def test_a_start_that_hangs_ends_at_the_incident_budget(monkeypatch, fake_child):
    monkeypatch.setattr(child_capture, "START_BUDGET_S", 1.0)
    monkeypatch.setattr(child_capture, "CHILD_MODULE", "fake_capture_hang")
    (fake_child.parent / "fake_capture_hang.py").write_text("import sys, time\ntime.sleep(60)\n")
    monkeypatch.setenv("PYTHONPATH", f"{fake_child.parent}{os.pathsep}{Path(__file__).parent}")
    stream = ChildCapture(child_capture.STREAM_FPS)
    started = time.monotonic()
    with pytest.raises(
        CaptureLost, match="1 capture children failed to start within 1 s, the last with: .*did not answer within 1.0 s"
    ):
        stream.start(CHILD_DISPLAY)
    assert time.monotonic() - started < 3
    stream.stop()


def test_screen_recording_off_loses_the_capture_at_once(monkeypatch, fake_child):
    stream = _capture(monkeypatch, FakeMode.RECORDING_OFF_AFTER_FIRST_START)
    stream.start(CHILD_DISPLAY)
    with pytest.raises(CaptureLost, match="screen capture lost: .*Screen Recording is off"):
        stream.latest()
    stream.stop()
    assert fake_child.read_text() == "2"


def test_stop_is_idempotent_and_the_stream_can_start_again(started):
    child = started.child.process
    with pytest.raises(RuntimeError, match="already started"):
        started.start(CHILD_DISPLAY)
    started.stop()
    started.stop()
    assert child.returncode == 0
    with pytest.raises(RuntimeError, match="not started"):
        started.latest()
    started.start(CHILD_DISPLAY)
    assert started.latest().number == 1


def test_the_parent_module_never_loads_screencapturekit():
    probe = textwrap.dedent("""
        import sys
        from vla_client.mac import ChildCapture, SckFrameSource
        print("ScreenCaptureKit" in sys.modules)
        """)
    loaded = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True)
    assert loaded.stdout.strip() == "False"


@pytest.mark.skipif(not _HAS_SCK, reason="ScreenCaptureKit is not installed")
def test_a_live_stream_is_stopped_once_and_a_silent_one_fails_its_reads():
    silent_s = SILENT_FRAME_INTERVALS / 30.0

    def running(clock, sck):
        stream = SckStream(30.0)
        stream.slot = FrameSlot(CHILD_DISPLAY)
        stream.slot.put(np.zeros((6, 8, 4), dtype=np.uint8), time.monotonic())
        stream.watch = SampleWatch(30.0, clock)
        stream.stream = sck
        stream.queue = libdispatch.dispatch_queue_create(b"test.sck_stream", None)
        stream.capturing = True
        return stream

    class FakeSck:
        def __init__(self, stop_error: object = None) -> None:
            self.stop_calls = 0
            self.stop_error = stop_error

        def stopCaptureWithCompletionHandler_(self, handler) -> None:
            self.stop_calls += 1
            handler(self.stop_error)

        def removeStreamOutput_type_error_(self, receiver, output_type, error) -> None:
            return None

    clock, sck = FakeClock(), FakeSck()
    stream = running(clock, sck)
    for _ in range(3):
        clock.now += silent_s
        stream.watch.sample()
        stream.latest()
    stream.stop()
    assert sck.stop_calls == 1
    clock, sck = FakeClock(), FakeSck()
    stream = running(clock, sck)
    clock.now += silent_s + 0.1
    for _ in range(2):
        with pytest.raises(RuntimeError, match="screen stream failed: the stream sent no sample") as failed:
            stream.latest()
        assert type(failed.value.__cause__) is StreamSilent
    stream.stop()
    assert sck.stop_calls == 1
    already_stopped = Foundation.NSError.errorWithDomain_code_userInfo_(
        SCK.SCStreamErrorDomain, SCK.SCStreamErrorAttemptToStopStreamState, None
    )
    clock, sck = FakeClock(), FakeSck(already_stopped)
    stream = running(clock, sck)
    clock.now += silent_s + 0.1
    with pytest.raises(RuntimeError, match="stopCapture says macOS ended it") as failed:
        stream.latest()
    stream.stop()
    assert isinstance(failed.value.__cause__, StreamEndedBySystem)
    assert sck.stop_calls == 1
    clock, sck = FakeClock(), FakeSck("the window server went away")
    stream = running(clock, sck)
    clock.now += silent_s + 0.1
    with pytest.raises(RuntimeError, match="and stopping it failed: stopCapture failed: the window server went away"):
        stream.latest()
    stream.stop()
    assert sck.stop_calls == 1
    clock, sck = FakeClock(), FakeSck(already_stopped)
    stream = running(clock, sck)
    stream.stop()
    assert sck.stop_calls == 1
    clock, sck = FakeClock(), FakeSck("the window server went away")
    stream = running(clock, sck)
    with pytest.raises(RuntimeError, match="stopCapture failed: the window server went away"):
        stream.stop()
