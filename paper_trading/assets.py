"""Symbol classification for the paper-trading data path.

Canonical crypto symbols are priced from Binance (real-time, 1m capable);
everything else falls back to Yahoo.  The same classification drives the
``positions.asset_type`` value so the persisted row matches the market data
that marked it.
"""

from __future__ import annotations

from backend.data.sources.binance import SYMBOL_TO_BINANCE

CRYPTO_ASSET_TYPE = "crypto"
EQUITY_ASSET_TYPE = "stock"


def is_crypto(symbol: str) -> bool:
    """Return True when the canonical symbol is covered by the Binance map."""
    return symbol in SYMBOL_TO_BINANCE


def asset_type_for(symbol: str) -> str:
    """Return the persisted asset type for a canonical symbol."""
    return CRYPTO_ASSET_TYPE if is_crypto(symbol) else EQUITY_ASSET_TYPE


def data_source_for(symbol: str) -> str:
    """Return the free data source that serves this symbol's candles."""
    return "binance" if is_crypto(symbol) else "yahoo"
