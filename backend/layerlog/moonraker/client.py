"""Thin async HTTP client for the Moonraker REST API."""

from __future__ import annotations

import hashlib
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

USER_AGENT = "Layerlog/0.1"


class MoonrakerError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def normalize_url(raw: str) -> str:
    raw = raw.strip()
    if "://" not in raw:
        raw = "http://" + raw
    parts = urlsplit(raw)
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def candidate_urls(raw: str) -> list[str]:
    """URLs to try for a user-entered address. Without an explicit port, fall back to 7125."""
    base = normalize_url(raw)
    parts = urlsplit(base)
    candidates = [base]
    if parts.port is None and not parts.path:
        candidates.append(urlunsplit((parts.scheme, f"{parts.hostname}:7125", "", "", "")))
    return candidates


def websocket_url(base: str) -> str:
    parts = urlsplit(base)
    scheme = "wss" if parts.scheme == "https" else "ws"
    return urlunsplit((scheme, parts.netloc, parts.path + "/websocket", "", ""))


def web_origin(base: str) -> str:
    """Scheme + host without the Moonraker port: where nginx typically serves webcams."""
    parts = urlsplit(base)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}"


def file_path(root: str, path: str) -> str:
    return f"/server/files/{quote(root)}/{quote(path.lstrip('/'), safe='/')}"


class MoonrakerClient:
    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 15.0) -> None:
        self.base_url = normalize_url(base_url)
        headers = {"User-Agent": USER_AGENT}
        if api_key:
            headers["X-Api-Key"] = api_key
        self.headers = headers
        self._client = httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=timeout,
                                         follow_redirects=True)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "MoonrakerClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> Any:
        try:
            resp = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise MoonrakerError(f"{method} {path}: {exc.__class__.__name__}: {exc}") from exc
        if resp.status_code >= 400:
            message = resp.text[:300]
            try:
                err = resp.json().get("error", {})
                message = err.get("message", message)
            except ValueError:
                pass
            raise MoonrakerError(f"{method} {path} -> {resp.status_code}: {message}", resp.status_code)
        try:
            body = resp.json()
        except ValueError as exc:
            raise MoonrakerError(f"{method} {path}: invalid JSON response") from exc
        return body.get("result", body) if isinstance(body, dict) else body

    async def get(self, path: str, **params) -> Any:
        return await self._request("GET", path, params={k: v for k, v in params.items() if v is not None})

    async def post(self, path: str, json: Any = None, **params) -> Any:
        return await self._request("POST", path, json=json, params={k: v for k, v in params.items() if v is not None})

    # -- convenience wrappers -------------------------------------------------------

    async def server_info(self) -> dict[str, Any]:
        return await self.get("/server/info")

    async def clock_offset(self) -> float | None:
        """How far the printer's clock is from ours, in seconds (positive: ahead), read from
        the HTTP Date header. Accurate to about a second; None if it can't be told."""
        sent = time.time()
        try:
            resp = await self._client.get("/server/info")
        except httpx.HTTPError:
            return None
        received = time.time()
        try:
            printer_time = parsedate_to_datetime(resp.headers.get("date", "")).timestamp()
        except (TypeError, ValueError, IndexError):
            return None
        return printer_time - (sent + received) / 2

    async def printer_info(self) -> dict[str, Any]:
        return await self.get("/printer/info")

    async def history_list(self, *, limit: int = 50, start: int = 0, since: float | None = None,
                           order: str = "desc") -> dict[str, Any]:
        return await self.get("/server/history/list", limit=limit, start=start, since=since, order=order)

    async def file_metadata(self, filename: str) -> dict[str, Any]:
        return await self.get("/server/files/metadata", filename=filename)

    async def list_files(self, root: str) -> list[dict[str, Any]]:
        result = await self.get("/server/files/list", root=root)
        return result if isinstance(result, list) else []

    async def webcams(self) -> list[dict[str, Any]]:
        result = await self.get("/server/webcams/list")
        return result.get("webcams", []) if isinstance(result, dict) else []

    async def active_spool_id(self) -> int | None:
        result = await self.get("/server/spoolman/spool_id")
        return result.get("spool_id") if isinstance(result, dict) else None

    async def spoolman_get(self, path: str) -> Any:
        result = await self.post("/server/spoolman/proxy", json={
            "request_method": "GET", "path": path, "use_v2_response": True,
        })
        if isinstance(result, dict) and "response" in result:
            if result.get("error"):
                raise MoonrakerError(f"spoolman: {result['error'].get('message')}", result["error"].get("status_code"))
            return result["response"]
        return result

    async def download(self, root: str, path: str, dest: Path, max_bytes: int | None = None) -> int:
        """Stream a file from Moonraker to ``dest``. Returns bytes written."""
        return await self.download_url(file_path(root, path), dest, max_bytes=max_bytes)

    async def download_url(self, url: str, dest: Path, max_bytes: int | None = None) -> int:
        written = 0
        try:
            async with self._client.stream("GET", url, timeout=httpx.Timeout(30.0, read=120.0)) as resp:
                if resp.status_code >= 400:
                    raise MoonrakerError(f"GET {url} -> {resp.status_code}", resp.status_code)
                with open(dest, "wb") as fh:
                    async for chunk in resp.aiter_bytes(1024 * 256):
                        written += len(chunk)
                        if max_bytes is not None and written > max_bytes:
                            raise MoonrakerError(f"GET {url}: response larger than {max_bytes} bytes")
                        fh.write(chunk)
        except httpx.HTTPError as exc:
            raise MoonrakerError(f"GET {url}: {exc.__class__.__name__}: {exc}") from exc
        return written

    async def upload_gcode(self, src: Path, filename: str, *, start_print: bool) -> dict[str, Any]:
        sha = hashlib.sha256()
        with open(src, "rb") as fh:
            while chunk := fh.read(1024 * 1024):
                sha.update(chunk)
        directory, _, name = filename.rpartition("/")
        data = {"root": "gcodes", "print": "true" if start_print else "false", "checksum": sha.hexdigest()}
        if directory:
            data["path"] = directory
        with open(src, "rb") as fh:
            files = {"file": (name, fh, "application/octet-stream")}
            try:
                resp = await self._client.post("/server/files/upload", data=data, files=files,
                                               timeout=httpx.Timeout(30.0, write=600.0, read=120.0))
            except httpx.HTTPError as exc:
                raise MoonrakerError(f"upload failed: {exc}") from exc
        if resp.status_code >= 400:
            raise MoonrakerError(f"upload failed: {resp.status_code} {resp.text[:200]}", resp.status_code)
        body = resp.json()
        return body.get("result", body)
