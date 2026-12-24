from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport

from matrix_mcp import upload_links
from matrix_mcp.bearer_auth import BearerTokenVerifier
from matrix_mcp.mcp_server import create_mcp_server

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest

    from matrix_mcp.mcp_server import MatrixMCPClient

TOKEN = "t" * 40
ORIGIN = "http://mcp.example.com"


class FakeMatrixClient:
    def __init__(self) -> None:
        self.sent: list[tuple[str | int, bytes, dict[str, Any]]] = []
        self.paths: list[Path] = []
        self.error: Exception | None = None

    async def send_file(self, room_id: str | int, file_path: str, **kwargs: Any) -> str:
        path = Path(file_path)
        self.paths.append(path)
        if self.error is not None:
            raise self.error
        self.sent.append((room_id, path.read_bytes(), kwargs))  # noqa: ASYNC240 - Test fake.
        return "$file"


@asynccontextmanager
async def serving(matrix: FakeMatrixClient) -> AsyncIterator[tuple[Client[Any], httpx.AsyncClient]]:
    """The bearer-mode HTTP app, reached in process by an MCP client and by plain HTTP."""
    server: FastMCP = create_mcp_server(lambda: cast("MatrixMCPClient", matrix), local_files=False)
    server.auth = BearerTokenVerifier(TOKEN)
    app = server.http_app(path="/mcp")

    def http(headers: dict[str, str] | None = None, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.pop("transport", None)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers, **kwargs
        )

    transport = StreamableHttpTransport(
        f"{ORIGIN}/mcp",
        headers={"Authorization": f"Bearer {TOKEN}", "X-Forwarded-Proto": "https"},
        httpx_client_factory=cast("Any", http),
    )
    async with app.router.lifespan_context(app), Client(transport) as client, http() as plain:
        yield client, plain


async def link(client: Client[Any], **arguments: Any) -> str:
    result = await client.call_tool(
        "matrix_send_file", {"room_id": 1, "filename": "report.pdf", **arguments}
    )
    assert result.structured_content is not None
    url = str(result.structured_content["upload_url"])
    assert url in result.structured_content["command"]
    assert TOKEN not in str(result.structured_content)
    assert url.startswith("https://mcp.example.com/upload/")
    return url.replace("https:", "http:", 1)


async def test_link_sends_the_uploaded_file_exactly_once() -> None:
    matrix = FakeMatrixClient()
    async with serving(matrix) as (client, http):
        url = await link(client, body="Q3 **report**", thread_id="$root")
        first = await http.put(url, content=b"file bytes")
        second = await http.put(url, content=b"file bytes")

    assert first.json() == {"event_id": "$file"}
    assert second.status_code == 404
    assert matrix.sent == [
        (
            1,
            b"file bytes",
            {
                "thread_id": "$root",
                "filename": "report.pdf",
                "content_type": None,
                "caption": "Q3 **report**",
            },
        )
    ]
    assert not matrix.paths[0].exists()


async def test_unknown_and_expired_links_send_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = FakeMatrixClient()
    async with serving(matrix) as (client, http):
        assert (await http.put("/upload/guess", content=b"x")).status_code == 404
        monkeypatch.setattr(upload_links, "LINK_SECONDS", -1)
        assert (await http.put(await link(client), content=b"x")).status_code == 404
    assert matrix.sent == []


async def test_oversized_and_empty_uploads_send_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload_links, "MAX_UPLOAD_BYTES", 4)
    matrix = FakeMatrixClient()
    async with serving(matrix) as (client, http):
        assert (await http.put(await link(client), content=b"12345")).status_code == 413
        assert (await http.put(await link(client), content=b"")).status_code == 400
    assert matrix.sent == []


async def test_matrix_failure_reaches_the_uploader_and_removes_the_file() -> None:
    matrix = FakeMatrixClient()
    matrix.error = RuntimeError("Matrix media upload failed")
    async with serving(matrix) as (client, http):
        response = await http.put(await link(client), content=b"x")
    assert response.status_code == 502
    assert response.json() == {"error": "Matrix media upload failed"}
    assert not matrix.paths[0].exists()


async def test_only_the_mcp_endpoint_can_create_links() -> None:
    async with serving(FakeMatrixClient()) as (_, http):
        assert (await http.post("/mcp", json={})).status_code == 401


async def test_stdio_server_has_no_upload_links() -> None:
    async with Client(create_mcp_server()) as client:
        assert "matrix_send_file" not in {tool.name for tool in await client.list_tools()}
