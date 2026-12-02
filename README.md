<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/header-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/header-light.svg">
    <img alt="Market Intelligence — Financial Intelligence MCP" src="docs/assets/header-light.svg" width="100%">
  </picture>
</p>

<p align="center"><strong>English</strong> · <a href="README.es.md">Español</a></p>

<p align="center">
  Market data MCP server: quotes, OHLCV history, FX, technical indicators,<br>
  fundamentals, statements, dividends, splits, earnings calendar and multi-asset comparison.<br>
  Provenance, data mode and freshness are always explicit.
</p>

<p align="center">
  <a href="https://github.com/mier48/market-intelligence-mcp/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/mier48/market-intelligence-mcp/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12%2B-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="MCP SDK" src="https://img.shields.io/badge/MCP%20SDK-2.3.0-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="Transport" src="https://img.shields.io/badge/Transport-Streamable%20HTTP%20%C2%B7%20stdio-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-slim%20multi--stage-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="Types" src="https://img.shields.io/badge/pyright-strict-0F8B7D?style=flat-square&labelColor=3B3F45">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#tools">Tools</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#response-contract">Contract</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#security-and-operations">Security</a> ·
  <a href="#documentation">Documentation</a>
</p>

---

## Principles

| Principle | Consequence in the code |
|---|---|
| `data_mode` never inferred | Declared per MIC in `MARKET_DATA_MODE_BY_MIC`; a quote's timestamp does not decide whether it is real_time, delayed or end_of_day. |
| Never "current as historical" | Historical `as_of` is only answered with real point-in-time data (SEC EDGAR); otherwise → `INVALID_INPUT`. |
| Ambiguity made visible | A ticker present on several MICs/currencies returns all matches with `ambiguous=true` — it is never picked automatically. |
| Fallback with provenance | `ProviderRouter` substitutes a provider only after validating currency/MIC/adjustment; it never mixes bars from different providers in one series. |
| Gaps declared, not filled | `possible_gaps` reports missing weekdays (holidays/halts); `is_final=false` on open bars according to the exchange timezone. |
| Partial ≠ empty | `market_get_quotes` returns per-instrument errors; `allow_stale` is opt-in and always warns `STALE_FALLBACK`. |

## Tools

All 16 tools are `readOnlyHint`, `idempotentHint` and `openWorldHint`
(external sources). Full reference in [docs/tools.md](docs/tools.md) (Spanish).

### P0 — prices, search and indicators

| Tool | Description | Key inputs |
|---|---|---|
| `market_search_assets` | Search returning every match and ambiguity groups. | `query`, `asset_types?`, `exchange_mic?`, `limit`, `cursor` |
| `market_get_data_coverage` | Capabilities per provider, declared mode, entitlements. | `instrument_ids` |
| `market_get_quote` | Quote with `data_mode` + `freshness_status`. | `instrument_id`, `require_real_time?`, `max_age_seconds?`, `allow_stale?` |
| `market_get_quotes` | Up to 20 instruments, per-instrument partial response. | `instrument_ids`, `allow_stale?` |
| `market_get_historical_prices` | OHLCV 1m–1mo with validation, gaps and `is_final`. | `instrument_id`, `interval`, `start`, `end`, `adjustment` |
| `market_get_fx_rate` | Current spot (Twelve Data) or ECB reference rate (`at`). | `base`, `quote`, `at?` |
| `market_get_technical_indicators` | Local sma/ema/rsi/macd/atr/bollinger/realized_vol. | `instrument_id`, `indicators[]`, `interval`, `start`, `end` |
| `market_get_market_overview` | Benchmarks per region + per-exchange status. | `regions?` |

### P1 — fundamentals, corporate actions and comparison

| Tool | Description | Key inputs |
|---|---|---|
| `market_get_fundamentals` | Current metrics; `as_of` only via SEC (US). | `instrument_id`, `metrics[]`, `as_of?` |
| `market_get_financial_statements` | income/balance/cash_flow; US point-in-time via XBRL. | `instrument_id`, `statement`, `period`, `limit`, `as_of?` |
| `market_get_corporate_actions` | Dividends and splits. | `instrument_id`, `start`, `end` |
| `market_get_dividends` | History with observed frequency from `ex_date`. | `instrument_id`, `start?`, `end?` |
| `market_get_earnings_calendar` | Earnings calendar (Finnhub). | `start`, `end`, `instrument_ids?` |
| `market_compare_assets` | Returns/vol/drawdown/beta aligned by date and FX. | `instrument_ids`, `start`, `end`, `interval`, `base_currency?`, `benchmark?` |

### P2 — consensus and screening

| Tool | Description | Key inputs |
|---|---|---|
| `market_get_analyst_estimates` | Recommendation counts per period + sample. | `instrument_id`, `as_of?` |
| `market_screen_stocks` | Screens an explicit universe with allowlisted filters. | `instrument_ids` (≤50), `filters[]` (≤10) |

## Architecture

