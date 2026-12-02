"""Prometheus metrics for tool execution and upstream providers."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

TOOL_LATENCY = Histogram(
    "market_tool_latency_seconds",
    "Tool execution latency",
    ["tool"],
)
TOOL_ERRORS = Counter(
    "market_tool_errors_total",
    "Tool errors by stable code",
    ["tool", "code"],
)
TOOL_CALLS = Counter(
    "market_tool_calls_total",
    "Tool calls",
    ["tool"],
)
RATE_LIMIT_HITS = Counter(
    "market_rate_limited_total",
    "Rejected calls due to rate limiting",
    ["tool"],
)
PROVIDER_REQUESTS = Counter(
    "market_provider_requests_total",
    "Upstream provider HTTP requests",
    ["provider", "outcome"],  # outcome: ok | error | retried | circuit_open
)
PROVIDER_LATENCY = Histogram(
    "market_provider_latency_seconds",
    "Upstream provider request latency",
    ["provider"],
)
PROVIDER_QUOTA = Gauge(
    "market_provider_quota_remaining",
    "Remaining provider quota/credits when exposed via headers",
    ["provider"],
)
CACHE_EVENTS = Counter(
    "market_cache_events_total",
    "Cache hit/miss events",
    ["event"],  # hit | miss | stale_fallback
)
