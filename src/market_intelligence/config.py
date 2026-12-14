"""Environment-driven settings (pydantic-settings)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BeforeValidator, SecretStr
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

SERVER_SCOPE = "market:read"
SERVER_NAME = "market-intelligence-mcp"

# NoDecode: pydantic-settings would otherwise require JSON arrays in env vars.
CommaList = Annotated[
    list[str],
    NoDecode,
    BeforeValidator(
        lambda v: [s.strip() for s in v.split(",") if s.strip()] if isinstance(v, str) else v
    ),
]

# "K1=V1,K2=V2" -> {"K1": "V1", ...}
CommaMap = Annotated[
    dict[str, str],
    NoDecode,
    BeforeValidator(
        lambda v: (
            {
                kv.split("=", 1)[0].strip(): kv.split("=", 1)[1].strip()
                for kv in v.split(",")
                if "=" in kv
            }
            if isinstance(v, str)
            else v
        )
    ),
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["development", "test", "production"] = "development"

    mcp_transport: Literal["stdio", "http"] = "stdio"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8000
    mcp_allowed_hosts: CommaList = []
    mcp_allowed_origins: CommaList = []
    mcp_max_request_bytes: int = 1 * 1024 * 1024

    mcp_auth_enabled: bool = False
    mcp_auth_mode: Literal["oauth", "cloudflare_access", "token"] = "oauth"
    mcp_auth_token: SecretStr = SecretStr("")
    oauth_issuer_url: str = ""
    oauth_jwks_url: str = ""
    oauth_audience: str = ""
    mcp_resource_url: str = ""

    rate_limit_per_minute: int = 60
    max_concurrent_tool_calls: int = 8
    metrics_enabled: bool = False
    log_level: str = "INFO"

    # Providers (spec 2.6)
    market_provider: Literal["twelvedata"] = "twelvedata"
    twelvedata_api_key: SecretStr = SecretStr("")
    finnhub_api_key: SecretStr = SecretStr("")
    market_sec_user_agent: str = ""
    market_ecb_enabled: bool = True
    market_request_timeout_seconds: float = 10.0
    market_max_bars_per_page: int = 1000
    market_twelvedata_rate_limit_per_minute: int = 55
    market_finnhub_rate_limit_per_minute: int = 50
    market_sec_rate_limit_per_minute: int = 540
    market_ecb_rate_limit_per_minute: int = 30
    market_provider_max_retries: int = 3
    market_circuit_breaker_failures: int = 5
    market_circuit_breaker_cooldown_seconds: float = 60.0
    market_max_response_bytes: int = 20 * 1024 * 1024

    # Cache
    market_cache_enabled: bool = False
    market_redis_url: SecretStr = SecretStr("")
    market_ttl_quote_seconds: float = 15.0
    market_ttl_bars_seconds: float = 86_400.0
    market_ttl_catalog_seconds: float = 21_600.0
    market_ttl_fundamentals_seconds: float = 21_600.0
    market_ttl_fx_seconds: float = 86_400.0
    market_ttl_cik_map_seconds: float = 86_400.0

    # Declared data mode per MIC, e.g. "XNAS=real_time,XETR=delayed:900"
    market_data_mode_by_mic: CommaMap = {}

    # Market overview benchmark instrument_ids per region
    market_overview_benchmarks_us: CommaList = ["US:SPY:XARC"]
    market_overview_benchmarks_eu: CommaList = ["DE:EXS1:XETR"]

    market_screen_max_universe: int = 50
    market_get_quotes_max: int = 20


def load_settings(transport: Literal["stdio", "http"] | None = None) -> Settings:
    settings = Settings() if transport is None else Settings(mcp_transport=transport)
    if settings.app_env == "production" and settings.mcp_transport == "http":
        if not settings.mcp_auth_enabled:
            msg = (
                "Refusing to start: APP_ENV=production with HTTP transport "
                "requires MCP_AUTH_ENABLED=true"
            )
            raise ValueError(msg)
        if not settings.mcp_allowed_hosts:
            msg = (
                "Refusing to start: APP_ENV=production with HTTP transport "
                "requires MCP_ALLOWED_HOSTS (e.g. 'mcp.example.com') to be set"
            )
            raise ValueError(msg)
    return settings