```mermaid
flowchart LR
    Client -->|JSON-RPC /mcp or stdio| Server[MCPServer]
    Server --> Wrap[tool wrapper<br/>rate limit · semaphore · metrics]
    Wrap --> Svc[MarketService]
    Svc --> Resolver[InstrumentResolver<br/>CC:SYMBOL:MIC]
    Svc --> Router[ProviderRouter<br/>fallback + CoverageRegistry]
    Router --> TD[TwelveData]
    Router --> FH[Finnhub]
    Router --> SEC[SEC EDGAR]
    Router --> ECB[ECB EXR]
    Svc --> Norm[Normalizer<br/>OHLC · gaps · finality]
    Svc --> Ind[IndicatorEngine local]
    Router --> HTTP[ProviderHttp<br/>allowlist · breaker · retries]
    Router --> Cache[Cache TTL<br/>memory or Redis]
```

Each provider declares explicit capabilities (no stub methods); the router
falls back per data type after validating currency, MIC and adjustment. The
outbound HTTP layer applies a host allowlist, no automatic redirects, a byte
cap, per-provider token bucket + semaphore, circuit breaker and retries with
jitter honouring `Retry-After`; keys never appear in `source_url` or logs.

## Response contract

```json
{
  "schema_version": "1.0",
  "status": "ok",
  "request_id": "req_…",
  "data": {
    "quote": {
      "instrument_id": "US:AAPL:XNAS",
      "last": "…",
      "data_mode": "real_time",
      "freshness_status": "fresh",
      "market_state": "open"
    }
  },
  "sources": [{"provider": "twelvedata", "source_url": "https://api.twelvedata.com/quote?…"}],
  "warnings": []
}
```

<details>
<summary>Error codes</summary>

`INVALID_INPUT` · `NOT_FOUND` · `AMBIGUOUS_INSTRUMENT` · `DATA_NOT_ENTITLED` ·
`RATE_LIMITED` · `UPSTREAM_UNAVAILABLE` · `STALE_DATA` · `INSUFFICIENT_DATA` ·
`COMPUTATION_LIMIT` · `INFEASIBLE_CONSTRAINTS` · `UNAUTHORIZED` ·
`INTERNAL_ERROR` (unexpected; added to the spec list, see
[docs/decisions.md](docs/decisions.md)).

</details>

## Quick start

```bash
uv sync
uv run market-intelligence-mcp            # stdio
# or: uv run python -m market_intelligence
```

```bash
MCP_TRANSPORT=http uv run market-intelligence-mcp
# MCP at http://127.0.0.1:8000/mcp · health at /health/live and /health/ready
```

```bash
docker build -t market-intelligence-mcp .
docker run --rm -p 8000:8000 -e TWELVEDATA_API_KEY=… market-intelligence-mcp
# or: docker compose up --build
```

```bash
npx @modelcontextprotocol/inspector uv run market-intelligence-mcp
```

> [!IMPORTANT]
> `/health/ready` returns 503 without `TWELVEDATA_API_KEY` (primary provider).
> `FINNHUB_API_KEY` is optional (US fallback, earnings calendar, recommendations).

## Configuration

Copy `.env.example` to `.env`. Essentials:

| Variable | Default | Description |
|---|---|---|
| `TWELVEDATA_API_KEY` | — | Primary provider key |
| `FINNHUB_API_KEY` | — | US fallback + earnings + recommendations |
| `MARKET_SEC_USER_AGENT` | — | Real contact (SEC fair access) |
| `MARKET_DATA_MODE_BY_MIC` | — | E.g. `XNAS=real_time,XETR=delayed:900` |
| `MARKET_CACHE_ENABLED` | `false` | In-memory or Redis cache |

<details>
<summary>Full variable table</summary>

