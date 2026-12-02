"""Stable tool error codes and the AppError domain exception."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    NOT_FOUND = "NOT_FOUND"
    AMBIGUOUS_INSTRUMENT = "AMBIGUOUS_INSTRUMENT"
    DATA_NOT_ENTITLED = "DATA_NOT_ENTITLED"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    STALE_DATA = "STALE_DATA"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    COMPUTATION_LIMIT = "COMPUTATION_LIMIT"
    INFEASIBLE_CONSTRAINTS = "INFEASIBLE_CONSTRAINTS"
    UNAUTHORIZED = "UNAUTHORIZED"
    # Addition to the spec's code list: unexpected internal failures are
    # reported under a dedicated code instead of masquerading as
    # COMPUTATION_LIMIT (documented in docs/decisions.md).
    INTERNAL_ERROR = "INTERNAL_ERROR"


class AppError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details


def error_payload(err: AppError, request_id: str) -> dict[str, Any]:
    return {
        "code": str(err.code),
        "message": err.message,
        "retryable": err.retryable,
        "request_id": request_id,
        "details": err.details,
    }
