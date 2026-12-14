"""Integration: full MCP in-process Client calls with respx-mocked providers
(fixture shapes match the official API docs)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from pydantic import SecretStr

from market_intelligence.config import Settings
from tests.conftest import SessionClient, load_fixture, load_text

TD = "https://api.twelvedata.com"
FH = "https://finnhub.io/api/v1"
SEC_WWW = "https://www.sec.gov"
SEC_DATA = "https://data.sec.gov"
ECB = "https://data-api.ecb.europa.eu"


@pytest.mark.parametrize("backend", ["memory", "redis"])
async def test_search_cache_roundtrip(
    settings: Settings,
    respx_router: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
) -> None:
    from market_intelligence.server import build_server

    store: dict[str, str] = {}

    async def set_value(key: str, value: str, *, ex: int) -> None:
        store[key] = value

    async def get_value(key: str) -> str | None:
        return store.get(key)

    monkeypatch.setattr(
        "redis.asyncio.from_url",
        lambda *args, **kwargs: SimpleNamespace(set=set_value, get=get_value, aclose=AsyncMock()),
    )
    settings = settings.model_copy(
        update={
            "market_cache_enabled": True,
            "market_redis_url": SecretStr("redis://localhost:6379" if backend == "redis" else ""),
        }
    )
    server, _ = build_server(settings)
    client = SessionClient(server)
    route = respx_router.get(f"{TD}/symbol_search").mock(
        return_value=httpx.Response(200, json=load_fixture("td_symbol_search.json"))
    )
    first = await client.call_tool("market_search_assets", {"query": "AA", "limit": 1})
    assert not first.is_error
    cursor = first.structured_content["pagination"]["next_cursor"]
    assert cursor
    second = await client.call_tool(
        "market_search_assets", {"query": "AA", "limit": 1, "cursor": cursor}
    )
    assert not second.is_error
    assert second.structured_content["data"]["instruments"]
    assert second.structured_content["sources"] == first.structured_content["sources"]
    filtered = await client.call_tool(
        "market_search_assets", {"query": "AA", "exchange_mic": "XNAS"}
    )
    assert not filtered.is_error
    assert filtered.structured_content["data"]["ambiguous_count"] == 0
    assert route.call_count == 1


async def test_quotes_all_unavailable_is_partial() -> None:
    from market_intelligence.server import build_server

    server, _ = build_server(
        Settings(twelvedata_api_key=SecretStr(""), finnhub_api_key=SecretStr(""))
    )
    r = await SessionClient(server).call_tool(
        "market_get_quotes", {"instrument_ids": ["US:AAPL:XNAS"]}
    )
    assert not r.is_error
    assert r.structured_content["status"] == "partial"
    assert r.structured_content["data"]["quotes"] == []
    assert r.structured_content["data"]["errors"][0]["code"] == "DATA_NOT_ENTITLED"


async def test_overview_unavailable_is_partial() -> None:
    from market_intelligence.server import build_server

    server, _ = build_server(
        Settings(twelvedata_api_key=SecretStr(""), finnhub_api_key=SecretStr(""))
    )
    r = await SessionClient(server).call_tool("market_get_market_overview", {"region": "us"})
    assert not r.is_error
    assert r.structured_content["status"] == "partial"
    assert r.structured_content["data"]["benchmark_errors"]


async def test_search_ambiguous(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/symbol_search").mock(
        return_value=httpx.Response(200, json=load_fixture("td_symbol_search.json"))
    )
    r = await client.call_tool("market_search_assets", {"query": "AA"})
    assert not r.is_error
    data = r.structured_content["data"]
    assert len(data["instruments"]) == 3
    aa = [i for i in data["instruments"] if i["symbol"] == "AA"]
    assert all(i["ambiguous"] for i in aa)
    assert data["ambiguous_count"] == 2
    assert "XETR" in data["ambiguity_groups"]
    aapl = next(i for i in data["instruments"] if i["symbol"] == "AAPL")
    assert aapl["instrument_id"] == "US:AAPL:XNAS"


async def test_get_quote(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/quote").mock(
        return_value=httpx.Response(200, json=load_fixture("td_quote.json"))
    )
    r = await client.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
    q = r.structured_content["data"]["quote"]
    assert q["last"] == "281.23" and q["currency"] == "USD"
    assert q["data_mode"] == "real_time" and q["freshness_status"] == "fresh"
    assert q["provider"] == "twelvedata"
    # apikey must never appear in the source url
    assert "td-key" not in (r.structured_content["sources"][0]["source_url"] or "")


async def test_quote_require_real_time_rejected(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{TD}/quote").mock(
        return_value=httpx.Response(200, json=load_fixture("td_quote.json"))
    )
    # XETR is declared delayed:900 -> require_real_time must fail
    r = await client.call_tool(
        "market_get_quote", {"instrument_id": "DE:SAP:XETR", "require_real_time": True}
    )
    assert r.is_error
    assert r.structured_content["code"] == "DATA_NOT_ENTITLED"


async def test_get_quotes_partial(client: SessionClient, respx_router: respx.MockRouter) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "AAPL" in str(request.url):
            return httpx.Response(200, json=load_fixture("td_quote.json"))
        return httpx.Response(
            200, json={"status": "error", "code": 404, "message": "symbol not found"}
        )

    respx_router.get(f"{TD}/quote").mock(side_effect=handler)
    r = await client.call_tool(
        "market_get_quotes",
        {"instrument_ids": ["US:AAPL:XNAS", "US:NOPE:XNAS"]},
    )
    data = r.structured_content["data"]
    assert len(data["quotes"]) == 1
    assert data["errors"][0]["instrument_id"] == "US:NOPE:XNAS"
    assert data["errors"][0]["code"] == "NOT_FOUND"
    assert r.structured_content["status"] == "partial"


async def test_td_200_error_mapping(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/quote").mock(
        return_value=httpx.Response(
            200, json={"status": "error", "code": 429, "message": "run out of API credits"}
        )
    )
    respx_router.get(f"{FH}/quote").mock(return_value=httpx.Response(429))
    r = await client.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
    assert r.is_error
    assert r.structured_content["code"] == "RATE_LIMITED"
    assert r.structured_content["retryable"] is True


async def test_finnhub_fallback_on_upstream_failure(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{TD}/quote").mock(return_value=httpx.Response(500))
    respx_router.get(f"{FH}/quote").mock(
        return_value=httpx.Response(200, json=load_fixture("fh_quote.json"))
    )
    r = await client.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
    q = r.structured_content["data"]["quote"]
    assert q["provider"] == "finnhub" and q["last"] == "281.5"


async def test_historical_prices(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/time_series").mock(
        return_value=httpx.Response(200, json=load_fixture("td_time_series.json"))
    )
    r = await client.call_tool(
        "market_get_historical_prices",
        {
            "instrument_id": "US:AAPL:XNAS",
            "start": "2026-11-25",
            "end": "2026-11-30",
            "interval": "1d",
        },
    )
    data = r.structured_content["data"]
    assert len(data["bars"]) == 3
    assert data["bars"][0]["close"] == "271.0"
    assert data["possible_gaps"] == ["2026-11-26"]  # missing weekday
    assert data["possible_gaps_note"]
    assert data["adjustment"] == "split_adjusted"


async def test_fx_current_and_historical(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{TD}/exchange_rate").mock(
        return_value=httpx.Response(200, json=load_fixture("td_exchange_rate.json"))
    )
    respx_router.get(f"{ECB}/service/data/EXR/D.USD.EUR.SP00.A").mock(
        return_value=httpx.Response(200, text=load_text("ecb_exr_usd.csv"))
    )
    respx_router.get(f"{ECB}/service/data/EXR/D.GBP.EUR.SP00.A").mock(
        return_value=httpx.Response(200, text=load_text("ecb_exr_gbp.csv"))
    )
    r = await client.call_tool("market_get_fx_rate", {"base": "EUR", "quote": "USD"})
    d = r.structured_content["data"]
    assert d["provider"] == "twelvedata" and d["price_type"] == "last_trade"

    r = await client.call_tool(
        "market_get_fx_rate", {"base": "USD", "quote": "EUR", "at": "2026-11-27"}
    )
    d = r.structured_content["data"]
    assert d["provider"] == "ecb" and d["price_type"] == "reference_rate"
    assert d["data_mode"] == "end_of_day"
    # USD->EUR = 1 / 1.1600
    assert abs(float(d["rate"]) - 1 / 1.16) < 1e-9

    # non-EUR cross via triangulation
    r = await client.call_tool(
        "market_get_fx_rate", {"base": "USD", "quote": "GBP", "at": "2026-12-01"}
    )
    d = r.structured_content["data"]
    assert abs(float(d["rate"]) - 0.856 / 1.161) < 1e-9
    assert any("triangulation" in w["message"] for w in r.structured_content["warnings"])


async def test_fx_historical_uses_prior_day_with_warning(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{ECB}/service/data/EXR/D.USD.EUR.SP00.A").mock(
        return_value=httpx.Response(200, text=load_text("ecb_exr_usd.csv"))
    )
    # 2026-11-30 is in the lookback window; latest published before/at it is 11-28
    r = await client.call_tool(
        "market_get_fx_rate", {"base": "EUR", "quote": "USD", "at": "2026-11-30"}
    )
    d = r.structured_content["data"]
    assert d["at"].startswith("2026-11-28")
    assert any(
        "11-28" in w["message"] or "2026-11-28" in w["message"]
        for w in r.structured_content["warnings"]
    )


async def test_technical_indicators(client: SessionClient, respx_router: respx.MockRouter) -> None:
    # build a longer series fixture
    values = [
        {
            "datetime": f"2026-{(d // 28) + 10:02d}-{(d % 28) + 1:02d} 00:00:00",
            "open": str(100 + d),
            "high": str(101 + d),
            "low": str(99 + d),
            "close": str(100 + d),
            "volume": "100",
        }
        for d in range(60)
    ]
    respx_router.get(f"{TD}/time_series").mock(
        return_value=httpx.Response(
            200,
            json={
                "meta": {
                    "symbol": "AAPL",
                    "interval": "1day",
                    "currency": "USD",
                    "exchange_timezone": "America/New_York",
                    "mic_code": "XNAS",
                },
                "values": values,
                "status": "ok",
            },
        )
    )
    r = await client.call_tool(
        "market_get_technical_indicators",
        {
            "instrument_id": "US:AAPL:XNAS",
            "start": "2026-12-01",
            "end": "2026-12-28",
            "interval": "1d",
            "indicators": [{"type": "sma", "period": 3}, {"type": "rsi", "period": 14}],
        },
    )
    data = r.structured_content["data"]
    assert len(data["indicators"]) == 2
    sma = data["indicators"][0]
    assert sma["name"] == "sma"
    # monotonic +1 closes: SMA(3) = close-1
    first = sma["points"][0]
    assert first["values"]["sma"] is not None
    rsi = data["indicators"][1]
    assert all(p["values"]["rsi"] == 100.0 for p in rsi["points"] if p["values"]["rsi"] is not None)


async def test_market_overview(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/quote").mock(
        return_value=httpx.Response(200, json=load_fixture("td_quote.json"))
    )
    respx_router.get(f"{TD}/market_state").mock(
        return_value=httpx.Response(200, json=load_fixture("td_market_state.json"))
    )
    r = await client.call_tool("market_get_market_overview", {"region": "us"})
    data = r.structured_content["data"]
    assert data["benchmarks"][0]["proxy_type"] == "etf_proxy"
    assert data["benchmarks"][0]["instrument_id"] == "US:SPY:XARC"
    assert len(data["market_states"]) == 2


async def test_fundamentals(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/statistics").mock(
        return_value=httpx.Response(200, json=load_fixture("td_statistics.json"))
    )
    r = await client.call_tool("market_get_fundamentals", {"instrument_id": "US:AAPL:XNAS"})
    d = r.structured_content["data"]
    assert d["market_cap"] == "4400000000000" and d["pe_trailing"] == 33.5
    assert d["point_in_time"] is False


async def test_fundamentals_as_of_rejected(client: SessionClient) -> None:
    r = await client.call_tool(
        "market_get_fundamentals",
        {"instrument_id": "US:AAPL:XNAS", "as_of": "2020-01-01"},
    )
    assert r.is_error
    assert r.structured_content["code"] == "INVALID_INPUT"


async def test_statements_edgar_point_in_time(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{SEC_WWW}/files/company_tickers.json").mock(
        return_value=httpx.Response(200, json=load_fixture("edgar_tickers.json"))
    )
    respx_router.get(f"{SEC_DATA}/api/xbrl/companyfacts/CIK0000320193.json").mock(
        return_value=httpx.Response(200, json=load_fixture("edgar_companyfacts.json"))
    )
    r = await client.call_tool(
        "market_get_financial_statements",
        {
            "instrument_id": "US:AAPL:XNAS",
            "statement_type": "income",
            "frequency": "annual",
            "as_of": "2025-11-01",
        },
    )
    d = r.structured_content["data"]
    assert d["point_in_time"] is True
    rev = [f for f in d["facts"] if f["metric"] == "revenue"]
    # as_of=2025-11-01 excludes the 2025-11-15 restated filing -> acc-1 value
    fy25 = [f for f in rev if f["period_end"] == "2025-09-30"]
    assert fy25 and fy25[0]["value"] == "400000000000"
    assert fy25[0]["is_restated"] is False


async def test_statements_edgar_restated_flag(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{SEC_WWW}/files/company_tickers.json").mock(
        return_value=httpx.Response(200, json=load_fixture("edgar_tickers.json"))
    )
    respx_router.get(f"{SEC_DATA}/api/xbrl/companyfacts/CIK0000320193.json").mock(
        return_value=httpx.Response(200, json=load_fixture("edgar_companyfacts.json"))
    )
    r = await client.call_tool(
        "market_get_financial_statements",
        {
            "instrument_id": "US:AAPL:XNAS",
            "statement_type": "income",
            "frequency": "annual",
            "as_of": "2025-12-01",
        },
    )
    d = r.structured_content["data"]
    fy25 = [f for f in d["facts"] if f["metric"] == "revenue" and f["period_end"] == "2025-09-30"]
    # latest filed <= as_of is the 10-K/A restated value
    assert fy25[0]["value"] == "401000000000"
    assert fy25[0]["is_restated"] is True


async def test_statements_non_us_via_twelvedata(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{TD}/income_statement").mock(
        return_value=httpx.Response(200, json=load_fixture("td_income_statement.json"))
    )
    r = await client.call_tool(
        "market_get_financial_statements",
        {"instrument_id": "DE:SAP:XETR", "statement_type": "income", "frequency": "annual"},
    )
    d = r.structured_content["data"]
    assert d["point_in_time"] is False
    sales = [f for f in d["facts"] if f["metric"] == "sales"]
    assert sales[0]["value"] == "34000000000"
    assert any("point-in-time" in w["message"] for w in r.structured_content["warnings"])


async def test_corporate_actions_and_dividends(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{TD}/dividends").mock(
        return_value=httpx.Response(200, json=load_fixture("td_dividends.json"))
    )
    respx_router.get(f"{TD}/splits").mock(
        return_value=httpx.Response(200, json=load_fixture("td_splits.json"))
    )
    r = await client.call_tool(
        "market_get_corporate_actions",
        {"instrument_id": "US:AAPL:XNAS", "start": "2020-01-01", "end": "2026-12-31"},
    )
    acts = r.structured_content["data"]["actions"]
    types = {a["action_type"] for a in acts}
    assert types == {"dividend", "split"}
    assert acts[0]["ex_date"] == "2020-08-31"

    r = await client.call_tool(
        "market_get_dividends",
        {"instrument_id": "US:AAPL:XNAS", "start": "2026-01-01", "end": "2026-12-31"},
    )
    d = r.structured_content["data"]
    assert len(d["dividends"]) == 4
    assert d["observed_frequency"] == "quarterly"
    assert d["currency"] == "USD"


async def test_earnings_calendar(client: SessionClient, respx_router: respx.MockRouter) -> None:
    # finnhub is first in router order for earnings_calendar
    respx_router.get(f"{FH}/calendar/earnings").mock(
        return_value=httpx.Response(200, json=load_fixture("fh_earnings.json"))
    )
    r = await client.call_tool(
        "market_get_earnings_calendar",
        {"start": "2026-12-01", "end": "2026-12-31", "instrument_ids": ["US:AAPL:XNAS"]},
    )
    events = r.structured_content["data"]["events"]
    assert len(events) == 1 and events[0]["symbol"] == "AAPL"
    assert events[0]["eps_estimate"] == 1.5


async def test_analyst_estimates(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{FH}/stock/recommendation").mock(
        return_value=httpx.Response(200, json=load_fixture("fh_recommendation.json"))
    )
    r = await client.call_tool("market_get_analyst_estimates", {"instrument_id": "US:AAPL:XNAS"})
    periods = r.structured_content["data"]["periods"]
    assert periods[0]["sample_size"] == 39
    assert periods[0]["strong_buy"] == 10
    # historical as_of filters periods
    r = await client.call_tool(
        "market_get_analyst_estimates",
        {"instrument_id": "US:AAPL:XNAS", "as_of": "2026-11-15"},
    )
    periods = r.structured_content["data"]["periods"]
    assert all(p["period"] <= "2026-11-15" for p in periods)


async def test_screen_stocks(client: SessionClient, respx_router: respx.MockRouter) -> None:
    def quote_handler(request: httpx.Request) -> httpx.Response:
        if "NOPE" in str(request.url):
            return httpx.Response(
                200, json={"status": "error", "code": 404, "message": "symbol not found"}
            )
        return httpx.Response(200, json=load_fixture("td_quote.json"))

    respx_router.get(f"{TD}/quote").mock(side_effect=quote_handler)
    respx_router.get(f"{FH}/quote").mock(return_value=httpx.Response(500))
    respx_router.get(f"{TD}/statistics").mock(
        return_value=httpx.Response(200, json=load_fixture("td_statistics.json"))
    )
    r = await client.call_tool(
        "market_screen_stocks",
        {
            "universe": ["US:AAPL:XNAS", "US:NOPE:XNAS"],
            "filters": [{"field": "pe_ratio", "op": "lt", "value": 40}],
        },
    )
    d = r.structured_content["data"]
    assert d["universe_coverage"]["requested"] == 2
    assert len(d["matches"]) == 1
    assert d["matches"][0]["instrument_id"] == "US:AAPL:XNAS"
    assert "US:NOPE:XNAS" in d["universe_coverage"]["missing_data"]


async def test_screen_rejects_bad_field(client: SessionClient) -> None:
    r = await client.call_tool(
        "market_screen_stocks",
        {"universe": ["US:AAPL:XNAS"], "filters": [{"field": "password", "op": "eq", "value": 1}]},
    )
    assert r.is_error and r.structured_content["code"] == "INVALID_INPUT"


async def test_compare_assets(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/time_series").mock(
        return_value=httpx.Response(200, json=load_fixture("td_time_series.json"))
    )
    respx_router.get(f"{ECB}/service/data/EXR/D.USD.EUR.SP00.A").mock(
        return_value=httpx.Response(200, text=load_text("ecb_exr_usd.csv"))
    )
    r = await client.call_tool(
        "market_compare_assets",
        {
            "instrument_ids": ["US:AAPL:XNAS", "US:MSFT:XNAS"],
            "start": "2026-11-25",
            "end": "2026-11-27",
            "base_currency": "EUR",
        },
    )
    d = r.structured_content["data"]
    assert d["common_dates"] == 3
    aapl = next(a for a in d["assets"] if a["instrument_id"] == "US:AAPL:XNAS")
    # 271 -> 275 over 2 steps: (1+0.00738)(1+0.00733)-1 ~ 0.01476, fx stable
    assert aapl["total_return"] is not None
    assert 0.01 < aapl["total_return"] < 0.02
    assert aapl["max_drawdown"] == 0.0


async def test_coverage(client: SessionClient, respx_router: respx.MockRouter) -> None:
    respx_router.get(f"{TD}/earliest_timestamp").mock(
        return_value=httpx.Response(200, json=load_fixture("td_earliest_timestamp.json"))
    )
    r = await client.call_tool("market_get_data_coverage", {"instrument_ids": ["US:AAPL:XNAS"]})
    cov = r.structured_content["data"]["coverage"][0]
    assert cov["provider"] == "twelvedata"
    assert cov["data_mode"] == "real_time"
    assert cov["history_start"] == "1980-12-12"
    assert "quote" in cov["capabilities"]


async def test_stale_fallback_requires_allow_stale(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get(f"{TD}/quote").mock(
        return_value=httpx.Response(200, json=load_fixture("td_quote.json"))
    )
    # first call succeeds (but cache disabled -> nothing cached)
    await client.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
    respx_router.get(f"{TD}/quote").mock(return_value=httpx.Response(500))
    respx_router.get(f"{FH}/quote").mock(return_value=httpx.Response(500))
    r = await client.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
    assert r.is_error and r.structured_content["code"] == "UPSTREAM_UNAVAILABLE"


async def test_stale_fallback_allowed_with_cache(settings, respx_router: respx.MockRouter) -> None:
    from market_intelligence.server import build_server

    settings = settings.model_copy(update={"market_cache_enabled": True})
    server, _ = build_server(settings)
    cached_client = SessionClient(server)

    respx_router.get(f"{TD}/quote").mock(
        return_value=httpx.Response(200, json=load_fixture("td_quote.json"))
    )
    await cached_client.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
    respx_router.get(f"{TD}/quote").mock(return_value=httpx.Response(500))
    respx_router.get(f"{FH}/quote").mock(return_value=httpx.Response(500))
    r = await cached_client.call_tool(
        "market_get_quote", {"instrument_id": "US:AAPL:XNAS", "allow_stale": True}
    )
    assert not r.is_error
    q = r.structured_content["data"]["quote"]
    assert q["freshness_status"] == "stale" and q["last"] == "281.23"
    assert any("STALE_FALLBACK" in w["message"] for w in r.structured_content["warnings"])
