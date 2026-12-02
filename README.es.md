<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/header-dark.es.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/header-light.es.svg">
    <img alt="Market Intelligence — Financial Intelligence MCP" src="docs/assets/header-light.es.svg" width="100%">
  </picture>
</p>

<p align="center"><a href="README.md">English</a> · <strong>Español</strong></p>

<p align="center">
  Servidor MCP de datos de mercado: quotes, histórico OHLCV, FX, indicadores técnicos,<br>
  fundamentales, statements, dividendos, splits, calendario de resultados y comparación multi-activo.<br>
  Procedencia, modo de dato y frescura siempre explícitos.
</p>

<p align="center">
  <a href="https://github.com/mier48/market-intelligence-mcp/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/mier48/market-intelligence-mcp/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12%2B-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="MCP SDK" src="https://img.shields.io/badge/MCP%20SDK-2.3.0-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="Transporte" src="https://img.shields.io/badge/Transporte-Streamable%20HTTP%20%C2%B7%20stdio-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-slim%20multi--stage-0F8B7D?style=flat-square&labelColor=3B3F45">
  <img alt="Tipos" src="https://img.shields.io/badge/pyright-strict-0F8B7D?style=flat-square&labelColor=3B3F45">
</p>

<p align="center">
  <a href="#inicio-rápido">Inicio rápido</a> ·
  <a href="#herramientas">Herramientas</a> ·
  <a href="#arquitectura">Arquitectura</a> ·
  <a href="#contrato-de-respuesta">Contrato</a> ·
  <a href="#configuración">Configuración</a> ·
  <a href="#seguridad-y-operación">Seguridad</a> ·
  <a href="#documentación">Documentación</a>
</p>

---

## Principios

| Principio | Consecuencia en el código |
|---|---|
| `data_mode` nunca inferido | Declarado por MIC en `MARKET_DATA_MODE_BY_MIC`; el timestamp de una cotización no decide si es real-time, delayed o end_of_day. |
| Nunca "actual como histórico" | `as_of` histórico solo se responde con datos point-in-time reales (SEC EDGAR); si no existen → `INVALID_INPUT`. |
| Ambigüedad visible | Un ticker en varios MICs/monedas devuelve todas las coincidencias con `ambiguous=true` — nunca se elige automáticamente. |
| Fallback con procedencia | `ProviderRouter` sustituye proveedor solo tras validar moneda/MIC/ajuste; nunca mezcla barras de proveedores distintos en una serie. |
| Huecos declarados, no rellenados | `possible_gaps` reporta weekdays ausentes (festivos/halts); `is_final=false` en barras abiertas según la zona horaria del exchange. |
| Parcial ≠ vacío | `market_get_quotes` devuelve errores por instrumento; `allow_stale` es opt-in y siempre avisa `STALE_FALLBACK`. |

## Herramientas

Las 16 herramientas son `readOnlyHint`, `idempotentHint` y `openWorldHint`
(fuentes externas). Referencia completa en [docs/tools.md](docs/tools.md).

### P0 — precios, búsqueda e indicadores

| Herramienta | Descripción | Entradas clave |
|---|---|---|
| `market_search_assets` | Búsqueda con todos los matches y grupos de ambigüedad. | `query`, `asset_types?`, `exchange_mic?`, `limit`, `cursor` |
| `market_get_data_coverage` | Capacidades por proveedor, modo declarado, entitlements. | `instrument_ids` |
| `market_get_quote` | Cotización con `data_mode` + `freshness_status`. | `instrument_id`, `require_real_time?`, `max_age_seconds?`, `allow_stale?` |
| `market_get_quotes` | Hasta 20 instrumentos, respuesta parcial por instrumento. | `instrument_ids`, `allow_stale?` |
| `market_get_historical_prices` | OHLCV 1m–1mo con validación, gaps e `is_final`. | `instrument_id`, `interval`, `start`, `end`, `adjustment` |
| `market_get_fx_rate` | Spot actual (Twelve Data) o tipo de referencia BCE (`at`). | `base`, `quote`, `at?` |
| `market_get_technical_indicators` | sma/ema/rsi/macd/atr/bollinger/realized_vol locales. | `instrument_id`, `indicators[]`, `interval`, `start`, `end` |
| `market_get_market_overview` | Benchmarks por región + estado por exchange. | `regions?` |

