"""ECB Data Portal adapter (FX reference rates only).

Docs: https://data.ecb.europa.eu/help/api/overview and
https://data.ecb.europa.eu/help/api/data-examples
Endpoint used:
``GET https://data-api.ecb.europa.eu/service/data/EXR/D.{CCY}.EUR.SP00.A?format=csvdata``

EXR daily reference rates are units of the foreign currency per 1 EUR,
published ~16:00 CET each TARGET business day. They are labeled
``price_type: reference_rate`` / ``data_mode: end_of_day`` — explicitly NOT
executable quotes. Non-EUR crosses are computed via EUR triangulation:
rate(base->quote) = EXR[quote] / EXR[base].
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.http import ProviderHttp
from market_intelligence.models.common import SourceRef, sanitize_url
from market_intelligence.providers.base import (
    FxRate,
    MarketDataProvider,
    ProviderCapabilities,
    ProviderResult,
)

LOOKBACK = timedelta(days=10)


class EcbProvider(MarketDataProvider):
    name = "ecb"
    capabilities = ProviderCapabilities(fx_historical=True)

    def __init__(self, http: ProviderHttp) -> None:
        self._http = http

    async def _eur_rate(self, currency: str, at: date) -> tuple[Decimal, date, str]:
        """Latest EXR rate for ``currency`` on or before ``at``.

        EXR[currency] = units of ``currency`` per 1 EUR.
        """
        response = await self._http.get(
            f"/service/data/EXR/D.{currency}.EUR.SP00.A",
            params={
                "startPeriod": (at - LOOKBACK).isoformat(),
                "endPeriod": at.isoformat(),
                "format": "csvdata",
            },
        )
        url = sanitize_url(str(response.request.url))
        points: list[tuple[date, Decimal]] = []
        for row in csv.DictReader(io.StringIO(response.text)):
            period = row.get("TIME_PERIOD")
            value = row.get("OBS_VALUE")
            if not period or not value:
                continue
            day = date.fromisoformat(period)
            if day <= at:  # defensive: ignore rows beyond the requested date
                points.append((day, Decimal(value)))
        if not points:
            raise AppError(ErrorCode.NOT_FOUND, f"ECB: no EXR rate for {currency} up to {at}")
        day, rate = max(points)
        return rate, day, url

    async def get_fx_series(
        self, currency: str, start: date, end: date
    ) -> tuple[dict[date, Decimal], str]:
        """Full EXR daily series for ``currency`` over [start, end]."""
        response = await self._http.get(
            f"/service/data/EXR/D.{currency}.EUR.SP00.A",
            params={
                "startPeriod": start.isoformat(),
                "endPeriod": end.isoformat(),
                "format": "csvdata",
            },
        )
        url = sanitize_url(str(response.request.url))
        series: dict[date, Decimal] = {}
        for row in csv.DictReader(io.StringIO(response.text)):
            period = row.get("TIME_PERIOD")
            value = row.get("OBS_VALUE")
            if not period or not value:
                continue
            day = date.fromisoformat(period)
            if start <= day <= end:
                series[day] = Decimal(value)
        return series, url

    async def get_fx_historical(self, base: str, quote: str, at: date) -> ProviderResult[FxRate]:
        warnings: list[str] = []
        if base == "EUR":
            rate, day, url = await self._eur_rate(quote, at)
        elif quote == "EUR":
            rate_b, day, url = await self._eur_rate(base, at)
            rate = Decimal(1) / rate_b
        else:
            rate_b, day_b, url_b = await self._eur_rate(base, at)
            rate_q, day_q, _ = await self._eur_rate(quote, at)
            rate = rate_q / rate_b
            day = min(day_b, day_q)
            url = url_b
            warnings.append("Non-EUR cross computed via EUR triangulation")
        if day < at:
            warnings.append(f"Requested FX rate at {at}; ECB published rate used is for {day}")
        return ProviderResult(
            FxRate(
                base=base,
                quote=quote,
                rate=rate,
                at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
            ),
            SourceRef(provider=self.name, source_url=url),
            warnings,
        )
