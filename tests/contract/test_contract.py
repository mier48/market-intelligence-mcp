"""Contract tests: tool names/annotations, outputSchema, error payload shape,
strict JSON serialization of results."""

from __future__ import annotations

import json

import httpx
import respx

from tests.conftest import SessionClient, load_fixture

EXPECTED_TOOLS = {
    "market_search_assets",
    "market_get_data_coverage",
    "market_get_quote",
    "market_get_quotes",
    "market_get_historical_prices",
    "market_get_fx_rate",
    "market_get_technical_indicators",
    "market_get_market_overview",
    "market_get_fundamentals",
    "market_get_financial_statements",
    "market_get_corporate_actions",
    "market_get_dividends",
    "market_get_earnings_calendar",
    "market_get_analyst_estimates",
    "market_screen_stocks",
    "market_compare_assets",
}


async def test_all_tools_registered_with_annotations(client: SessionClient) -> None:
    tools = await client.list_tools()
    names = {t.name for t in tools.tools}
    assert names == EXPECTED_TOOLS
    for t in tools.tools:
        assert t.name.startswith("market_")
        a = t.annotations
        assert a is not None
        assert a.read_only_hint is True
        assert a.destructive_hint is False
        assert a.idempotent_hint is True
        assert a.open_world_hint is True  # external providers
        assert t.output_schema  # outputSchema present
        assert t.input_schema.get("type") == "object"


async def test_error_payload_shape(client: SessionClient) -> None:
    r = await client.call_tool("market_get_quote", {"instrument_id": "not-an-id"})
    assert r.is_error
    err = r.structured_content
    for key in ("code", "message", "retryable", "request_id"):
        assert key in err
    assert err["code"] == "INVALID_INPUT"
    assert err["retryable"] is False
    # strict JSON: no NaN/Inf tolerated
    json.dumps(err, allow_nan=False)


async def test_schema_violation_is_invalid_input(client: SessionClient) -> None:
    """SDK argument-validation failures are rewritten by StructuredErrorMCPServer
    into the INVALID_INPUT payload (field names only, no values)."""
    r = await client.call_tool("market_get_historical_prices", {"instrument_id": 123})
    assert r.is_error
    err = r.structured_content
    assert err["code"] == "INVALID_INPUT"
    assert "fields" in err["details"]
    assert "123" not in json.dumps({k: v for k, v in err.items() if k != "request_id"})


async def test_success_envelope_strict_json(
    client: SessionClient, respx_router: respx.MockRouter
) -> None:
    respx_router.get("https://api.twelvedata.com/quote").mock(
        return_value=httpx.Response(200, json=load_fixture("td_quote.json"))
    )
    r = await client.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
    assert not r.is_error
    env = r.structured_content
    assert env["schema_version"] == "1.0"
    assert env["status"] == "ok"
    assert env["request_id"].startswith("req_")
    assert "retrieved_at" in env and "sources" in env
    json.dumps(env, allow_nan=False)
