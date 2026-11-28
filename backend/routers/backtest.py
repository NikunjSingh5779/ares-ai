"""Backtest API router — run historical backtests.

Endpoints:
    POST /api/v1/backtest/run — Run a backtest
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from agents.indicators import compute_all_indicators
from agents.quant import VALID_STRATEGIES, _rule_based_quant
from backend.data.ingestor import MarketDataIngestor
from backtesting.engine import BacktestEngine, BacktestInput, Signal

logger = logging.getLogger("ares.api.backtest")
router = APIRouter(prefix="/api/v1/backtest", tags=["backtest"])

# Use a default lookback sufficient for technical indicators (e.g., SMA200)
MIN_CANDLES_REQUIRED = 200


class BacktestRequest(BaseModel):
    """Request payload for running a backtest."""

    symbol: str = Field(..., description="Ticker symbol")
    interval: str = Field(default="1d", description="Data interval (e.g. 1d, 1h)")
    initial_capital: float = Field(default=100000.0, description="Starting capital")
    strategy: str = Field(default="momentum", description="Strategy to run")
    days_back: int = Field(default=365 * 2, description="How many days of history to fetch")


def _generate_backtest_signals(
    candles: list[Any],
    strategy: str,
    symbol: str,
) -> list[Signal]:
    """CPU-bound signal generation, run in a worker thread by the route."""
    signals: list[Signal] = []
    for i in range(MIN_CANDLES_REQUIRED, len(candles)):
        window = candles[: i + 1]
        current_candle = window[-1]
        inds = compute_all_indicators(window)
        try:
            quant_out = _rule_based_quant(symbol, inds, strategy_hint=strategy)
        except Exception as e:
            logger.warning("Strategy evaluation failed at index %s: %s", i, e)
            continue

        direction = quant_out.get("direction", "flat")
        confidence = quant_out.get("confidence", 0.0)
        if direction not in ("long", "short") or confidence <= 60.0:
            continue

        params = quant_out.get("params") or {}
        entry_price = float(current_candle.close)
        stop_loss_pct = params.get("stop_loss_pct")
        take_profit_pct = params.get("take_profit_pct")
        stop_loss = None
        take_profit = None
        if stop_loss_pct:
            factor = 1 - stop_loss_pct / 100 if direction == "long" else 1 + stop_loss_pct / 100
            stop_loss = entry_price * factor
        if take_profit_pct:
            factor = 1 + take_profit_pct / 100 if direction == "long" else 1 - take_profit_pct / 100
            take_profit = entry_price * factor

        signals.append(
            {
                "direction": direction,
                "timestamp": current_candle.timestamp,
                "strategy_name": quant_out.get("strategy_name", strategy),
                "confidence": confidence,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
            }
        )
    return signals


@router.post("/run")
async def run_backtest(request: BacktestRequest) -> dict[str, Any]:
    """Run a rule-based backtest on historical data."""
    if request.strategy not in VALID_STRATEGIES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid strategy. Must be one of: {', '.join(VALID_STRATEGIES)}",
        )

    # 1. Fetch historical data
    ingestor = MarketDataIngestor()
    from backend.data.models import MarketDataRequest

    try:
        req = MarketDataRequest(
            symbol=request.symbol,
            source="yahoo",
            interval=request.interval,
            limit=request.days_back,
        )
        data_result = await ingestor.ingest(req)
        candles = data_result.candles
    except Exception as e:
        logger.exception("Failed to fetch historical data for backtest")
        raise HTTPException(status_code=500, detail=f"Failed to fetch market data: {e}") from e

    if len(candles) < MIN_CANDLES_REQUIRED:
        raise HTTPException(
            status_code=400,
            detail=f"Not enough data. Got {len(candles)} candles, need at least {MIN_CANDLES_REQUIRED}.",
        )

    # 2. Generate signals iteratively (simulating a live feed).  Indicator
    # math is CPU-bound, so keep it off the event loop.
    signals = await asyncio.to_thread(
        _generate_backtest_signals,
        candles,
        request.strategy,
        request.symbol,
    )

    if not signals:
        logger.warning(f"No valid signals generated for {request.symbol} over {len(candles)} candles")
        # Continue anyway, backtest engine handles zero trades gracefully

    # 3. Run backtest engine
    engine_input = BacktestInput(
        symbol=request.symbol,
        candles=candles,
        initial_capital=request.initial_capital,
        signals=signals,
        commission_pct=0.001,  # 0.1% typical exchange fee
        slippage_pct=0.001,  # 0.1% slippage
    )

    try:
        engine = BacktestEngine()
        result = engine.run(engine_input)
    except Exception as e:
        logger.exception("Backtest engine failed")
        raise HTTPException(status_code=500, detail=f"Backtest engine failed: {e}") from e

    # The result matches the BacktestResult schema, we can return it as dict
    return result.model_dump()
