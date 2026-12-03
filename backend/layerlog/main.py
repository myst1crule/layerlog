from __future__ import annotations

import base64
import binascii
import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import __version__
from .api import files, jobs, library, organize, parts, printers, projects, slices, stats, system
from .api import settings as settings_api
from .config import Settings, load_settings
from .context import AppContext


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ctx = AppContext(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await ctx.start()
        try:
            yield
        finally:
            await ctx.stop()

    app = FastAPI(title="Layerlog", version=__version__, lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.state.ctx = ctx

    if settings.auth_enabled:
        expected_user = settings.auth_username or ""
        expected_pass = settings.auth_password or ""

        @app.middleware("http")
        async def basic_auth(request: Request, call_next):
            if request.url.path == "/api/health":
                return await call_next(request)
            header = request.headers.get("authorization", "")
            if header.lower().startswith("basic "):
                try:
                    user, _, password = base64.b64decode(header[6:]).decode().partition(":")
                except (binascii.Error, UnicodeDecodeError):
                    user, password = "", ""
                if secrets.compare_digest(user, expected_user) and secrets.compare_digest(password, expected_pass):
                    return await call_next(request)
            return Response("Authentication required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Layerlog", charset="UTF-8"'})

    for module in (system, printers, jobs, projects, library, parts, slices, settings_api, organize, files, stats):
        app.include_router(module.router, prefix="/api")

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def api_not_found(path: str):
        return JSONResponse({"detail": "Not found"}, status_code=404)

    static_dir = settings.static_dir
    if static_dir and (static_dir / "index.html").exists():
        index = static_dir / "index.html"

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            candidate = (static_dir / path).resolve()
            if path and candidate.is_file() and static_dir in candidate.parents:
                cache = "public, max-age=31536000, immutable" if "/assets/" in f"/{path}" else "no-cache"
                return FileResponse(candidate, headers={"Cache-Control": cache})
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
    else:
        @app.get("/", include_in_schema=False)
        async def root():
            return JSONResponse({"name": "Layerlog API", "docs": "/api/docs",
                                 "note": "Frontend not built; set LAYERLOG_STATIC_DIR or use the Docker image."})

    return app


def main() -> None:
    """Entry point: ``python -m layerlog.main`` (the Docker image runs this)."""
    import os

    import uvicorn

    uvicorn.run("layerlog.main:create_app", factory=True, host=os.environ.get("LAYERLOG_HOST", "0.0.0.0"),
                port=int(os.environ.get("LAYERLOG_PORT", "8000")), proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
