"""Every CCXT connector must use the async client for its async methods."""

from __future__ import annotations

import importlib
from unittest.mock import AsyncMock

import pytest

CONNECTOR_MODULES = [
    "live_trading.exchange.binance",
    "live_trading.exchange.bybit",
    "live_trading.exchange.coinbase",
    "live_trading.exchange.kraken",
]
CONNECTOR_CLASSES = {
    "live_trading.exchange.binance": "BinanceConnector",
    "live_trading.exchange.bybit": "BybitConnector",
    "live_trading.exchange.coinbase": "CoinbaseConnector",
    "live_trading.exchange.kraken": "KrakenConnector",
}


@pytest.mark.parametrize("module_name", CONNECTOR_MODULES)
def test_connector_imports_async_ccxt(module_name: str) -> None:
    module = importlib.import_module(module_name)
    assert module.ccxt.__name__ == "ccxt.async_support"


@pytest.mark.parametrize("module_name", CONNECTOR_MODULES)
async def test_disconnect_closes_the_async_client(module_name: str) -> None:
    module = importlib.import_module(module_name)
    connector = getattr(module, CONNECTOR_CLASSES[module_name])({"testnet": True})
    client = AsyncMock()
    connector._client = client
    connector._connected = True

    await connector.disconnect()

    client.close.assert_awaited_once()
    assert connector.is_connected is False
