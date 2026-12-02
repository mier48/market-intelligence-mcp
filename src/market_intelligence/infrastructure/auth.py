"""OAuth resource-server JWT verification (PyJWT + JWKS)."""

from __future__ import annotations

import logging
from typing import Any

import anyio
import jwt
from jwt import PyJWKClient
from mcp.server.auth.provider import AccessToken, TokenVerifier

logger = logging.getLogger(__name__)

ALLOWED_ALGORITHMS = ("RS256", "ES256")
CLOCK_LEEWAY_SECONDS = 30


class JWTTokenVerifier(TokenVerifier):
    """Verifies Bearer tokens against a JWKS endpoint.

    Validates signature (RS256/ES256 only), issuer, audience, exp/nbf and that
    the granted scopes contain the server scope. The blocking JWKS fetch runs
    in a thread; the key set is cached by ``PyJWKClient``.
    """

    def __init__(
        self,
        jwks_url: str,
        issuer: str,
        audience: str,
        required_scope: str,
    ) -> None:
        self._jwks = PyJWKClient(jwks_url, cache_keys=True)
        self._issuer = issuer
        self._audience = audience
        self._required_scope = required_scope

    def _verify_sync(self, token: str) -> AccessToken | None:
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                signing_key.key,
                algorithms=list(ALLOWED_ALGORITHMS),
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

        scopes = _extract_scopes(claims)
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
