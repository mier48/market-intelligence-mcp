"""Single wrapper used by all tools: rate limiting, metrics, error mapping."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError

from market_intelligence.infrastructure.errors import (
    AppError,
    ErrorCode,
    error_payload,
)
from market_intelligence.infrastructure.logging import request_id_var, tool_name_var
from market_intelligence.infrastructure.metrics import (
    RATE_LIMIT_HITS,
    TOOL_CALLS,
    TOOL_ERRORS,
    TOOL_LATENCY,
)
from market_intelligence.infrastructure.rate_limit import RateLimiter
from market_intelligence.models.common import ToolResponse

logger = logging.getLogger(__name__)


def current_identity() -> str:
    token = get_access_token()
    if token is None:
        return "anonymous"
    return token.subject or token.client_id or "anonymous"


def error_result(err: AppError, request_id: str) -> CallToolResult:
    payload = error_payload(err, request_id)
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
        is_error=True,
    )


async def execute_tool(
    tool_name: str,
    rate_limiter: RateLimiter,
    handler: Callable[[str], Awaitable[ToolResponse[Any]]],
) -> CallToolResult | ToolResponse[Any]:
    request_id = f"req_{uuid.uuid4().hex}"
    request_id_var.set(request_id)
    tool_name_var.set(tool_name)
    TOOL_CALLS.labels(tool=tool_name).inc()
    start = time.perf_counter()
    try:
        rate_limiter.check(current_identity())
        async with rate_limiter.semaphore:
            result = await handler(request_id)
            result.request_id = request_id
            return result
    except AppError as err:
        if err.code == ErrorCode.RATE_LIMITED:
            RATE_LIMIT_HITS.labels(tool=tool_name).inc()
        TOOL_ERRORS.labels(tool=tool_name, code=str(err.code)).inc()
        logger.info("tool_error", extra={"code": str(err.code)})
        return error_result(err, request_id)
    except ValidationError as err:
        TOOL_ERRORS.labels(tool=tool_name, code=str(ErrorCode.INVALID_INPUT)).inc()
        app_err = AppError(
            ErrorCode.INVALID_INPUT,
            "Input failed validation",
            details={
                "errors": err.errors(include_url=False, include_context=False, include_input=False)
            },
        )
        return error_result(app_err, request_id)
    except Exception:
        TOOL_ERRORS.labels(tool=tool_name, code=str(ErrorCode.INTERNAL_ERROR)).inc()
        logger.exception("tool_unhandled_error")
        return error_result(
            AppError(ErrorCode.INTERNAL_ERROR, "Internal error"),
            request_id,
        )
    finally:
        TOOL_LATENCY.labels(tool=tool_name).observe(time.perf_counter() - start)