### P1 — fundamentales, acciones corporativas y comparación

| Herramienta | Descripción | Entradas clave |
|---|---|---|
| `market_get_fundamentals` | Métricas actuales; `as_of` solo vía SEC (US). | `instrument_id`, `metrics[]`, `as_of?` |
| `market_get_financial_statements` | income/balance/cash_flow; US point-in-time por XBRL. | `instrument_id`, `statement`, `period`, `limit`, `as_of?` |
| `market_get_corporate_actions` | Dividendos y splits. | `instrument_id`, `start`, `end` |
| `market_get_dividends` | Historial con frecuencia observada desde `ex_date`. | `instrument_id`, `start?`, `end?` |
| `market_get_earnings_calendar` | Calendario de resultados (Finnhub). | `start`, `end`, `instrument_ids?` |
| `market_compare_assets` | Retornos/vol/drawdown/beta alineados por fecha y FX. | `instrument_ids`, `start`, `end`, `interval`, `base_currency?`, `benchmark?` |

### P2 — consenso y cribado

| Herramienta | Descripción | Entradas clave |
|---|---|---|
| `market_get_analyst_estimates` | Conteos de recomendaciones por periodo + muestra. | `instrument_id`, `as_of?` |
| `market_screen_stocks` | Criba un universo explícito con filtros allowlist. | `instrument_ids` (≤50), `filters[]` (≤10) |

## Arquitectura

```mermaid
flowchart LR
    Client -->|JSON-RPC /mcp o stdio| Server[MCPServer]
    Server --> Wrap[tool wrapper<br/>rate limit · semáforo · métricas]
    Wrap --> Svc[MarketService]
    Svc --> Resolver[InstrumentResolver<br/>CC:SYMBOL:MIC]
    Svc --> Router[ProviderRouter<br/>fallback + CoverageRegistry]
    Router --> TD[TwelveData]
    Router --> FH[Finnhub]
    Router --> SEC[SEC EDGAR]
    Router --> ECB[ECB EXR]
    Svc --> Norm[Normalizer<br/>OHLC · gaps · finalidad]
    Svc --> Ind[IndicatorEngine local]
    Router --> HTTP[ProviderHttp<br/>allowlist · breaker · retries]
    Router --> Cache[Cache TTL<br/>memoria o Redis]
```

Cada proveedor declara capacidades explícitas (sin métodos falsos); el router
hace fallback por tipo de dato validando moneda, MIC y ajuste. El HTTP
saliente aplica allowlist de host, sin redirects automáticos, límite de
bytes, bucket + semáforo por proveedor, circuit breaker y retries con jitter
honrando `Retry-After`; las claves nunca aparecen en `source_url` ni en logs.

## Contrato de respuesta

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
<summary>Códigos de error</summary>

`INVALID_INPUT` · `NOT_FOUND` · `AMBIGUOUS_INSTRUMENT` · `DATA_NOT_ENTITLED` ·
`RATE_LIMITED` · `UPSTREAM_UNAVAILABLE` · `STALE_DATA` · `INSUFFICIENT_DATA` ·
`COMPUTATION_LIMIT` · `INFEASIBLE_CONSTRAINTS` · `UNAUTHORIZED` ·
`INTERNAL_ERROR` (inesperados; añadido al listado del spec, ver
[docs/decisions.md](docs/decisions.md)).

</details>

## Inicio rápido

```bash
uv sync
uv run market-intelligence-mcp            # stdio
# o: uv run python -m market_intelligence
```

```bash
MCP_TRANSPORT=http uv run market-intelligence-mcp
# MCP en http://127.0.0.1:8000/mcp · salud en /health/live y /health/ready
```

