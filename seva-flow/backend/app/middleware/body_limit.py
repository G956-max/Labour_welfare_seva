"""Request body size limit middleware to protect against oversized payloads."""

from __future__ import annotations

from datetime import UTC, datetime

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_ctx


class _PayloadTooLargeError(Exception):
    pass


class BodySizeLimitMiddleware:
    """ASGI middleware enforcing a hard upper bound on incoming request body size."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > self._max_bytes:
                    await self._send_413(scope, send)
                    return
            except ValueError:
                pass

        received_bytes = 0

        async def limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                received_bytes += len(body)
                if received_bytes > self._max_bytes:
                    raise _PayloadTooLargeError
            return message

        try:
            await self._app(scope, limited_receive, send)
        except _PayloadTooLargeError:
            await self._send_413(scope, send)

    async def _send_413(self, scope: Scope, send: Send) -> None:
        req_id = scope.get("state", {}).get("request_id") or request_id_ctx.get()
        response = JSONResponse(
            status_code=413,
            content={
                "success": False,
                "data": None,
                "error": {
                    "code": "PAYLOAD_TOO_LARGE",
                    "message": "Request body exceeds the maximum allowed size.",
                    "details": [],
                },
                "meta": {
                    "request_id": req_id,
                    "timestamp": datetime.now(tz=UTC).isoformat(),
                },
            },
            headers={"X-Request-ID": req_id},
        )
        await response(scope, _empty_receive, send)


async def _empty_receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}
