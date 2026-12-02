# Proveedores de datos

Documentación oficial consultada antes de escribir cada adaptador. Todos los
`source_url` que viajan en las respuestas se sanitizan (se eliminan
`apikey`/`token` de la query).

## Twelve Data (primario, `MARKET_PROVIDER=twelvedata`)

Docs: <https://twelvedata.com/docs> — `https://api.twelvedata.com`
Clave: query param `apikey` (se elimina de `source_url`).

| Endpoint | Uso |
|---|---|
| `GET /symbol_search` | búsqueda de instrumentos (symbol, name, exchange, mic, currency, type, country) |
| `GET /quote` | cotización puntual |
| `GET /time_series` | OHLCV; `start_date`/`end_date`, `adjust=all\|splits\|dividends\|none`, `outputsize`, `timezone=UTC` |
| `GET /exchange_rate` | FX spot actual (`{base}/{quote}`) |
| `GET /dividends` | dividendos con `ex_date` |
| `GET /splits` | splits (`ratio`, `from_factor`, `to_factor`) |
| `GET /market_state` | estado de mercados/exchanges |
| `GET /statistics` | fundamentales actuales (market_cap, PER, beta, dividend yield) |
| `GET /income_statement`, `/balance_sheet`, `/cash_flow` | estados no-US; **no** point-in-time |
| `GET /earliest_timestamp` | inicio de historia reportado por el proveedor (data coverage) |

Notas: Twelve Data puede devolver HTTP 200 con `{"status":"error","code":...}` —
mapeo: 400→`INVALID_INPUT` (o `NOT_FOUND` si "not found"), 401→`UNAUTHORIZED`,
403→`DATA_NOT_ENTITLED`, 404→`NOT_FOUND`, 429→`RATE_LIMITED`. Cabeceras
`api-credits-used/left` alimentan la métrica de cuota.

## Finnhub (secundario, si `FINNHUB_API_KEY` está definida)

Docs: <https://finnhub.io/docs/api> — `https://finnhub.io/api/v1`
Clave: cabecera `X-Finnhub-Token`. 403 → `DATA_NOT_ENTITLED`.

| Endpoint | Uso |
|---|---|
| `GET /quote` | fallback de cotización **solo MICs US** (sufijos no-US no mapeados) — claves compactas `c d dp h l o pc t` |
| `GET /search` | búsqueda (fallback) |
| `GET /stock/metric` | fundamentales actuales (fallback) |
| `GET /calendar/earnings` | calendario de resultados (preferente) |
| `GET /stock/recommendation` | consenso de analistas por periodo (preferente) |

## SEC EDGAR (sin clave; `MARKET_SEC_USER_AGENT` con contacto obligatorio)

Docs: <https://www.sec.gov/search-filings/edgar-application-programming-interfaces>
Acceso razonable ≤10 req/s (`MARKET_SEC_RATE_LIMIT_PER_MINUTE`).

| Endpoint | Uso |
|---|---|
| `GET /files/company_tickers.json` | mapa ticker→CIK (caché `MARKET_TTL_CIK_MAP_SECONDS`) |
| `GET /api/xbrl/companyfacts/CIK{10d}.json` | estados US (income/balance/cash_flow) |

Point-in-time: con `as_of` solo se usan facts con `filed <= as_of`; si un
métrica/periodo aparece en varios filings se toma el último `filed <= as_of` y
se marca `is_restated`. Tipos de estado mediante allowlist documentada de
conceptos us-gaap (`services/statements.py`).

## BCE (sin clave; `MARKET_ECB_ENABLED=true` por defecto)

Docs: <https://data.ecb.europa.eu/help/api/overview>
`GET https://data-api.ecb.europa.eu/service/data/EXR/D.{CCY}.EUR.SP00.A?format=csvdata`
con `startPeriod`/`endPeriod`.

Tipos de referencia diarios EXR = unidades de divisa por 1 EUR. Se usan para FX
histórico (`at`) y para convertir a `base_currency` en `market_compare_assets`.
Etiquetados `price_type: reference_rate`, `data_mode: end_of_day` — no son
cotizaciones ejecutables. Cruces no-EUR por triangulación:
`rate(base→quote) = EXR[quote] / EXR[base]`.
