"""InstrumentResolver: canonical ids <-> provider addressing.

instrument_id = {ISO3166-alpha2}:{SYMBOL}:{MIC} (e.g. US:AAPL:XNAS). Twelve
Data calls use ``symbol`` + ``mic_code``; SEC EDGAR uses ticker -> CIK;
Finnhub uses US ticker only. Ambiguity is resolved by the caller picking an
instrument_id — the resolver never guesses.
"""

from __future__ import annotations

from market_intelligence.models.domain import InstrumentId, parse_instrument_id


class InstrumentResolver:
    def parse(self, instrument_id: str) -> InstrumentId:
        return parse_instrument_id(instrument_id)

    def provider_symbol(self, instrument_id: str) -> tuple[str, str]:
        iid = parse_instrument_id(instrument_id)
        return iid.symbol, iid.mic
