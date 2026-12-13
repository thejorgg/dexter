import importlib
import logging
import threading
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Protocol

import httpx

from dexter_client.config import KEY_REFUSED_TEXT
from dexter_client.filelock import Holder, ScreenBusy, ScreenLock, read_holder
from dexter_client.mouse import RawMouse
from dexter_client.player import Player
from vla_client.screen import WindowInfo
from vla_client.session import (
    HostedApi,
    KeyRefused,
    Refused,
    Session,
    SessionState,
)
from vla_protocol import Rect

log = logging.getLogger(__name__)

UserMouseHandler = Callable[[float], None]


class KeyRefusedError(Exception):

    def __init__(self) -> None:
        super().__init__(KEY_REFUSED_TEXT)


class KeyStatus:

    def __init__(self) -> None:
        self.refused = False

    def mark_refused(self) -> None:
        self.refused = True

    def require(self) -> None:
        if self.refused:
            raise KeyRefusedError


class UserMouseWatch(Protocol):
    def stop(self) -> None: ...


class Backend(Protocol):

    takeover_s: float
    mouse: RawMouse

    def displays(self) -> tuple[Rect, ...]: ...

    def windows(self) -> tuple[WindowInfo, ...]: ...

    def new_session(self) -> Session: ...

    def watch_user_mouse(self, on_user_mouse: Callable[[float], None]) -> UserMouseWatch: ...


@dataclass(frozen=True)
class Live:
    session: Session
    watch: UserMouseWatch
    player: Player


class SessionHost:

    def __init__(
        self,
        backend: Backend,
        lock: ScreenLock,
        check_permissions: Callable[[], None],
        key: KeyStatus,
    ) -> None:
        self.backend = backend
        self.lock = lock
        self.check_permissions = check_permissions
        self.key = key
        self.lifecycle = threading.RLock()
        self.guard = threading.Lock()
        self.live: Live | None = None
        self.ended: SessionState | None = None

    def open(self) -> Player:
        with self.lifecycle:
            self.key.require()
            if self.held():
                raise Refused("a session is held; call close first")
            self.check_permissions()
            self.lock.acquire()
            session, watch = self.start_session()
            player = Player(
                session,
                self.backend.mouse,
                self.backend,
                lambda state: self.on_ended(session, watch, state),
                self.backend.takeover_s,
            )
            with self.guard:
                self.live = Live(session, watch, player)
                self.ended = None
            return player

    def held(self) -> bool:
        with self.guard:
            return self.live is not None

    def player_for_act(self) -> tuple[Player, bool]:
        with self.lifecycle:
            with self.guard:
                live, ended = self.live, self.ended
            if live is None:
                return self.open(), True
            if ended is not None:
                news = "".join(f"\nnews: {line}" for line in live.player.unshown_news())
                raise Refused(f"the session ended ({ended.shown()}). Call close, then act to start a new session{news}")
            return live.player, False

    def start_session(self) -> tuple[Session, UserMouseWatch]:
        session: Session | None = None
        watch: UserMouseWatch | None = None
        try:
            watch = self.backend.watch_user_mouse(self.user_mouse)
            session = self.backend.new_session()
            session.open()
            return session, watch
        except BaseException:
            self.free(session, watch)
            raise

    def free(self, session: Session | None, watch: UserMouseWatch | None) -> None:
        with ExitStack() as frees:
            frees.callback(self.lock.release)
            if session is not None:
                frees.callback(session.close)
            if watch is not None:
                frees.callback(watch.stop)

    def user_mouse(self, at: float) -> None:
        with self.guard:
            live = self.live
        if live is not None:
            live.player.user_mouse(at)

    def on_ended(self, session: Session, watch: UserMouseWatch, state: SessionState) -> None:
        with self.guard:
            self.ended = state
        log.info("The session ended: %s", state.shown())
        self.free(session, watch)

    def close(self) -> int | None:
        with self.lifecycle:
            live = self.live
            if live is None:
                return None
            live.player.request_stop()
            try:
                self.free(live.session, live.watch)
            finally:
                live.player.shutdown()
                with self.guard:
                    self.live = None
                    self.ended = None
            return live.player.played_pointer_count()

    def ended_state(self) -> SessionState | None:
        with self.guard:
            return self.ended

    def keepalive(self) -> None:
        with self.guard:
            live, ended = self.live, self.ended
        if live is not None and ended is None:
            live.session.keepalive()


class KeyWatchingApi(HostedApi):

    def __init__(
        self,
        base_url: str,
        key: str,
        status: KeyStatus,
        transport: httpx.BaseTransport | None = None,
    ):
        super().__init__(base_url, key, transport)
        self.status = status

    def call(self, method: str, path: str, **kwargs) -> dict:
        try:
            return super().call(method, path, **kwargs)
        except KeyRefused:
            self.status.mark_refused()
            raise


MOVED_TO_MAC_BACKEND = frozenset({"LiveBackend", "MacUserMouse", "close_tap"})
__all__ = [
    "Backend",
    "Holder",
    "KeyRefusedError",
    "KeyStatus",
    "KeyWatchingApi",
    "Live",
    "ScreenBusy",
    "ScreenLock",
    "SessionHost",
    "UserMouseHandler",
    "UserMouseWatch",
    "read_holder",
]


def __getattr__(name: str):
    if name in MOVED_TO_MAC_BACKEND:
        return getattr(importlib.import_module("dexter_client.mac_backend"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
