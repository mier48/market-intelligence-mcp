"""MCPServer subclass mapping argument-validation failures to our payload.

The SDK converts ``ToolError`` raised for invalid tool arguments into a bare
``is_error=True`` result inside ``_handle_call_tool`` — too late for a
``ServerMiddleware`` to recover the ``ValidationError`` (it would only see the
already-flattened result). ``MCPServer.call_tool`` documents that it raises
``ToolError`` with the ``ValidationError`` as ``__cause__``, so catching it in
an override is the clean seam: we emit the stable ``INVALID_INPUT`` payload
with field names only — rejected values are never echoed back.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError


def _invalid_input_result(cause: ValidationError) -> CallToolResult:
    fields = sorted({".".join(str(part) for part in e["loc"]) for e in cause.errors()})
    payload = {
        "code": "INVALID_INPUT",
        "message": "Tool arguments failed validation",
        "retryable": False,
        "request_id": f"req_{uuid.uuid4().hex}",
        "details": {"fields": fields},
    }
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
        is_error=True,
    )


class StructuredErrorMCPServer(MCPServer[None]):
    """MCPServer whose tools/call maps arg-validation ToolErrors to our error shape."""

    async def call_tool(  # type: ignore[override]
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[None, Any] | None = None,
    ) -> CallToolResult:
        try:
            return await super().call_tool(name, arguments, context)  # type: ignore[return-value]
        except ToolError as exc:
            if isinstance(exc.__cause__, ValidationError):
                return _invalid_input_result(exc.__cause__)
            raise
