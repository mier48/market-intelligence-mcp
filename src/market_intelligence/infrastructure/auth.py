"""Bearer authentication for OAuth, Cloudflare Access and static secrets."""

from __future__ import annotations

import logging
from hashlib import sha256
from hmac import compare_digest
from typing import Any

import anyio
import jwt
from jwt import PyJWKClient
from mcp.server.auth.provider import AccessToken, TokenVerifier
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

ALLOWED_ALGORITHMS = ("RS256", "ES256")
CLOCK_LEEWAY_SECONDS = 30


class StaticTokenVerifier(TokenVerifier):
    """Authenticate requests using the configured per-service bearer secret."""

    def __init__(self, token: str, required_scope: str) -> None:
        self._digest = sha256(token.encode()).digest()
        self._required_scope = required_scope

    async def verify_token(self, token: str) -> AccessToken | None:
        if not compare_digest(self._digest, sha256(token.encode()).digest()):
            return None
        return AccessToken(token=token, client_id="configured-token", scopes=[self._required_scope])


class JWTTokenVerifier(TokenVerifier):
    """Verify signed JWTs against an issuer, audience and JWKS endpoint.

    OAuth requires the token to grant the server scope. Cloudflare Access
    authorizes through the per-application Access policy and AUD tag.
    """

    def __init__(
        self,
        jwks_url: str,
        issuer: str,
        audience: str,
        required_scope: str,
        *,
        cloudflare_access: bool = False,
    ) -> None:
        self._jwks = PyJWKClient(jwks_url, cache_keys=not cloudflare_access)
        self._issuer = issuer
        self._audience = audience
        self._required_scope = required_scope
        self._cloudflare_access = cloudflare_access
        self._algorithms = ("RS256",) if cloudflare_access else ALLOWED_ALGORITHMS

    def _verify_sync(self, token: str) -> AccessToken | None:
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                signing_key.key,
                algorithms=self._algorithms,
                audience=self._audience,
                issuer=self._issuer,
                leeway=CLOCK_LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss"]},
            )
        except jwt.PyJWTError as exc:
            logger.info("token_rejected", extra={"reason": type(exc).__name__})
            return None
        except Exception:
            logger.warning("jwks_lookup_failed")
            return None

        if self._cloudflare_access and claims.get("type") != "app":
            logger.info("token_rejected", extra={"reason": "invalid_access_token_type"})
            return None

        scopes = [self._required_scope] if self._cloudflare_access else _extract_scopes(claims)
        if self._required_scope not in scopes:
            logger.info("token_rejected", extra={"reason": "missing_scope"})
            return None

        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or claims.get("azp") or claims.get("sub", "")),
            scopes=scopes,
            expires_at=int(claims["exp"]) if "exp" in claims else None,
            resource=str(claims.get("aud")) if "aud" in claims else None,
            subject=str(claims.get("sub")) if "sub" in claims else None,
            claims=claims,
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        return await anyio.to_thread.run_sync(self._verify_sync, token)


class CloudflareAccessHeaderMiddleware:
    """Pass the Access assertion to the MCP SDK's bearer authentication."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers: list[tuple[bytes, bytes]] = scope["headers"]
            assertions = [
                value for name, value in headers if name.lower() == b"cf-access-jwt-assertion"
            ]
            forwarded = [
                (name, value) for name, value in headers if name.lower() != b"authorization"
            ]
            if len(assertions) == 1 and assertions[0]:
                forwarded.append((b"authorization", b"Bearer " + assertions[0]))
            scope = {**scope, "headers": forwarded}

        await self.app(scope, receive, send)


def _extract_scopes(claims: dict[str, Any]) -> list[str]:
    scope_claim = claims.get("scope")
    if isinstance(scope_claim, str):
        return [s for s in scope_claim.split() if s]
    scp = claims.get("scp")
    if isinstance(scp, str):
        return [scp]
    if isinstance(scp, list):
        return [str(s) for s in scp]
    return []
