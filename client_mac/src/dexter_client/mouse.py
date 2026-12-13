from typing import Literal, Protocol

from dexter_client.config import DRAG_STEPS
from vla_client.screen import ScreenPoint

ButtonName = Literal["left", "right"]


class RawMouse(Protocol):
    def move(self, to: ScreenPoint) -> None: ...

    def click(self, at: ScreenPoint, button: ButtonName, count: int) -> None: ...

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None: ...


def drag_path(start: ScreenPoint, end: ScreenPoint) -> list[ScreenPoint]:
    return [
        ScreenPoint(
            round(start.x + (end.x - start.x) * step / DRAG_STEPS),
            round(start.y + (end.y - start.y) * step / DRAG_STEPS),
        )
        for step in range(1, DRAG_STEPS + 1)
    ]
