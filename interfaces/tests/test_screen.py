import io
import threading

import numpy as np
import pytest
from PIL import Image

from interfaces.tests.fakes import (
    DISPLAY,
    FakeClock,
    FakeDesktop,
    FakeSessionServer,
    release_after_first_image,
    wait_until,
)
from vla_client.screen import (
    JPEG_QUALITY,
    SILENT_FRAME_INTERVALS,
    CaptureRestart,
    SampleWatch,
    StreamFrame,
    StreamSilent,
    crop_box,
    crop_pixels,
    encode_jpeg,
    fit_pixels,
    resize_pixels,
)
from vla_client.session import FixedEndpoint, Phase, PointerHow, ThinSession
from vla_protocol import ObsMessage, Platform, Rect, WarmupMessage


def frame_of(width: int, height: int) -> StreamFrame:
    pixels = np.zeros((height, width, 4), dtype=np.uint8)
    pixels[:, :, 0] = np.arange(width, dtype=np.uint8) % 251
    return StreamFrame(pixels, 0.0, 1, Rect(0, 0, width // 2, height // 2))


def test_the_crop_scales_with_the_pixels_per_point_and_stays_inside_the_display():
    frame = frame_of(200, 100)
    assert crop_pixels(frame, Rect(10, 5, 40, 20)).shape[:2] == (40, 80)
    with pytest.raises(ValueError, match="not inside the streamed display"):
        crop_pixels(frame, Rect(90, 40, 20, 20))


def test_the_jpeg_is_the_crop_and_a_silent_stream_fails():
    pixels = np.zeros((DISPLAY.h, DISPLAY.w, 4), dtype=np.uint8)
    pixels[:, :, 2] = 255
    image = Image.open(io.BytesIO(encode_jpeg(StreamFrame(pixels, 0.0, 1, DISPLAY), Rect(0, 0, 100, 60))))
    assert JPEG_QUALITY == 50
    assert (image.size, image.format) == ((100, 60), "JPEG")
    assert image.convert("RGB").getpixel((50, 30)) == pytest.approx((255, 0, 0), abs=6)
    clock = FakeClock()
    watch = SampleWatch(30.0, clock)
    limit_s = SILENT_FRAME_INTERVALS / 30.0
    clock.now += limit_s
    watch.require_alive()
    watch.sample()
    clock.now += limit_s + 0.1
    with pytest.raises(StreamSilent, match="no sample for 1.1 s"):
        watch.require_alive()


class _JpegSource:
    def __init__(self) -> None:
        self.rects: list[Rect] = []
        self.started = self.stopped = False

    def start(self, display: Rect) -> None:
        self.started = True

    def newest(self, rect: Rect) -> bytes:
        self.rects.append(rect)
        return b"\xff\xd8 a browser's own JPEG, which nothing decodes \xff\xd9"

    def check(self) -> None:
        return None

    def stop(self) -> None:
        self.stopped = True

    def restarts(self) -> tuple:
        return ()


def test_a_source_that_has_jpeg_reaches_the_server_as_it_is():
    jpeg = b"\xff\xd8 a browser's own JPEG, which nothing decodes \xff\xd9"
    with FakeSessionServer(on_message=release_after_first_image()) as server:
        source = _JpegSource()
        session = ThinSession(FixedEndpoint(server.url, "k"), FakeDesktop(), source, Platform.LINUX, "0.1.0")
        session.open()
        assert wait_until(lambda: session.state().phase is Phase.READY), session.state().shown()
        end = session.play_pointer("click", None, 10.0, threading.Event())
        session.close()
    assert end.how is PointerHow.RELEASED
    messages = server.connections[0].received
    assert messages[0].platform.value == "linux"
    sent = [m.jpeg for m in messages if isinstance(m, WarmupMessage | ObsMessage) and m.jpeg is not None]
    assert sent == [jpeg] * len(sent)
    assert len(sent) >= 2
    assert (source.started, source.stopped) == (True, True)
    assert {DISPLAY} <= set(source.rects)


def test_fit_pixels_gives_one_pixel_per_unit_from_a_physical_frame():
    pixels = np.zeros((2160, 3840, 4), dtype=np.uint8)
    pixels[:, :, 1] = 200
    frame = StreamFrame(pixels, 0.0, 1, Rect(0, 0, 2194, 1234))
    for rect in (Rect(341, 126, 1512, 982), Rect(0, 0, 2194, 1234), Rect(2000, 1000, 194, 234), Rect(5, 7, 1, 1)):
        fitted = fit_pixels(frame, rect)
        assert fitted.shape == (rect.h, rect.w, 4)
        assert int(fitted[rect.h // 2, rect.w // 2, 1]) == 200
    box = crop_box(frame, Rect(341, 126, 1512, 982))
    assert box == Rect(597, 221, 2646, 1719)
    calls = []

    def recording_resize(bgra, width, height):
        calls.append((bgra.shape, width, height))
        return resize_pixels(bgra, width, height)

    assert fit_pixels(frame, Rect(10, 10, 100, 50), recording_resize).shape == (50, 100, 4)
    assert calls == [((88, 175, 4), 100, 50)]


def test_fit_pixels_leaves_a_frame_that_already_has_one_pixel_per_unit_as_it_is():
    pixels = np.arange(60 * 80 * 4, dtype=np.uint32).astype(np.uint8).reshape(60, 80, 4)
    frame = StreamFrame(pixels, 0.0, 1, Rect(0, 0, 80, 60))

    def no_resize(bgra, width, height):
        raise AssertionError("an exact crop needs no resize")

    fitted = fit_pixels(frame, Rect(10, 20, 30, 40), no_resize)
    assert np.array_equal(fitted, pixels[20:60, 10:40])


def test_resize_pixels_keeps_the_channel_order_and_alpha():
    bgra = np.zeros((40, 70, 4), dtype=np.uint8)
    bgra[:, :, 0], bgra[:, :, 1], bgra[:, :, 2], bgra[:, :, 3] = 10, 20, 30, 0
    resized = resize_pixels(bgra, 40, 23)
    assert resized.shape == (23, 40, 4)
    assert tuple(int(v) for v in resized[11, 20, :3]) == (10, 20, 30)


def test_a_restart_the_system_caused_says_so_without_naming_an_os():
    assert CaptureRestart("x", 1.25, True).shown() == "screen capture restarted after the system ended it, in 1.2 s"
    assert CaptureRestart("boom", 0.5, False).failure() == "screen capture restarted after it failed: boom"
