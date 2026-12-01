from __future__ import annotations

from typing import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..context import AppContext


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def get_session(ctx: AppContext = Depends(get_ctx)) -> Iterator[Session]:
    with ctx.db.session() as session:
        yield session


def not_found(what: str = "Not found") -> HTTPException:
    return HTTPException(status_code=404, detail=what)
