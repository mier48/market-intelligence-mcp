"""SEC EDGAR adapter (US financial statements, point-in-time capable).

Docs: https://www.sec.gov/search-filings/edgar-application-programming-interfaces
Endpoints used:
- https://www.sec.gov/files/company_tickers.json (ticker -> CIK, cached 24h)
- https://data.sec.gov/api/xbrl/companyfacts/CIK{10d}.json

SEC fair-access policy requires a ``User-Agent`` with contact info
(MARKET_SEC_USER_AGENT) and <= 10 req/s. Point-in-time: with ``as_of`` only
facts whose ``filed`` <= as_of are returned; when the same metric+period has
several filings the latest filed <= as_of wins and is flagged ``is_restated``.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from market_intelligence.config import Settings
from market_intelligence.infrastructure.cache import Cache
from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.http import ProviderHttp
from market_intelligence.models.common import SourceRef, sanitize_url
from market_intelligence.models.domain import FinancialFact, parse_instrument_id
from market_intelligence.providers.base import (
    MarketDataProvider,
    ProviderCapabilities,
    ProviderResult,
)

WWW_HOST = "www.sec.gov"
DATA_HOST = "data.sec.gov"

# us-gaap concept allowlist per statement type (metric label -> XBRL concept).
STATEMENT_CONCEPTS: dict[str, dict[str, str]] = {
    "income": {
        "revenue": "RevenueFromContractWithCustomerExcludingAssessedTax",
        "revenue_alt": "Revenues",
        "cost_of_revenue": "CostOfGoodsAndServicesSold",
        "gross_profit": "GrossProfit",
        "operating_income": "OperatingIncomeLoss",
        "net_income": "NetIncomeLoss",
        "eps_diluted": "EarningsPerShareDiluted",
        "rd_expense": "ResearchAndDevelopmentExpense",
        "income_tax": "IncomeTaxExpenseBenefit",
    },
    "balance": {
        "total_assets": "Assets",
        "total_liabilities": "Liabilities",
        "stockholders_equity": "StockholdersEquity",
        "current_assets": "AssetsCurrent",
        "current_liabilities": "LiabilitiesCurrent",
        "cash_and_equivalents": "CashAndCashEquivalentsAtCarryingValue",
        "long_term_debt": "LongTermDebtNoncurrent",
        "short_term_borrowings": "ShortTermBorrowings",
    },
    "cash_flow": {
        "operating_cash_flow": "NetCashProvidedByUsedInOperatingActivities",
        "investing_cash_flow": "NetCashProvidedByUsedInInvestingActivities",
        "financing_cash_flow": "NetCashProvidedByUsedInFinancingActivities",
        "capex": "PaymentsToAcquirePropertyPlantAndEquipment",
        "depreciation_amortization": "DepreciationDepletionAndAmortization",
        "dividends_paid": "PaymentsOfDividendsCommonStock",
    },
}


class SecEdgarProvider(MarketDataProvider):
    name = "sec_edgar"
    capabilities = ProviderCapabilities(
        statements=True,
        statements_point_in_time=True,
    )

    def __init__(
        self, www_http: ProviderHttp, data_http: ProviderHttp, settings: Settings, cache: Cache
    ) -> None:
        if not settings.market_sec_user_agent:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                "MARKET_SEC_USER_AGENT with contact info is required for SEC EDGAR",
            )
        self._www = www_http
        self._data = data_http
        self._ua = settings.market_sec_user_agent
        self._cache = cache
        self._cik_ttl = settings.market_ttl_cik_map_seconds

    async def _cik_for_ticker(self, ticker: str) -> int:
        cache_key = "edgar:ticker_cik_map"
        mapping = await self._cache.get(cache_key)
        if mapping is None:
            response = await self._www.get(
                "/files/company_tickers.json",
                headers={"User-Agent": self._ua},
            )
            raw = response.json()
            mapping = {str(v["ticker"]).upper(): int(v["cik_str"]) for v in raw.values()}
            await self._cache.set(cache_key, mapping, self._cik_ttl)
        cik = mapping.get(ticker.upper())
        if cik is None:
            raise AppError(ErrorCode.NOT_FOUND, f"SEC EDGAR: no CIK for ticker {ticker}")
        return int(cik)

    async def get_statements(
        self,
        instrument_id: str,
        statement_type: str,
        frequency: str,
        as_of: date | None,
    ) -> ProviderResult[list[FinancialFact]]:
        iid = parse_instrument_id(instrument_id)
        if iid.country != "US":
            raise AppError(
                ErrorCode.DATA_NOT_ENTITLED,
                "SEC EDGAR only covers US issuers",
            )
        cik = await self._cik_for_ticker(iid.symbol)
        path = f"/api/xbrl/companyfacts/CIK{cik:010d}.json"
        response = await self._data.get(path, headers={"User-Agent": self._ua})
        data = response.json()
        source = SourceRef(
            provider=self.name,
            source_url=sanitize_url(str(response.request.url)),
        )
        concepts = STATEMENT_CONCEPTS[statement_type]
        gaap = data.get("facts", {}).get("us-gaap", {})
        facts: list[FinancialFact] = []
        seen_metrics: set[str] = set()
        for metric, concept in concepts.items():
            entry = gaap.get(concept)
            if entry is None or metric in seen_metrics:
                continue
            for unit, observations in entry.get("units", {}).items():
                facts.extend(self._select_facts(metric, unit, observations, frequency, as_of))
            seen_metrics.add(metric)
        return ProviderResult(facts, source)

    @staticmethod
    def _select_facts(
        metric: str,
        unit: str,
        observations: list[dict[str, Any]],
        frequency: str,
        as_of: date | None,
    ) -> list[FinancialFact]:
        fps = {"FY"} if frequency == "annual" else {"Q1", "Q2", "Q3", "Q4"}
        # Group by period (start,end); keep latest filed <= as_of per period.
        by_period: dict[tuple[str | None, str | None], list[dict[str, Any]]] = {}
        for obs in observations:
            if obs.get("fp") not in fps:
                continue
            filed = obs.get("filed")
            if as_of is not None and filed and str(filed) > as_of.isoformat():
                continue
            key = (obs.get("start"), obs.get("end"))
            by_period.setdefault(key, []).append(obs)
        facts = []
        for (start, end), group in by_period.items():
            group.sort(key=lambda o: str(o.get("filed", "")))
            chosen = group[-1]
            filed_str = chosen.get("filed")
            facts.append(
                FinancialFact(
                    metric=metric,
                    value=Decimal(str(chosen["val"])) if chosen.get("val") is not None else None,
                    unit=unit,
                    currency=unit if unit.startswith("USD") else None,
                    period_start=date.fromisoformat(start) if start else None,
                    period_end=date.fromisoformat(end) if end else None,
                    filed_at=date.fromisoformat(str(filed_str)) if filed_str else None,
                    filing_id=chosen.get("accn"),
                    accounting_standard="us-gaap",
                    is_restated=len(group) > 1,
                )
            )
        return facts
