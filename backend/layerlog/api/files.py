from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from ..context import AppContext
from ..models import StoredFile
from .deps import get_ctx, get_session, not_found

router = APIRouter(tags=["files"])

IMMUTABLE = "private, max-age=31536000, immutable"


def blob_response(ctx: AppContext, blob: StoredFile, *, inline: bool, name: str | None = None) -> Response:
    disposition = None
    if name:
        kind = "inline" if inline else "attachment"
        disposition = f"{kind}; filename*=UTF-8''{quote(name)}"
    headers = {"Cache-Control": IMMUTABLE, "ETag": f'"{blob.sha256}"'}
    if disposition:
        headers["Content-Disposition"] = disposition
    path = ctx.store.path(blob.sha256, blob.compressed)
    if not path.exists():
        raise not_found("File content is missing from storage")
    if not blob.compressed:
        # FileResponse handles HTTP Range requests, which video seeking needs
        return FileResponse(path, media_type=blob.mime, headers=headers)
    headers["Content-Length"] = str(blob.size)
    return StreamingResponse(ctx.store.iter_chunks(blob), media_type=blob.mime, headers=headers)


@router.get("/files/{file_id}")
def get_file(file_id: int, download: bool = False, name: str | None = None,
             s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    blob = s.get(StoredFile, file_id)
    if blob is None:
        raise not_found("File not found")
    return blob_response(ctx, blob, inline=not download, name=name or (f"file-{file_id}" if download else None))