```bash
docker build -t market-intelligence-mcp .
docker run --rm -p 8000:8000 -e TWELVEDATA_API_KEY=… market-intelligence-mcp
# o: docker compose up --build
```

```bash
npx @modelcontextprotocol/inspector uv run market-intelligence-mcp
```

> [!IMPORTANT]
> `/health/ready` devuelve 503 sin `TWELVEDATA_API_KEY` (proveedor primario).
> `FINNHUB_API_KEY` es opcional (fallback US, calendario, recomendaciones).

## Configuración

Copia `.env.example` a `.env`. Esenciales:

| Variable | Defecto | Descripción |
|---|---|---|
| `TWELVEDATA_API_KEY` | — | Clave del proveedor primario |
| `FINNHUB_API_KEY` | — | Fallback US + earnings + recommendations |
| `MARKET_SEC_USER_AGENT` | — | Contacto real (fair access SEC) |
| `MARKET_DATA_MODE_BY_MIC` | — | Ej. `XNAS=real_time,XETR=delayed:900` |
| `MARKET_CACHE_ENABLED` | `false` | Caché en memoria o Redis |

<details>
<summary>Tabla completa de variables</summary>

| Variable | Defecto | Descripción |
|---|---|---|
| `APP_ENV` | `development` | `development` \| `test` \| `production` |
| `MCP_TRANSPORT` | `stdio` | Transporte MCP |
| `MCP_HOST` / `MCP_PORT` | `127.0.0.1` / `8000` | Bind HTTP |
| `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` | — | Protección DNS rebinding / Origin |
| `MCP_MAX_REQUEST_BYTES` | `1048576` | Tamaño máximo de petición |
| `MCP_AUTH_ENABLED` | `false` | Verificación JWT (oblig. en producción) |
| `OAUTH_ISSUER_URL` / `OAUTH_JWKS_URL` / `OAUTH_AUDIENCE` | — | Emisor, JWKS y audiencia |
| `MCP_RESOURCE_URL` | — | URL del resource server |
| `RATE_LIMIT_PER_MINUTE` | `60` | Límite por identidad |
| `MAX_CONCURRENT_TOOL_CALLS` | `8` | Semáforo global |
| `METRICS_ENABLED` | `false` | Expone `/metrics` |
| `LOG_LEVEL` | `INFO` | Nivel de logs JSON |
| `MARKET_PROVIDER` | `twelvedata` | Proveedor primario |
| `TWELVEDATA_API_KEY` | — | Clave Twelve Data |
| `FINNHUB_API_KEY` | — | Clave Finnhub (opcional) |
| `MARKET_SEC_USER_AGENT` | — | User-Agent con contacto (SEC) |
| `MARKET_ECB_ENABLED` | `true` | Proveedor ECB EXR |
| `MARKET_REQUEST_TIMEOUT_SECONDS` | `10` | Timeout por petición |
| `MARKET_MAX_BARS_PER_PAGE` | `1000` | Máx. barras por página |
| `MARKET_TWELVEDATA_RATE_LIMIT_PER_MINUTE` | `55` | Bucket Twelve Data |
| `MARKET_FINNHUB_RATE_LIMIT_PER_MINUTE` | `50` | Bucket Finnhub |
| `MARKET_SEC_RATE_LIMIT_PER_MINUTE` | `540` | < 10 req/s (fair access) |
| `MARKET_ECB_RATE_LIMIT_PER_MINUTE` | `30` | Bucket ECB |
| `MARKET_PROVIDER_MAX_RETRIES` | `3` | Retries con jitter |
| `MARKET_CIRCUIT_BREAKER_FAILURES` | `5` | Fallos que abren el breaker |
| `MARKET_CIRCUIT_BREAKER_COOLDOWN_SECONDS` | `60` | Enfriamiento del breaker |
| `MARKET_MAX_RESPONSE_BYTES` | `20971520` | Límite de respuesta |
| `MARKET_CACHE_ENABLED` | `false` | Activa caché |
| `MARKET_REDIS_URL` | — | Backend Redis (si no, memoria) |
| `MARKET_TTL_QUOTE_SECONDS` | `15` | TTL de quotes |
| `MARKET_TTL_BARS_SECONDS` | `86400` | TTL de barras |
| `MARKET_TTL_CATALOG_SECONDS` | `21600` | TTL de catálogo/símbolos |
| `MARKET_TTL_FUNDAMENTALS_SECONDS` | `21600` | TTL de fundamentales |
| `MARKET_TTL_FX_SECONDS` | `86400` | TTL de FX |
| `MARKET_TTL_CIK_MAP_SECONDS` | `86400` | TTL del mapa ticker→CIK |
| `MARKET_DATA_MODE_BY_MIC` | — | Modo declarado por MIC |
| `MARKET_OVERVIEW_BENCHMARKS_US` | `US:SPY:XARC` | Benchmarks US (`etf_proxy`) |
| `MARKET_OVERVIEW_BENCHMARKS_EU` | `DE:EXS1:XETR` | Benchmarks EU (`etf_proxy`) |
| `MARKET_SCREEN_MAX_UNIVERSE` | `50` | Universo máximo de screen |
| `MARKET_GET_QUOTES_MAX` | `20` | Máx. instrumentos por llamada |

