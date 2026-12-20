"""Checks a request's size and API key before any route reads its body.

FastAPI parses a form or JSON body before it runs a route's dependencies, so `verify_api_key`
alone runs too late to stop a caller without the key from making the server read an upload.
"""

from fastapi import HTTPException, status
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.form.import_sources import MAX_UPLOAD_BYTES
from app.core.security import api_key_valid

# Room for multipart framing and a form's other fields around the largest upload.
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024
# Only an upload can be this large, so this matches read_upload_bytes's message.
TOO_LARGE = f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."


class RequestGate:
    """Answers 413 to a body over MAX_REQUEST_BYTES, and 403 to a request without the API key
    unless its path is in `public_paths`. CORSMiddleware wraps it, so preflights never reach it."""

    def __init__(self, app: ASGIApp, public_paths: frozenset[str]) -> None:
        self.app = app
        self.public_paths = public_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        length = headers.get("content-length")
        if (
            length is not None
            and length.isascii()
            and length.isdigit()
            and int(length) > MAX_REQUEST_BYTES
        ):
            response = JSONResponse({"detail": TOO_LARGE}, status.HTTP_413_CONTENT_TOO_LARGE)
            await response(scope, receive, send)
            return
        if scope["path"] not in self.public_paths and not api_key_valid(headers.get("x-api-key")):
            response = JSONResponse(
                {"detail": "Invalid or missing API key."}, status.HTTP_403_FORBIDDEN
            )
            await response(scope, receive, send)
            return

        # A chunked body has no Content-Length, so count what arrives.
        received = 0

        async def receive_limited() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_REQUEST_BYTES:
                # FastAPI re-raises an HTTPException from body parsing; anything else becomes a 400.
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, TOO_LARGE)
            return message

        await self.app(scope, receive_limited, send)
