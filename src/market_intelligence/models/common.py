"""Shared response envelope and common scalar types."""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, TypeVar

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
)

Money = Annotated[
    Decimal,
    PlainSerializer(lambda v: format(v, "f"), return_type=str, when_used="json"),
]


def _money(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise TypeError("boolean is not a valid amount")
    return Decimal(str(value))


MoneyInput = Annotated[
    Decimal,
    BeforeValidator(_money),
    PlainSerializer(lambda v: format(v, "f"), return_type=str, when_used="json"),
]


class StrictModel(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")


class SourceRef(StrictModel):
    provider: str
    source_url: str | None = None
    as_of: datetime | None = None
    published_at: datetime | None = None


class WarningItem(StrictModel):
    code: str
    message: str


class Pagination(StrictModel):
    next_cursor: str | None = None
    limit: int
    returned: int
    has_more: bool
    total: int | None = None


class Methodology(StrictModel):
    version: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)


DataT = TypeVar("DataT")


class ToolResponse[DataT](StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    status: Literal["ok", "partial"] = "ok"
    request_id: str = Field(default_factory=lambda: f"req_{uuid.uuid4().hex}")
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: DataT
    sources: list[SourceRef] = Field(default_factory=list)
    warnings: list[WarningItem] = Field(default_factory=list)
    pagination: Pagination | None = None


def make_cursor(offset: int, fingerprint_params: dict[str, Any]) -> str:
    canonical = json.dumps(fingerprint_params, sort_keys=True, default=str)
    fp = hashlib.sha256(canonical.encode()).hexdigest()[:16]
    payload = json.dumps({"offset": offset, "fp": fp})
    return base64.urlsafe_b64encode(payload.encode()).decode()


def parse_cursor(cursor: str, fingerprint_params: dict[str, Any]) -> int:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        offset = int(payload["offset"])
        fp = str(payload["fp"])
    except Exception as exc:
        from market_intelligence.infrastructure.errors import AppError, ErrorCode

        raise AppError(ErrorCode.INVALID_INPUT, "Malformed pagination cursor") from exc
    canonical = json.dumps(fingerprint_params, sort_keys=True, default=str)
    expected = hashlib.sha256(canonical.encode()).hexdigest()[:16]
    if fp != expected:
        from market_intelligence.infrastructure.errors import AppError, ErrorCode

        raise AppError(
            ErrorCode.INVALID_INPUT,
            "Cursor does not match the current query parameters",
        )
    return offset


SENSITIVE_QUERY_PARAMS = ("token", "apikey", "api_key", "api-key", "key", "signature")


def sanitize_url(url: str) -> str:
    """Return a display-safe URL with credential query parameters stripped."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in SENSITIVE_QUERY_PARAMS
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
