# Decisiones y desviaciones

Decisiones tomadas durante la implementación (spec §2 + brief común). Se indica
cuando difieren de una lectura literal de la especificación.

## Infraestructura (heredada de portfolio-intelligence-mcp)

1. **Errores**: se añade `INTERNAL_ERROR` (no retryable, mensaje genérico) a la
   lista de códigos de la spec; los fallos inesperados ya no se reportan como
   `COMPUTATION_LIMIT`. Los `ValidationError` se reportan con
   `errors(include_url=False, include_context=False, include_input=False)` para
   no devolver datos del usuario.
2. **`StructuredErrorMCPServer`**: subclase de `MCPServer` que sobreescribe
   `call_tool` para reescribir los fallos de validación de argumentos generados
   por el SDK (ToolError → CallToolResult sin `structured_content`) en el
   payload `{code: INVALID_INPUT, ..., details: {fields: [...]}}` — solo nombres
   de campo, nunca valores. El middleware no sirve porque el SDK convierte el
   error antes de que el middleware lo vea.
3. **Transporte**: `streamable_http_app` recibe `host=settings.mcp_host`; con
   `MCP_ALLOWED_HOSTS` vacío se pasa `transport_security=None` (defecto
   localhost del SDK). `APP_ENV=production` + HTTP sin hosts permitidos → no
   arranca.

## Proveedores y datos

4. **Finnhub solo US para quotes**: los tickers no-US de Finnhub usan sufijos
   propios que no se han mapeado; el fallback de cotización/fundamentals solo
   aplica a MICs US (declarado en las capacidades del proveedor).
5. **Calendario de resultados y consenso**: Finnhub es el proveedor preferente
   para `earnings_calendar` y `analyst_estimates` (Twelve Data no ofrece
   equivalente en el plan estándar); el resto cae a Twelve Data.
6. **FX histórico y multi-moneda**: solo tipos de referencia diarios del BCE
   (EXR), etiquetados `reference_rate`/`end_of_day`, no ejecutables. Si `at`
   cae en día sin publicación se usa el último día hábil previo con aviso que
   indica la fecha real. Cruces no-EUR: `EXR[quote]/EXR[base]` (triangulación).
   Defensivamente se descartan filas fuera del rango `startPeriod/endPeriod`
   pedido.
7. **Etiqueta temporal de barras**: `start_at` lleva la fecha/hora de trading
   del exchange tal como la publica el proveedor (medianoche UTC para barras
   diarias). Para comparar fechas se usa la etiqueta (`start_at.date()`); la
   zona horaria del exchange solo decide `is_final` (cuándo termina el periodo)
   — convertir la etiqueta a la zona horaria la desplazaría un día.
8. **Ajuste de barras**: `raw→none`, `split_adjusted→splits`,
   `total_return→all` (ajuste splits+dividendos, confirmado en la doc de
   `/time_series`). Nunca se mezclan barras de proveedores distintos en una
   serie; el router solo sustituye tras validar moneda/MIC/ajuste.
9. **`data_mode` declarado**: viene de `MARKET_DATA_MODE_BY_MIC`
   (`XNAS=real_time`, `XETR=delayed:900`), defecto `unknown`. Mercado cerrado +
   cotización de último cierre → `data_mode=end_of_day` y
   `freshness_status=last_closed_session` aunque el MIC declare `real_time`.
10. **Circuit breaker**: solo cuentan como fallo los estados retryables
    (429/5xx), timeouts, errores de conexión y respuestas que exceden el límite
    de tamaño; los 4xx (auth/entitlement/not-found) son errores de dominio y no
    abren el circuito.
11. **Caché stale**: las entradas expiradas se conservan en una ventana de
    gracia (24 h memoria; clave sombra `{key}:stale` en Redis) para el
    fallback `allow_stale` con aviso `STALE_FALLBACK`.
12. **Búsqueda**: nunca se elige automáticamente entre instrumentos ambiguos;
    se devuelven todos con `ambiguous=true` y grupos por MIC/moneda. País desde
    el nombre de país del proveedor vía mapa estático (US + Europa + GB/CH/NO);
    no mapeado → `ZZ` con aviso.
13. **SEC EDGAR**: point-in-time por `filed <= as_of`; `is_restated` cuando un
    mismo concepto/periodo aparece en varios filings (se usa el último
    `filed <= as_of`). Mapa ticker→CIK cacheado 24 h. Allowlist de conceptos
    us-gaap por estado en `services/statements.py`. `MARKET_SEC_USER_AGENT`
    obligatorio; límite propio ≤10 req/s.
14. **Indicadores**: motor local en float. EMA sembrada con SMA; RSI/ATR con
    suavizado de Wilder; Bollinger con desviación **poblacional**;
    `realized_volatility` = desviación muestral (ddof=1) de retornos simples
    anualizada (252/52/12). Warm-up = `lookback * 1.6 + 10` días naturales; con
    datos insuficientes los valores son `null` con aviso.
15. **Fundamentals/estados históricos**: `as_of` solo se cumple vía EDGAR (US);
    para cualquier otro instrumento se rechaza con `INVALID_INPUT` — nunca se
    sirven datos actuales como históricos. Estados no-US (Twelve Data) se
    etiquetan explícitamente como no point-in-time.
16. **Consentimiento de mercado**: los benchmarks del overview son ETFs
    etiquetados `proxy_type: etf_proxy` (valores por defecto SPY/XARC y
    EXS1/XETR configurables por env).
17. **screen_stocks**: solo el universo suministrado (máx.
    `MARKET_SCREEN_MAX_UNIVERSE`); `universe_coverage` distingue evaluados de
    `missing_data`.
18. **respx/fixtures**: los fixtures JSON de tests reflejan las formas
    documentadas en `docs/data-providers.md`; las respuestas EXR se sirven como
    CSV (`format=csvdata`).

## Límites conocidos

- Las barras intradía llevan la hora local del exchange en `start_at` bajo
  tzinfo UTC (limitación de la serialización); `is_final` usa deltas de
  intervalo, suficiente para la finalidad pero los timestamps no representan
  instantes UTC reales.
- La caché es por clave canónica de parámetros; no hay invalidación proactiva.