| Variable | Default | Description |
|---|---|---|
| `APP_ENV` | `development` | `development` \| `test` \| `production` |
| `MCP_TRANSPORT` | `stdio` | MCP transport |
| `MCP_HOST` / `MCP_PORT` | `127.0.0.1` / `8000` | HTTP bind |
| `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` | — | DNS rebinding / Origin protection |
| `MCP_MAX_REQUEST_BYTES` | `1048576` | Maximum request size |
| `MCP_AUTH_ENABLED` | `false` | JWT verification (required in production) |
| `OAUTH_ISSUER_URL` / `OAUTH_JWKS_URL` / `OAUTH_AUDIENCE` | — | Issuer, JWKS and audience |
| `MCP_RESOURCE_URL` | — | Resource server URL |
| `RATE_LIMIT_PER_MINUTE` | `60` | Per-identity limit |
| `MAX_CONCURRENT_TOOL_CALLS` | `8` | Global semaphore |
| `METRICS_ENABLED` | `false` | Exposes `/metrics` |
| `LOG_LEVEL` | `INFO` | JSON log level |
| `MARKET_PROVIDER` | `twelvedata` | Primary provider |
| `TWELVEDATA_API_KEY` | — | Twelve Data key |
| `FINNHUB_API_KEY` | — | Finnhub key (optional) |
| `MARKET_SEC_USER_AGENT` | — | User-Agent with contact (SEC) |
| `MARKET_ECB_ENABLED` | `true` | ECB EXR provider |
| `MARKET_REQUEST_TIMEOUT_SECONDS` | `10` | Per-request timeout |
| `MARKET_MAX_BARS_PER_PAGE` | `1000` | Max. bars per page |
| `MARKET_TWELVEDATA_RATE_LIMIT_PER_MINUTE` | `55` | Twelve Data bucket |
| `MARKET_FINNHUB_RATE_LIMIT_PER_MINUTE` | `50` | Finnhub bucket |
| `MARKET_SEC_RATE_LIMIT_PER_MINUTE` | `540` | < 10 req/s (fair access) |
| `MARKET_ECB_RATE_LIMIT_PER_MINUTE` | `30` | ECB bucket |
| `MARKET_PROVIDER_MAX_RETRIES` | `3` | Retries with jitter |
| `MARKET_CIRCUIT_BREAKER_FAILURES` | `5` | Failures that open the breaker |
| `MARKET_CIRCUIT_BREAKER_COOLDOWN_SECONDS` | `60` | Breaker cooldown |
| `MARKET_MAX_RESPONSE_BYTES` | `20971520` | Response cap |
| `MARKET_CACHE_ENABLED` | `false` | Enables cache |
| `MARKET_REDIS_URL` | — | Redis backend (memory otherwise) |
| `MARKET_TTL_QUOTE_SECONDS` | `15` | Quote TTL |
| `MARKET_TTL_BARS_SECONDS` | `86400` | Bars TTL |
| `MARKET_TTL_CATALOG_SECONDS` | `21600` | Catalog/symbols TTL |
| `MARKET_TTL_FUNDAMENTALS_SECONDS` | `21600` | Fundamentals TTL |
| `MARKET_TTL_FX_SECONDS` | `86400` | FX TTL |
| `MARKET_TTL_CIK_MAP_SECONDS` | `86400` | ticker→CIK map TTL |
| `MARKET_DATA_MODE_BY_MIC` | — | Declared mode per MIC |
| `MARKET_OVERVIEW_BENCHMARKS_US` | `US:SPY:XARC` | US benchmarks (`etf_proxy`) |
| `MARKET_OVERVIEW_BENCHMARKS_EU` | `DE:EXS1:XETR` | EU benchmarks (`etf_proxy`) |
| `MARKET_SCREEN_MAX_UNIVERSE` | `50` | Maximum screen universe |
| `MARKET_GET_QUOTES_MAX` | `20` | Max. instruments per call |

</details>

## Security and operations

- **OAuth 2.0 resource server**: RS256/ES256 JWT via JWKS; scope `market:read`.
- **Transport security**: `MCP_ALLOWED_HOSTS` (e.g. `localhost:*,127.0.0.1:*`);
  mandatory in production with HTTP.
- **Hardened outbound HTTP**: host allowlist, no auto-redirects, byte cap,
  per-provider bucket + semaphore, circuit breaker (429/5xx/timeouts only),
  retries with jitter honouring `Retry-After`; query-string keys are stripped
  from `source_url` and never logged.
- **Cache**: TTL per data type; in-memory or Redis backend
  (`MARKET_REDIS_URL`); expired entries kept in a grace window for
  `allow_stale`.
- **Health**: `/health/live`, `/health/ready` (503 without the primary key),
  optional `/metrics`.

## Quality

```bash
uv run ruff check . && uv run ruff format --check .
uv run pyright          # strict, 0 errors
uv run pytest           # unit + integration (respx) + contract; live with RUN_LIVE_TESTS=1
uv run pip-audit
```

CI (`.github/workflows/ci.yml`): ruff, format, pyright, pytest and
`docker build` on every push/PR.

## Scope and limitations

- Finnhub only as US fallback (unmapped non-US suffixes); ECB is always
  `price_type: reference_rate`, not executable.
- `total_return` maps to Twelve Data `adjust=all` (documented).
- Fundamentals `as_of` only for US via SEC; non-US statements are labelled
  not point-in-time.
- `market_get_market_overview` uses ETFs as `proxy_type: etf_proxy`.
- **ChatGPT**: full MCP support on Business/Enterprise plans (Pro allows
  read-only connectors); HTTPS endpoint with OAuth behind a TLS proxy.
- Data is reported with explicit provenance and freshness, but its accuracy
  depends on the provider; nothing returned constitutes investment advice.

## Documentation

- [docs/tools.md](docs/tools.md) — 16-tool reference (Spanish)
- [docs/data-providers.md](docs/data-providers.md) — endpoints used and official documentation URLs (Spanish)
- [docs/decisions.md](docs/decisions.md) — deviations and conventions (Spanish)

---

## Financial Intelligence MCP

| Repository | Role |
|---|---|
| **market-intelligence-mcp** (this one) | Market data with provenance |
| [portfolio-intelligence-mcp](https://github.com/mier48/portfolio-intelligence-mcp) | Quantitative portfolio analysis |
| [financial-news-mcp](https://github.com/mier48/financial-news-mcp) | News, filings and macro |
