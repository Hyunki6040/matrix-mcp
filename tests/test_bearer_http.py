from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastmcp import FastMCP
from typer.testing import CliRunner

from matrix_mcp.bearer_auth import BearerTokenVerifier
from matrix_mcp.cli import app

if TYPE_CHECKING:
    import pytest

TOKEN = "t" * 40


def test_verifier_accepts_only_the_configured_token() -> None:
    verifier = BearerTokenVerifier(TOKEN)

    accepted = asyncio.run(verifier.verify_token(TOKEN))

    assert accepted is not None
    assert accepted.client_id == "bearer"
    assert asyncio.run(verifier.verify_token("t" * 39)) is None
    assert asyncio.run(verifier.verify_token("")) is None


def test_serve_bearer_http_runs_local_credentials_behind_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[FastMCP, dict[str, Any]]] = []
    monkeypatch.setattr(FastMCP, "run", lambda server, **kwargs: calls.append((server, kwargs)))
    monkeypatch.setenv("MCP_TOKEN", TOKEN)

    result = CliRunner().invoke(
        app,
        ["serve", "--transport", "http", "--bearer-token-env", "MCP_TOKEN", "--port", "8123"],
    )

    assert result.exit_code == 0, result.output
    server, kwargs = calls[0]
    assert isinstance(server.auth, BearerTokenVerifier)
    assert kwargs["transport"] == "http"
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8123
    assert kwargs["path"] == "/mcp"


def test_serve_bearer_http_cannot_send_server_local_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servers: list[FastMCP] = []
    monkeypatch.setattr(FastMCP, "run", lambda server, **_kwargs: servers.append(server))
    monkeypatch.setenv("MCP_TOKEN", TOKEN)

    result = CliRunner().invoke(
        app, ["serve", "--transport", "http", "--bearer-token-env", "MCP_TOKEN"]
    )

    assert result.exit_code == 0, result.output
    send = asyncio.run(servers[0].get_tool("matrix_send_message"))
    assert send is not None
    assert "file_path" not in send.parameters["properties"]
    assert "body" in send.parameters["required"]


def test_serve_bearer_http_rejects_short_or_missing_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(FastMCP, "run", lambda _server, **_kwargs: None)
    args = ["serve", "--transport", "http", "--bearer-token-env", "MCP_TOKEN"]

    monkeypatch.delenv("MCP_TOKEN", raising=False)
    assert CliRunner().invoke(app, args).exit_code != 0

    monkeypatch.setenv("MCP_TOKEN", "short")
    assert CliRunner().invoke(app, args).exit_code != 0


def test_bearer_token_env_requires_http_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_TOKEN", TOKEN)

    result = CliRunner().invoke(app, ["serve", "--bearer-token-env", "MCP_TOKEN"])

    assert result.exit_code != 0
