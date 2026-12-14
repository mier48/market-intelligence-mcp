"""Infrastructure tests: envelope helpers, auth verifier, rate limiter,
error mapping, config rules, health routes."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import httpx
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from market_intelligence.config import Settings
from market_intelligence.infrastructure.auth import JWTTokenVerifier
from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.rate_limit import RateLimiter
from market_intelligence.models.common import make_cursor, parse_cursor, sanitize_url


@pytest.mark.parametrize("auth_enabled", [False, True])
def test_cli_transport_override_validates_production(
    monkeypatch: pytest.MonkeyPatch, auth_enabled: bool
) -> None:
    import sys
    from unittest.mock import Mock

    from market_intelligence.__main__ import main

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("MCP_AUTH_ENABLED", str(auth_enabled).lower())
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "")
    monkeypatch.setattr(sys, "argv", ["market-intelligence-mcp", "--transport", "http"])
    serve = Mock()
    monkeypatch.setattr("market_intelligence.server.serve", serve)
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    serve.assert_not_called()


def test_sanitize_url_strips_credentials() -> None:
    url = "https://x.test/data?a=1&apikey=SECRET&token=abc&api_key=zz"
    out = sanitize_url(url)
    assert "SECRET" not in out and "abc" not in out and "zz" not in out
    assert "a=1" in out


def test_cursor_roundtrip_and_fp_mismatch() -> None:
    params = {"a": 1, "b": "x"}
    c = make_cursor(50, params)
    assert parse_cursor(c, params) == 50
    with pytest.raises(AppError) as e:
        parse_cursor(c, {"a": 2})
    assert e.value.code == ErrorCode.INVALID_INPUT


def test_rate_limiter() -> None:
    rl = RateLimiter(per_minute=3, max_concurrent=2)
    rl.check("u")
    rl.check("u")
    rl.check("u")
    with pytest.raises(AppError) as e:
        rl.check("u")
    assert e.value.code == ErrorCode.RATE_LIMITED
    rl.check("other")


def _make_verifier() -> tuple[JWTTokenVerifier, Any, Any]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key()

    class _Key:
        key = public

    class _StubJwks:
        def get_signing_key_from_jwt(self, token: str) -> _Key:
            return _Key()

    verifier = JWTTokenVerifier(
        jwks_url="https://issuer.test/jwks.json",
        issuer="https://issuer.test/",
        audience="https://mcp.example.com",
        required_scope="market:read",
    )
    verifier._jwks = _StubJwks()  # type: ignore[assignment]
    return verifier, private, public


def _token(private: Any, **claims: Any) -> str:
    now = int(time.time())
    payload = {
        "iss": "https://issuer.test/",
        "aud": "https://mcp.example.com",
        "sub": "user-1",
        "client_id": "client-1",
        "scope": "market:read other",
        "iat": now,
        "exp": now + 300,
        **claims,
    }
    return pyjwt.encode(payload, private, algorithm="RS256")


async def test_auth_valid_token() -> None:
    verifier, private, _ = _make_verifier()
    token = await verifier.verify_token(_token(private))
    assert token is not None
    assert token.subject == "user-1"
    assert "market:read" in token.scopes


async def test_auth_rejections() -> None:
    verifier, private, _ = _make_verifier()
    now = int(time.time())
    assert await verifier.verify_token(_token(private, aud="https://x.test")) is None
    assert await verifier.verify_token(_token(private, iss="https://evil.test/")) is None
    assert await verifier.verify_token(_token(private, exp=now - 100)) is None
    assert await verifier.verify_token(_token(private, scope="news:read")) is None
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert await verifier.verify_token(_token(other)) is None


def test_static_bearer_http() -> None:
    from starlette.testclient import TestClient

    from market_intelligence.server import build_app

    token = SecretStr("4d63d588260f474be07002dfcf0939724363720811cb46b4d7cb71055f331b18")
    settings = Settings(
        app_env="production",
        mcp_transport="http",
        mcp_allowed_hosts=["mcp.example.com"],
        mcp_auth_enabled=True,
        mcp_auth_mode="token",
        mcp_auth_token=token,
        mcp_resource_url="https://mcp.example.com/mcp",
        oauth_issuer_url="",
        oauth_jwks_url="",
        twelvedata_api_key=SecretStr("local-test"),
    )
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }

    with TestClient(build_app(settings), base_url="https://mcp.example.com") as client:
        for headers in ({}, {"Authorization": "Bearer invalid"}):
            rejected = client.post("/mcp", json=body, headers=headers)
            assert rejected.status_code == 401
            assert "resource_metadata" not in rejected.headers["WWW-Authenticate"]

        authorization = {"Authorization": f"Bearer {token.get_secret_value()}"}
        authenticated = client.post("/mcp", json=body, headers=authorization)
        assert authenticated.status_code == 200
        assert authenticated.json()["result"]["serverInfo"]["name"] == "market-intelligence-mcp"
        listing = client.post(
            "/mcp",
            headers=authorization,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert listing.status_code == 200 and listing.json()["result"]["tools"]
        assert client.get("/health/ready").status_code == 200
        assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 404

    with pytest.raises(ValueError, match="MCP_AUTH_TOKEN"):
        build_app(settings.model_copy(update={"mcp_auth_token": SecretStr("")}))


def test_cloudflare_access_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from starlette.testclient import TestClient

    from market_intelligence.server import build_app

    _, private, public = _make_verifier()
    monkeypatch.setattr(
        pyjwt.PyJWKClient,
        "get_signing_key_from_jwt",
        lambda *_args, **_kwargs: SimpleNamespace(key=public),
    )
    issuer = "https://team.cloudflareaccess.com"
    settings = Settings(
        mcp_transport="http",
        mcp_allowed_hosts=["mcp.example.com"],
        mcp_auth_enabled=True,
        mcp_auth_mode="cloudflare_access",
        mcp_resource_url="https://mcp.example.com/mcp",
        oauth_issuer_url=issuer,
        oauth_jwks_url=f"{issuer}/cdn-cgi/access/certs",
        oauth_audience="access-app",
    )
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    assertion = _token(private, iss=issuer, aud=["access-app"], type="app", scope=None)
    other_app = _token(private, iss=issuer, aud=["other-app"], type="app", scope=None)
    org_token = _token(private, iss=issuer, aud=["access-app"], type="org", scope=None)
    header = "Cf-Access-Jwt-Assertion"

    with TestClient(build_app(settings), base_url="https://mcp.example.com") as client:
        authenticated = client.post(
            "/mcp",
            json=body,
            headers={header: assertion, "Authorization": "Bearer oauth:client"},
        )
        assert authenticated.status_code == 200
        assert authenticated.json()["result"]["serverInfo"]["name"] == "market-intelligence-mcp"
        for headers in (
            {},
            {"Authorization": f"Bearer {assertion}"},
            {header: other_app},
            {header: org_token},
        ):
            assert client.post("/mcp", json=body, headers=headers).status_code == 401
        duplicates = [(header, assertion), (header, other_app)]
        assert client.post("/mcp", json=body, headers=duplicates).status_code == 401
        assert client.get("/health/live").status_code == 200
        assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 404


def test_cloudflare_access_requires_application_audience() -> None:
    from market_intelligence.server import build_app

    settings = Settings(
        mcp_transport="http",
        mcp_auth_enabled=True,
        mcp_auth_mode="cloudflare_access",
        mcp_resource_url="https://mcp.example.com/mcp",
        oauth_issuer_url="https://team.cloudflareaccess.com",
        oauth_jwks_url="https://team.cloudflareaccess.com/cdn-cgi/access/certs",
        oauth_audience="",
    )
    with pytest.raises(ValueError, match="OAUTH_AUDIENCE"):
        build_app(settings)


def test_internal_error_not_computation_limit() -> None:
    import anyio

    from market_intelligence.infrastructure.tool_wrapper import execute_tool

    async def boom(request_id: str) -> Any:
        raise RuntimeError("boom")

    async def go() -> Any:
        return await execute_tool("t", RateLimiter(100, 1), boom)

    res = anyio.run(go)
    from mcp.types import CallToolResult

    assert isinstance(res, CallToolResult)
    assert res.is_error
    assert res.structured_content["code"] == "INTERNAL_ERROR"
    assert res.structured_content["retryable"] is False


async def test_health_routes_and_ready_503_without_key() -> None:
    from market_intelligence.server import build_app

    settings = Settings(
        mcp_transport="http",
        rate_limit_per_minute=10_000,
        twelvedata_api_key="k",  # type: ignore[arg-type]
    )
    app = build_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.get("/health/live")
        assert r.status_code == 200 and r.json() == {"status": "ok"}
        r = await client.get("/health/ready")
        assert r.status_code == 200

    settings2 = Settings(mcp_transport="http", rate_limit_per_minute=10_000)
    app2 = build_app(settings2)
    transport2 = httpx.ASGITransport(app=app2)
    async with httpx.AsyncClient(transport=transport2, base_url="http://t") as client:
        r = await client.get("/health/ready")
        assert r.status_code == 503
        assert "TWELVEDATA_API_KEY" in r.json()["reasons"][0]


def test_host_allowlist_enforced() -> None:
    from starlette.testclient import TestClient

    from market_intelligence.server import build_app

    settings = Settings(
        mcp_transport="http",
        mcp_allowed_hosts=["allowed.example.com"],
        rate_limit_per_minute=10_000,
    )
    app = build_app(settings)
    with TestClient(app) as client:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
        }
        bad = client.post("/mcp", json=body, headers={"host": "evil.com"})
        assert bad.status_code in (400, 403, 421)
        ok = client.post("/mcp", json=body, headers={"host": "allowed.example.com"})
        assert ok.status_code == 200


def test_production_requires_auth_and_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    from market_intelligence.config import load_settings

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MCP_TRANSPORT", "http")
    with pytest.raises(ValueError, match="MCP_AUTH_ENABLED"):
        load_settings()
    monkeypatch.setenv("MCP_AUTH_ENABLED", "true")
    monkeypatch.setenv("OAUTH_ISSUER_URL", "https://i.example.com")
    monkeypatch.setenv("OAUTH_JWKS_URL", "https://i.example.com/jwks")
    monkeypatch.setenv("OAUTH_AUDIENCE", "https://mcp.example.com")
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    with pytest.raises(ValueError, match="MCP_ALLOWED_HOSTS"):
        load_settings()
