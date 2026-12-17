"""Single-user HTTP authentication with one static bearer token."""

from __future__ import annotations

import hmac

from fastmcp.server.auth import AccessToken, TokenVerifier

MIN_TOKEN_LENGTH = 32


class BearerTokenVerifier(TokenVerifier):
    """Accept exactly one pre-shared token, compared in constant time."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(token.encode(), self._token):
            return None
        return AccessToken(token=token, client_id="bearer", scopes=[])
