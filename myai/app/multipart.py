"""Bound in-memory form reception for profiles that protect local files."""

import asyncio

from starlette.datastructures import Headers
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.responses import JSONResponse

from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES


class MemoryMultipart:
    def __init__(self, app, *, upload_limit, calendar_limit):
        self.app = app
        self.upload_limit = upload_limit
        self.calendar_limit = calendar_limit
        self.active = asyncio.Semaphore(1)
        # Starlette's pinned SpooledTemporaryFile uses zero to disable rollover
        # on writes. The reachable form routes do not request file descriptors.
        MultiPartParser.spool_max_size = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "multipart/form-data":
            return await self.app(scope, receive, send)

        # The composer accepts ten files. Allow room for form headers and fields.
        limits = {
            "/api/calendar/import": self.calendar_limit,
            "/api/gallery/upload": MAX_ATTACHMENT_BYTES,
            "/api/myai/documents/images": MAX_ATTACHMENT_BYTES,
            "/api/documents/import-pdf": MAX_ATTACHMENT_BYTES,
            "/api/myai/pdf/open": MAX_ATTACHMENT_BYTES,
            # Scan: up to 20 pages of 4 MB (myai.scan_pdf).
            "/api/myai/scan": 20 * 4 * 1024 * 1024,
        }
        budget = limits.get(scope["path"], 10 * self.upload_limit) + 1024 * 1024
        try:
            declared = int(headers.get("content-length", "0"))
        except ValueError:
            declared = 0
        if declared > budget:
            return await JSONResponse({"detail": "Upload zu groß."}, status_code=413)(scope, receive, send)

        remaining = budget

        async def bounded_receive():
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                # Starlette closes parsed file parts and sends a form error.
                raise MultiPartException("Upload zu groß.")
            return message

        async with self.active:
            return await self.app(scope, bounded_receive, send)
