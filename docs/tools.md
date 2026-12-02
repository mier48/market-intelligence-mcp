# Herramientas

Todas son `read_only`, `idempotent`, `open_world=true` (proveedores externos),
`destructive=false`, con `structuredContent` y `outputSchema` generado.
Errores: `{code, message, retryable, request_id, details?}` (ver decisions.md para
la lista de códigos). Alcance OAuth: `market:read`.

## P0

| Herramienta | Descripción |
|---|---|
| `market_search_assets` | Búsqueda por símbolo/nombre. Devuelve todas las coincidencias; marca `ambiguous=true` y `ambiguity_groups` cuando un símbolo mapea a varios MICs/monedas — nunca elige automáticamente. Filtros `asset_types`, `exchange_mic`; `limit` 1–50 (def. 20), cursor. |
| `market_get_data_coverage` | Capacidades declaradas por proveedor e instrumento, `data_mode` declarado, `history_start` (vía `earliest_timestamp`), `entitlement_status` (aprendido de 403s). |
| `market_get_quote` | Cotización con `freshness_status` (fresh/stale/last_closed_session/unknown) y `data_mode` declarado. `require_real_time` → `DATA_NOT_ENTITLED` si el modo declarado no es `real_time` (`STALE_DATA` si mercado cerrado). `max_age_seconds` → `STALE_DATA` en sesión abierta. `allow_stale` permite caché previa ante fallo upstream con aviso `STALE_FALLBACK`. |
| `market_get_quotes` | Hasta 20 `instrument_ids`; respuesta parcial con errores por instrumento. |
| `market_get_historical_prices` | OHLCV `1m,5m,15m,1h,1d,1w,1mo`; `adjustment` raw\|split_adjusted\|total_return (mapea a `adjust` de Twelve Data). Validación OHLC, dedupe con aviso, orden ascendente, `possible_gaps` (weekdays ausentes — pueden ser festivos/halts, nunca se rellenan), `is_final=false` para barras cuyo periodo no ha terminado en la zona horaria del exchange. Paginación por cursor (máx. `MARKET_MAX_BARS_PER_PAGE`). |
| `market_get_fx_rate` | Sin `at`: spot actual de Twelve Data. Con `at`: tipo de referencia diario del BCE (o último día hábil previo, con aviso indicando la fecha real) — nunca un tipo actual presentado como histórico. Cruces no-EUR por triangulación EUR. |
| `market_get_technical_indicators` | Motor local (float): `sma`, `ema` (semilla SMA), `rsi` (Wilder, 14), `macd` (12/26/9), `atr` (Wilder, 14), `bollinger` (20, k=2, std poblacional), `realized_volatility` (20, anualizada por intervalo). Máx. 10 indicadores; warm-up ampliado automáticamente; si los datos son insuficientes los valores son `null` con aviso (nunca se publican parcialmente). |

## P1

| Herramienta | Descripción |
|---|---|
| `market_get_market_overview` | Benchmarks por región desde `MARKET_OVERVIEW_BENCHMARKS_US/_EU` (ETFs etiquetados `proxy_type: etf_proxy`) + `market_state` por exchange. |
| `market_get_fundamentals` | Actuales vía Twelve Data `/statistics` (fallback Finnhub `/stock/metric`). `as_of` histórico solo vía SEC EDGAR (US); en otro caso `INVALID_INPUT` — los datos actuales nunca se presentan como históricos. |
| `market_get_financial_statements` | `income\|balance\|cash_flow`. US: EDGAR companyfacts con point-in-time (`filed <= as_of`, `is_restated` en refilings). No-US: Twelve Data (etiquetado **no** point-in-time). |
| `market_get_corporate_actions` | Dividendos y splits (Twelve Data `/dividends`, `/splits`). |
| `market_get_dividends` | Historial con `ex_date`; frecuencia observada derivada de los intervalos entre `ex_date`. |
| `market_get_earnings_calendar` | Finnhub `/calendar/earnings` (preferente). |
| `market_compare_assets` | Intersección de fechas comunes, mismo ajuste para todos, conversión FX diaria BCE a `base_currency` (def. EUR). Métricas: retorno total, retorno anualizado, vol anualizada, max drawdown, correlación/beta vs benchmark. Incluye bloque `methodology`. |

## P2

| Herramienta | Descripción |
|---|---|
| `market_get_analyst_estimates` | Finnhub `/stock/recommendation`: conteos por rating y periodo + tamaño de muestra; no se inventan objetivos. `as_of` filtra periodos `<= as_of`. |
| `market_screen_stocks` | Criba un universo explícito de `instrument_ids` (máx. `MARKET_SCREEN_MAX_UNIVERSE`, def. 50). Filtros sobre allowlist de campos (price, change_pct, volume, market_cap, pe_ratio, dividend_yield, beta, distancia a máx/mín 52s) con operadores `gt\|gte\|lt\|lte\|eq\|between` (máx. 10). Solo datos actuales (`as_of` debe ser nulo). `universe_coverage` reporta evaluados vs `missing_data` — un instrumento sin campo disponible se reporta como `missing_data`, nunca se excluye en silencio. |

## Códigos de error

`INVALID_INPUT`, `NOT_FOUND`, `UNAUTHORIZED`, `DATA_NOT_ENTITLED`,
`RATE_LIMITED` (retryable), `UPSTREAM_UNAVAILABLE` (retryable), `STALE_DATA`
(retryable), `INSUFFICIENT_DATA`, `COMPUTATION_LIMIT` (retryable),
`RATE_LIMIT_EXCEEDED` (retryable, límite local), `INTERNAL_ERROR`.
