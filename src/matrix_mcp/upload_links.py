"""One-time links that let a network client send a file from its own machine."""

from __future__ import annotations

import secrets
import shlex
import time
from dataclasses import dataclass
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Annotated

from fastmcp.server.dependencies import get_http_request
from pydantic import BaseModel, Field
from starlette.requests import Request  # noqa: TC002 - Used in a registered route.
from starlette.responses import JSONResponse

from matrix_mcp.conversation_tools import ContentType, Filename  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    from fastmcp import FastMCP

    from matrix_mcp.mcp_server import MatrixMCPClient

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
LINK_SECONDS = 600
_MAX_LINKS = 100


class UploadLink(BaseModel):
    upload_url: str = Field(description="Send the file's bytes here once with HTTP PUT.")
    command: str = Field(description="Run where the file is, with FILE replaced by its path.")
    expires_in_seconds: int = LINK_SECONDS
    max_bytes: int = MAX_UPLOAD_BYTES


@dataclass(frozen=True)
class _Ticket:
    expires: float
    room_id: str | int
    filename: str
    content_type: str | None
    caption: str | None
    thread_id: str | int | None


class UploadLinks:
    """Hand out links and send what arrives on them.

    A link carries its own random secret instead of the server's bearer token, so an agent can
    pass it to a shell without ever seeing that token. It works once, for one room and file name.
    """

    def __init__(self, client: Callable[[], AbstractAsyncContextManager[MatrixMCPClient]]) -> None:
        self._client = client
        # ponytail: in memory, so a restart voids open links; the agent just asks for a new one.
        self._tickets: dict[str, _Ticket] = {}

    def register(self, server: FastMCP) -> None:
        server.tool(
            self.matrix_send_file,
            annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        )
        server.custom_route("/upload/{secret}", methods=["PUT"])(self.receive)

    async def matrix_send_file(
        self,
        room_id: str | int,
        filename: Filename,
        body: Annotated[str | None, Field(description="Optional Markdown caption.")] = None,
        thread_id: str | int | None = None,
        content_type: ContentType | None = None,
    ) -> UploadLink:
        """Send a file from your machine only when the user explicitly requests it.

        Returns a one-time link: run the returned command where the file is, and the file is
        posted to the room as soon as the upload finishes. The upload's response has the
        event_id. Files sent to end-to-end encrypted rooms are encrypted.
        """
        now = time.monotonic()
        self._tickets = {key: item for key, item in self._tickets.items() if item.expires > now}
        if len(self._tickets) >= _MAX_LINKS:
            msg = "Too many upload links are open; use one or wait for them to expire"
            raise RuntimeError(msg)
        secret = secrets.token_urlsafe(32)
        self._tickets[secret] = _Ticket(
            now + LINK_SECONDS, room_id, filename, content_type, body, thread_id
        )
        url = f"{_origin(get_http_request())}/upload/{secret}"
        return UploadLink(
            upload_url=url, command=f"curl -sS --fail-with-body -T FILE {shlex.quote(url)}"
        )

    async def receive(self, request: Request) -> JSONResponse:
        ticket = self._tickets.pop(request.path_params["secret"], None)
        if ticket is None or ticket.expires <= time.monotonic():
            return _error(404, "This upload link was already used, expired, or never existed")
        with NamedTemporaryFile(prefix="matrix-mcp-upload-") as file:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    return _error(413, f"Files are limited to {MAX_UPLOAD_BYTES} bytes")
                file.write(chunk)
            file.flush()
            if size == 0:
                return _error(400, "The upload was empty")
            try:
                async with self._client() as client:
                    event_id = await client.send_file(
                        ticket.room_id,
                        file.name,
                        thread_id=ticket.thread_id,
                        filename=ticket.filename,
                        content_type=ticket.content_type,
                        caption=ticket.caption,
                    )
            except (RuntimeError, ValueError) as exc:
                return _error(502, str(exc))
        return JSONResponse({"event_id": event_id})


def _origin(request: Request) -> str:
    """The address this client reached us at, which may be a TLS-terminating proxy."""
    # Forged headers only change the link that the authenticated caller itself gets back.
    scheme = "https" if request.headers.get("x-forwarded-proto") == "https" else request.url.scheme
    return f"{scheme}://{request.headers['host']}"


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)
