"""Server assembly: MCPServer, health routes, metrics route, HTTP app."""

from __future__ import annotations

import logging

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from market_intelligence import __version__
from market_intelligence.config import SERVER_NAME, SERVER_SCOPE, Settings
from market_intelligence.infrastructure.auth import JWTTokenVerifier
from market_intelligence.infrastructure.cache import build_cache
from market_intelligence.infrastructure.logging import configure_logging
from market_intelligence.infrastructure.middleware import StructuredErrorMCPServer
from market_intelligence.infrastructure.rate_limit import RateLimiter
from market_intelligence.providers.router import ProviderRouter, build_providers
from market_intelligence.services.market_service import MarketService
from market_intelligence.tools import register_tools

logger = logging.getLogger(__name__)


def build_server(settings: Settings) -> tuple[MCPServer[None], RateLimiter]:
    token_verifier = None
    auth_settings = None
    if settings.mcp_auth_enabled:
        if not (settings.oauth_issuer_url and settings.oauth_jwks_url):
            raise ValueError("MCP_AUTH_ENABLED requires OAUTH_ISSUER_URL and OAUTH_JWKS_URL")
        audience = settings.oauth_audience or settings.mcp_resource_url
        if not audience:
            raise ValueError("MCP_AUTH_ENABLED requires OAUTH_AUDIENCE or MCP_RESOURCE_URL")
        token_verifier = JWTTokenVerifier(
            jwks_url=settings.oauth_jwks_url,
            issuer=settings.oauth_issuer_url,
            audience=audience,
            required_scope=SERVER_SCOPE,
        )
        auth_settings = AuthSettings(
            issuer_url=AnyHttpUrl(settings.oauth_issuer_url),
            resource_server_url=(
                AnyHttpUrl(settings.mcp_resource_url) if settings.mcp_resource_url else None
            ),
            required_scopes=[SERVER_SCOPE],
        )

    server: MCPServer[None] = StructuredErrorMCPServer(
        name=SERVER_NAME,
        version=__version__,
        instructions=(
            "Normalized market data with explicit provenance and freshness: "
            "quotes, OHLCV bars, FX, technical indicators, fundamentals, "
            "financial statements, corporate actions and comparisons. "
            "data_mode and freshness_status are declared, never inferred "
            "from timestamps. Not investment advice."
        ),
        token_verifier=token_verifier,
        auth=auth_settings,
    )

    @server.custom_route("/health/live", methods=["GET"], include_in_schema=False)
    async def health_live(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    @server.custom_route("/health/ready", methods=["GET"], include_in_schema=False)
    async def health_ready(request: Request) -> Response:
        reasons: list[str] = []
        if not settings.twelvedata_api_key.get_secret_value():
            reasons.append("primary provider key missing (TWELVEDATA_API_KEY)")
        if settings.mcp_auth_enabled and not (
            settings.oauth_issuer_url and settings.oauth_jwks_url
        ):
            reasons.append("auth enabled but OAuth endpoints missing")
        status = 503 if reasons else 200
        return JSONResponse(
            {"status": "ok" if not reasons else "not_ready", "reasons": reasons},
            status_code=status,
        )

    if settings.metrics_enabled:

        @server.custom_route("/metrics", methods=["GET"], include_in_schema=False)
        async def metrics(request: Request) -> Response:
            from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

            return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    limiter = RateLimiter(
        per_minute=settings.rate_limit_per_minute,
        max_concurrent=settings.max_concurrent_tool_calls,
    )
    cache = build_cache(
        settings.market_cache_enabled,
        settings.market_redis_url.get_secret_value(),
    )
    providers, _clients = build_providers(settings, cache)
    router = ProviderRouter(list(providers.values()))
    service = MarketService(settings, router, cache)
    register_tools(server, service, limiter)
    return server, limiter


def build_app(settings: Settings) -> Starlette:
    server, _ = build_server(settings)
    # With no explicit allowlist we let the SDK apply its localhost
    # DNS-rebinding defaults; production must set MCP_ALLOWED_HOSTS.
    transport_security = (
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.mcp_allowed_hosts,
            allowed_origins=settings.mcp_allowed_origins,
        )
        if settings.mcp_allowed_hosts
        else None
    )
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        max_request_body_size=settings.mcp_max_request_bytes,
        transport_security=transport_security,
        host=settings.mcp_host,
    )


def serve(settings: Settings) -> None:
    configure_logging(settings.log_level)
    if settings.mcp_transport == "stdio":
        server, _ = build_server(settings)
        server.run("stdio")
        return
    import uvicorn

    app = build_app(settings)
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port, log_config=None)
