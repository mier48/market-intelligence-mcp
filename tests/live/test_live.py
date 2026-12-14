"""Opt-in live tests: skipped unless RUN_LIVE_TESTS=1 and keys are set."""

from __future__ import annotations

import os

import pytest

from market_intelligence.config import Settings
from market_intelligence.server import build_server

pytestmark = pytest.mark.live

RUN = os.environ.get("RUN_LIVE_TESTS") == "1" and os.environ.get("TWELVEDATA_API_KEY")


@pytest.mark.skipif(not RUN, reason="RUN_LIVE_TESTS=1 and TWELVEDATA_API_KEY required")
async def test_live_quote() -> None:
    from mcp import Client

    server, _ = build_server(Settings())
    async with Client(server) as c:
        r = await c.call_tool("market_get_quote", {"instrument_id": "US:AAPL:XNAS"})
        assert not r.is_error
        assert r.structured_content["status"] == "ok"
        assert r.structured_content["data"]["quote"]["last"] is not None
        assert r.structured_content["data"]["quote"]["instrument_id"] == "US:AAPL:XNAS"
        assert r.structured_content["sources"]
