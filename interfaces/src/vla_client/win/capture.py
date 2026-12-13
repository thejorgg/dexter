"""Screen capture on Windows: a background thread grabs the primary monitor, and the cursor is painted in.

DXGI Desktop Duplication (dxcam) is the default grabber; GDI (mss) is the fallback. Neither draws the cursor,
so each frame carries a snapshot of it that newest() paints into the view.
"""

import io
import logging
import os
import random
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import numpy as np
from PIL import Image

from vla_client.config import (
    CAPTURE_FIRST_FRAME_TIMEOUT_S,
    CAPTURE_STALL_S,
    CAPTURE_THREAD_JOIN_S,
    CURSOR_CACHE_SIZE,
    JPEG_QUALITY,
    START_BUDGET_S,
    START_JITTER_S,
    START_WAITS_S,
    STREAM_FPS,
    WIN_CAPTURE_VARIABLE,
)
from vla_client.screen import (
    CaptureLost,
    CaptureRestart,
    ScreenStream,
    StreamEndedBySystem,
    StreamFrame,
    crop_box,
    fit_pixels,
    resize_pixels,
)
from vla_client.win import win32
from vla_client.win.coords import Units, detect_units, screen_change
from vla_protocol import Rect

log = logging.getLogger(__name__)

GRABBER_KINDS = ("auto", "dxgi", "gdi")
OPAQUE = 255
MASK_SET = 127
SAME_SCALE = 1e-6

# dxcam returns the existing camera for an output until it is released. A capture thread stuck in a grab still holds
# its camera, so a new run must not get that camera too: two threads would drive the same COM objects, and the old
# thread's release would pull the camera from under the new run.
_cameras_lock = threading.Lock()
_cameras_in_use: set[int] = set()


class ScreenChanged(RuntimeError):
    """The primary monitor's resolution, scaling or layout changed, so the stream's units are stale.

    A restart cannot fix that: the stream would grab the old rect and every click would miss. The capture ends, and
    the next session reads the screen again.
    """

    def __init__(self, change: str) -> None:
        super().__init__(f"{change}; start a new session to use the new screen")


@dataclass(frozen=True, eq=False)
class CursorSprite:
    bgra: np.ndarray
    invert: np.ndarray
    hotspot: tuple[int, int]


@dataclass(frozen=True)
class CursorSnapshot:
    sprite: CursorSprite
    left: int
    top: int


@dataclass(frozen=True)
class Shot:
    pixels: np.ndarray
    cursor: CursorSnapshot | None
    captured_at: float
    number: int


def monochrome_sprite(mask: np.ndarray, hotspot: tuple[int, int]) -> CursorSprite:
    """A 1-bit cursor: the AND mask on top of the XOR mask, each half the bitmap's height."""
    height = mask.shape[0] // 2
    and_bits = mask[:height, :, 0] > MASK_SET
    xor_bits = mask[height : 2 * height, :, 0] > MASK_SET
    bgra = np.zeros((height, mask.shape[1], 4), dtype=np.uint8)
    bgra[:, :, :3] = np.where(xor_bits & ~and_bits, OPAQUE, 0)[:, :, None]
    bgra[:, :, 3] = np.where(and_bits, 0, OPAQUE)
    return CursorSprite(bgra, and_bits & xor_bits, hotspot)


def color_sprite(color: np.ndarray, mask: np.ndarray | None, hotspot: tuple[int, int]) -> CursorSprite:
    """A colour cursor: its own alpha if it has one, else the AND mask, where set bits with colour invert."""
    bgra = color.copy()
    if bgra[:, :, 3].any() or mask is None:
        return CursorSprite(bgra, np.zeros(bgra.shape[:2], dtype=bool), hotspot)
    and_bits = mask[: bgra.shape[0], :, 0] > MASK_SET
    bgra[:, :, 3] = np.where(and_bits, 0, OPAQUE)
    return CursorSprite(bgra, and_bits & bgra[:, :, :3].any(axis=2), hotspot)


