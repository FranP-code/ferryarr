from __future__ import annotations

from typing import TYPE_CHECKING, cast

from fastapi import Request

if TYPE_CHECKING:
    from ferryarr.app import AppState


def state(request: Request) -> AppState:
    return cast("AppState", request.app.state.ferryarr)