</details>

## Seguridad y operación

- **OAuth 2.0 resource server**: JWT RS256/ES256 vía JWKS; scope `market:read`.
- **Transport security**: `MCP_ALLOWED_HOSTS` (ej. `localhost:*,127.0.0.1:*`);
  en producción con HTTP es obligatorio.
- **HTTP saliente endurecido**: host allowlist, sin auto-redirects, límite de
  bytes, bucket + semáforo por proveedor, circuit breaker (solo 429/5xx/
  timeouts), retries con jitter honrando `Retry-After`; claves en query se
  eliminan de `source_url` y nunca se registran.
- **Caché**: TTL por tipo de dato; backend en memoria o Redis
  (`MARKET_REDIS_URL`); entradas caducadas conservadas en gracia para
  `allow_stale`.
- **Salud**: `/health/live`, `/health/ready` (503 sin clave primaria),
  `/metrics` opcional.

## Calidad

```bash
uv run ruff check . && uv run ruff format --check .
uv run pyright          # strict, 0 errores
uv run pytest           # unit + integración (respx) + contract; live con RUN_LIVE_TESTS=1
uv run pip-audit
```

CI (`.github/workflows/ci.yml`): ruff, format, pyright, pytest y
`docker build` en cada push/PR.

## Alcance y limitaciones

- Finnhub solo como fallback US (sufijos no-US sin mapear); ECB siempre
  `price_type: reference_rate`, no ejecutable.
- `total_return` mapea a `adjust=all` de Twelve Data (documentado).
- Fundamentals `as_of` solo para US vía SEC; no-US statements etiquetados
  no point-in-time.
- `market_get_market_overview` usa ETFs como `proxy_type: etf_proxy`.
- **ChatGPT**: soporte MCP completo en planes Business/Enterprise (Pro
  permite conectores de lectura); endpoint HTTPS con OAuth tras proxy TLS.
- Los datos se reportan con procedencia y frescura explícitas, pero su
  exactitud depende del proveedor; nada de lo devuelto constituye
  asesoramiento de inversión.

## Documentación

- [docs/tools.md](docs/tools.md) — referencia de las 16 herramientas
- [docs/data-providers.md](docs/data-providers.md) — endpoints usados y URLs de documentación oficial
- [docs/decisions.md](docs/decisions.md) — desviaciones y convenciones

---

## Financial Intelligence MCP

| Repositorio | Rol |
|---|---|
| **market-intelligence-mcp** (este) | Datos de mercado con procedencia |
| [portfolio-intelligence-mcp](https://github.com/mier48/portfolio-intelligence-mcp) | Análisis cuantitativo de carteras |
| [financial-news-mcp](https://github.com/mier48/financial-news-mcp) | Noticias, filings y macro |