def paint_cursor(pixels: np.ndarray, sprite: CursorSprite, left: int, top: int) -> None:
    """Blend the sprite into the BGRA pixels in place, with its top-left corner at (left, top)."""
    height, width = pixels.shape[:2]
    sprite_h, sprite_w = sprite.bgra.shape[:2]
    x0, y0 = max(left, 0), max(top, 0)
    x1, y1 = min(left + sprite_w, width), min(top + sprite_h, height)
    if x0 >= x1 or y0 >= y1:
        return
    source = sprite.bgra[y0 - top : y1 - top, x0 - left : x1 - left]
    invert = sprite.invert[y0 - top : y1 - top, x0 - left : x1 - left]
    target = pixels[y0:y1, x0:x1, :3]
    alpha = source[:, :, 3:4].astype(np.uint16)
    blended = (source[:, :, :3] * alpha + target * (OPAQUE - alpha) + OPAQUE // 2) // OPAQUE
    target[:] = blended.astype(np.uint8)
    target[invert] = OPAQUE - target[invert]


def scale_sprite(sprite: CursorSprite, factor_x: float, factor_y: float) -> CursorSprite:
    if abs(factor_x - 1) < SAME_SCALE and abs(factor_y - 1) < SAME_SCALE:
        return sprite
    height, width = sprite.bgra.shape[:2]
    size = (max(1, round(width * factor_x)), max(1, round(height * factor_y)))
    image = Image.fromarray(sprite.bgra, "RGBA").resize(size, Image.Resampling.BILINEAR)
    invert = Image.fromarray(sprite.invert.astype(np.uint8) * OPAQUE, "L").resize(size, Image.Resampling.NEAREST)
    hotspot = (round(sprite.hotspot[0] * factor_x), round(sprite.hotspot[1] * factor_y))
    return CursorSprite(np.asarray(image).copy(), np.asarray(invert) > MASK_SET, hotspot)


class CursorReader:
    """Reads the cursor shape and position; shapes are cached by cursor handle."""

    def __init__(self) -> None:
        self.sprites: dict[int, CursorSprite] = {}

    def read(self) -> CursorSnapshot | None:
        info = win32.cursor_info()
        if info is None or not info.flags & win32.CURSOR_SHOWING or not info.hCursor:
            return None
        sprite = self.sprite(info.hCursor)
        return CursorSnapshot(sprite, info.ptScreenPos.x - sprite.hotspot[0], info.ptScreenPos.y - sprite.hotspot[1])

    def sprite(self, cursor: int) -> CursorSprite:
        sprite = self.sprites.get(cursor)
        if sprite is None:
            if len(self.sprites) >= CURSOR_CACHE_SIZE:
                self.sprites.clear()
            sprite = self.sprites[cursor] = load_sprite(cursor)
        return sprite


def load_sprite(cursor: int) -> CursorSprite:
    icon = win32.icon_info(cursor)
    try:
        hotspot = (icon.xHotspot, icon.yHotspot)
        mask = win32.bitmap_bgra(icon.hbmMask) if icon.hbmMask else None
        if icon.hbmColor:
            return color_sprite(win32.bitmap_bgra(icon.hbmColor), mask, hotspot)
        if mask is None:
            raise RuntimeError("the cursor has neither a colour bitmap nor a mask")
        return monochrome_sprite(mask, hotspot)
    finally:
        win32.delete_object(icon.hbmMask)
        win32.delete_object(icon.hbmColor)


class Grabber(Protocol):
    name: str

    def grab(self) -> np.ndarray | None: ...

    def close(self) -> None: ...


def primary_output(output_info: str) -> tuple[int, int]:
    for line in output_info.splitlines():
        found = re.match(r"Device\[(\d+)\] Output\[(\d+)\]:.*Primary:True", line.strip())
        if found:
            return int(found.group(1)), int(found.group(2))
    raise RuntimeError(f"DXGI lists no primary output: {output_info.strip()!r}")


class DxgiGrabber:
    """DXGI Desktop Duplication through dxcam. grab() returns None while the screen is unchanged."""

    name = "dxgi"

    def __init__(self, primary: Rect) -> None:
        import dxcam  # noqa: PLC0415

        device, output = primary_output(dxcam.output_info())
        self.primary = primary
        camera = dxcam.create(device_idx=device, output_idx=output, output_color="BGRA", processor_backend="numpy")
        with _cameras_lock:
            if id(camera) in _cameras_in_use:
                raise RuntimeError("an earlier capture thread is stuck in a DXGI grab and still holds the camera")
            _cameras_in_use.add(id(camera))
        self.camera = camera
        if (camera.width, camera.height) != (primary.w, primary.h):
            size = f"{camera.width}x{camera.height}"
            self.close()
            raise ScreenChanged(f"the DXGI primary output is {size}, but the stream expects {primary.w}x{primary.h}")

    def grab(self) -> np.ndarray | None:
        frame = self.camera.grab()
        # dxcam rebuilds its duplicator by itself after a mode change and then returns frames of the new size.
        if frame is not None and frame.shape[:2] != (self.primary.h, self.primary.w):
            height, width = frame.shape[:2]
            raise ScreenChanged(
                f"the DXGI frame is {width}x{height}, but the stream expects {self.primary.w}x{self.primary.h}"
            )
        return frame

    def close(self) -> None:
        try:
            self.camera.release()
        finally:
            with _cameras_lock:
                _cameras_in_use.discard(id(self.camera))


class GdiGrabber:
    """GDI BitBlt through mss: slower at 4K (about 60 ms), but works where duplication does not."""

    name = "gdi"

    def __init__(self, primary: Rect) -> None:
        import mss  # noqa: PLC0415
        from mss.exception import ScreenShotError  # noqa: PLC0415

        self.errors = (ScreenShotError,)
        self.source = mss.MSS()
        self.monitor = {"left": primary.x, "top": primary.y, "width": primary.w, "height": primary.h}

    def grab(self) -> np.ndarray:
        try:
            shot = self.source.grab(self.monitor)
        except self.errors as error:
            raise StreamEndedBySystem(f"the GDI screen grab failed: {error}") from error
        return np.frombuffer(shot.raw, dtype=np.uint8).reshape(shot.height, shot.width, 4)

    def close(self) -> None:
        self.source.close()


def grabber_kind(kind: str | None) -> str:
    chosen = (kind or os.environ.get(WIN_CAPTURE_VARIABLE) or "auto").strip().lower()
    if chosen not in GRABBER_KINDS:
        raise ValueError(f"{WIN_CAPTURE_VARIABLE} must be one of {', '.join(GRABBER_KINDS)}, got {chosen!r}")
    return chosen


def open_grabber(primary: Rect, kind: str | None = None) -> Grabber:
    chosen = grabber_kind(kind)
    if chosen == "gdi":
        return GdiGrabber(primary)
    try:
        return DxgiGrabber(primary)
    except ScreenChanged:
        raise
    except Exception as error:
        if chosen == "dxgi":
            raise
        log.warning("DXGI desktop duplication is unavailable, so the slower GDI grab is used: %s", error)
        return GdiGrabber(primary)


class CaptureRun:
    """One start of the stream: the state its thread writes. A stuck thread from an old run cannot touch a new one."""

    def __init__(self) -> None:
        self.changed = threading.Condition()
        self.stopping = threading.Event()
        self.shot: Shot | None = None
        self.failure: str | None = None
        self.interrupted_since: float | None = None
        self.restart_notes: list[CaptureRestart] = []
        self.thread: threading.Thread | None = None
        self.grabber: Grabber | None = None


class WinScreenStream(ScreenStream):
    """Grabs the primary monitor at fps on a daemon thread. Pixels are physical; the display is in Units."""

    def __init__(
        self,
        units: Units,
        fps: float = STREAM_FPS,
        open_grabber: Callable[[Rect], Grabber] = open_grabber,
        read_cursor: Callable[[], CursorSnapshot | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        screen_change: Callable[[], str | None] | None = None,
    ) -> None:
        if fps <= 0:
            raise ValueError(f"fps must be positive, got {fps}")
        self.units = units
        self.fps = fps
        self.open_grabber = open_grabber
        self.screen_change = screen_change
        self.read_cursor = read_cursor if read_cursor is not None else CursorReader().read
        self.clock = clock
        self.run: CaptureRun | None = None
        self.notes: list[CaptureRestart] = []
        self.cursor_failed = False
        self.screen_check_failed = False

    def start(self, display: Rect) -> None:
        if self.run is not None:
            raise RuntimeError("screen stream is already started")
        if display != self.units.logical:
            raise ValueError(f"only the primary display {self.units.logical} can be streamed, not {display}")
        run = self.run = CaptureRun()
        self.notes = run.restart_notes
        run.thread = threading.Thread(target=self.capture, args=(run,), name="vla-win-capture", daemon=True)
        run.thread.start()
        with run.changed:
            run.changed.wait_for(lambda: run.shot is not None or run.failure is not None, CAPTURE_FIRST_FRAME_TIMEOUT_S)
            failure, arrived = run.failure, run.shot is not None
        if failure is not None or not arrived:
            self.stop()
            raise RuntimeError(f"screen capture did not start: {failure or 'no frame within the time limit'}")

    def shot(self) -> Shot:
        run = self.run
        if run is None:
            raise RuntimeError("screen stream is not started")
        with run.changed:
            if run.failure is None and self.interrupted(run):
                number = run.shot.number if run.shot is not None else 0
                recovered = run.changed.wait_for(
                    lambda: run.failure is not None or (run.shot is not None and run.shot.number > number),
                    START_BUDGET_S,
                )
                if not recovered:
                    self.lose(run, f"the screen grab did not recover within {START_BUDGET_S:g} s")
            if run.failure is not None:
                raise CaptureLost(f"screen capture lost: {run.failure}")
            if run.shot is None:
                raise RuntimeError("screen stream has no frame yet")
            return run.shot

    def interrupted(self, run: CaptureRun) -> bool:
        since = run.interrupted_since
        return since is not None and self.clock() - since > CAPTURE_STALL_S

    def latest(self) -> StreamFrame:
        shot = self.shot()
        pixels = shot.pixels.copy()
        if shot.cursor is not None:
            paint_cursor(
                pixels,
                shot.cursor.sprite,
                shot.cursor.left - self.units.primary.x,
                shot.cursor.top - self.units.primary.y,
            )
        return StreamFrame(pixels, shot.captured_at, shot.number, self.units.logical)

    def check(self) -> None:
        self.shot()

    def restarts(self) -> tuple[CaptureRestart, ...]:
        return tuple(self.notes)

    def stop(self) -> None:
        run, self.run = self.run, None
        if run is None:
            return
        run.stopping.set()
        with run.changed:
            run.changed.notify_all()
        if run.thread is not None and run.thread is not threading.current_thread():
            run.thread.join(CAPTURE_THREAD_JOIN_S)
            if run.thread.is_alive():
                log.warning("The screen capture thread is stuck in a grab and is left to end by itself")

    def lose(self, run: CaptureRun, problem: str) -> None:
        if run.failure is None:
            run.failure = problem
            log.error("Screen capture is lost: %s", problem)
        run.changed.notify_all()

    def capture(self, run: CaptureRun) -> None:
        try:
            run.grabber = self.open_grabber(self.units.primary)
            log.info("Screen capture uses the %s grabber", run.grabber.name)
            self.loop(run, run.grabber)
        except BaseException as error:  # noqa: BLE001
            with run.changed:
                self.lose(run, f"{type(error).__name__}: {error}")
        finally:
            if run.grabber is not None:
                close_quietly(run.grabber)
                run.grabber = None

    def loop(self, run: CaptureRun, grabber: Grabber) -> None:
        interval = 1.0 / self.fps
        pixels: np.ndarray | None = None
        number = 0
        next_at = self.clock()
        while not run.stopping.is_set():
            self.check_screen()
            with run.changed:
                run.interrupted_since = self.clock()
            began = self.clock()
            try:
                grabbed = grabber.grab()
            except ScreenChanged:
                raise
            except Exception as error:  # noqa: BLE001
                run.grabber = None
                restarted, grabbed = self.restart(run, grabber, error)
                if restarted is None:
                    return
                grabber = run.grabber = restarted
            else:
                took = self.clock() - began
                if took > CAPTURE_STALL_S and pixels is not None:
                    self.note(run, CaptureRestart(f"the screen grab stalled for {took:.1f} s", took, True))
            if grabbed is not None:
                pixels = grabbed
            if pixels is None:
                next_at = self.wait(run, next_at, interval)
                continue
            number += 1
            shot = Shot(pixels, self.cursor(), time.monotonic(), number)
            with run.changed:
                if run.stopping.is_set():
                    return
                run.shot = shot
                run.interrupted_since = None
                run.changed.notify_all()
            next_at = self.wait(run, next_at, interval)

    def check_screen(self) -> None:
        if self.screen_change is None:
            return
        try:
            change = self.screen_change()
        except Exception:
            if not self.screen_check_failed:
                log.exception("Reading the screen layout failed, so a change of it goes unnoticed until it works again")
            self.screen_check_failed = True
            return
        self.screen_check_failed = False
        if change is not None:
            raise ScreenChanged(change)

    def wait(self, run: CaptureRun, next_at: float, interval: float) -> float:
        with run.changed:
            run.interrupted_since = None
        next_at += interval
        now = self.clock()
        if next_at < now:
            next_at = now
        run.stopping.wait(next_at - now)
        return next_at

    def cursor(self) -> CursorSnapshot | None:
        try:
            return self.read_cursor()
        except Exception:
            if not self.cursor_failed:
                log.exception("Reading the cursor failed, so frames show no cursor until it works again")
            self.cursor_failed = True
            return None

    def restart(self, run: CaptureRun, grabber: Grabber, error: Exception) -> tuple[Grabber | None, np.ndarray | None]:
        began = self.clock()
        log.warning("The screen grab failed, so the grabber restarts: %s", error)
        close_quietly(grabber)
        failures: list[str] = []
        deadline = began + START_BUDGET_S
        for wait_s in START_WAITS_S:
            if wait_s > 0 and run.stopping.wait(wait_s + random.uniform(0, START_JITTER_S)):
                return None, None
            if self.clock() >= deadline:
                break
            try:
                fresh = self.open_grabber(self.units.primary)
            except ScreenChanged:
                raise
            except Exception as failed:  # noqa: BLE001
                failures.append(f"{type(failed).__name__}: {failed}")
                continue
            try:
                grabbed = fresh.grab()
            except Exception as failed:  # noqa: BLE001
                close_quietly(fresh)
                if isinstance(failed, ScreenChanged):
                    raise
                failures.append(f"{type(failed).__name__}: {failed}")
                continue
            ended = isinstance(error, StreamEndedBySystem)
            self.note(run, CaptureRestart(f"{type(error).__name__}: {error}", self.clock() - began, ended))
            return fresh, grabbed
        with run.changed:
            self.lose(run, f"the grabber failed with {error} and did not restart: {'; '.join(failures) or 'stopped'}")
        return None, None

    def note(self, run: CaptureRun, restart: CaptureRestart) -> None:
        run.restart_notes.append(restart)
        log.warning("%s", restart.shown())


def close_quietly(grabber: Grabber) -> None:
    try:
        grabber.close()
    except Exception:
        log.exception("Closing the %s grabber failed", grabber.name)


def area_resize() -> Callable[[np.ndarray, int, int], np.ndarray]:
    try:
        import cv2  # noqa: PLC0415
    except ImportError:
        log.warning("OpenCV is not installed, so views are resized with Pillow, which is slower at 4K")
        return resize_pixels

    def resize(bgra: np.ndarray, width: int, height: int) -> np.ndarray:
        return cv2.resize(bgra, (width, height), interpolation=cv2.INTER_AREA)

    return resize


def encode_bgra(bgra: np.ndarray, quality: int) -> bytes:
    height, width = bgra.shape[:2]
    pixels = np.ascontiguousarray(bgra)
    image = Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", pixels.strides[0], 1)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


class WinFrameSource:
    """FrameSource for Windows: each view is cropped from the physical frame and resized to 1 px per unit."""

    def __init__(
        self,
        units: Units | None = None,
        quality: int = JPEG_QUALITY,
        stream: WinScreenStream | None = None,
    ) -> None:
        win32.ensure_dpi_aware()
        units = self.units = units if units is not None else detect_units()
        if stream is None:
            stream = WinScreenStream(units, screen_change=lambda: screen_change(units))
        self.stream = stream
        self.quality = quality
        self.resize = area_resize()
        self.sprites: dict[tuple[CursorSprite, float, float], CursorSprite] = {}

    def start(self, display: Rect) -> None:
        self.stream.start(display)

    def newest(self, rect: Rect) -> bytes:
        return encode_bgra(self.view(self.stream.shot(), rect), self.quality)

    def view(self, shot: Shot, rect: Rect) -> np.ndarray:
        frame = StreamFrame(shot.pixels, shot.captured_at, shot.number, self.units.logical)
        box = crop_box(frame, rect)
        pixels = fit_pixels(frame, rect, self.resize)
        # The cursor is painted in place: never into the shared frame, nor into a read-only array from Pillow.
        if not pixels.flags.writeable or np.shares_memory(pixels, shot.pixels):
            pixels = pixels.copy()
        if shot.cursor is not None:
            factor_x, factor_y = rect.w / box.w, rect.h / box.h
            sprite = self.scaled(shot.cursor.sprite, factor_x, factor_y)
            left = shot.cursor.left - self.units.primary.x - box.x
            top = shot.cursor.top - self.units.primary.y - box.y
            paint_cursor(pixels, sprite, round(left * factor_x), round(top * factor_y))
        return pixels

    def scaled(self, sprite: CursorSprite, factor_x: float, factor_y: float) -> CursorSprite:
        key = (sprite, round(factor_x, 4), round(factor_y, 4))
        scaled = self.sprites.get(key)
        if scaled is None:
            if len(self.sprites) >= CURSOR_CACHE_SIZE:
                self.sprites.clear()
            scaled = self.sprites[key] = scale_sprite(sprite, factor_x, factor_y)
        return scaled

    def check(self) -> None:
        self.stream.check()

    def stop(self) -> None:
        self.stream.stop()

    def restarts(self) -> tuple[CaptureRestart, ...]:
        return self.stream.restarts()
