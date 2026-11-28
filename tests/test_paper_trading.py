"""Tests for the Paper Trading Engine.

Tests cover:
- Initial state and configuration
- Opening long and short positions
- Closing positions with PnL calculation
- Stop-loss and take-profit triggers for long and short
- Reversal signals (opposite direction)
- Same-direction signals ignored
- Portfolio summary metrics
- Reset functionality
- Multiple positions across different symbols
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from paper_trading.assets import asset_type_for, data_source_for, is_crypto
from paper_trading.engine import PaperTradingEngine

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def engine() -> PaperTradingEngine:
    """PaperTradingEngine with default 100k initial capital."""
    return PaperTradingEngine(initial_capital=100000.0)


@pytest.fixture
def expensive_asset_engine() -> PaperTradingEngine:
    """Engine with enough capital to buy expensive assets."""
    return PaperTradingEngine(initial_capital=1_000_000.0)


# ---------------------------------------------------------------------------
# Initial state
# ---------------------------------------------------------------------------


class TestInitialState:
    def test_default_initial_capital(self) -> None:
        engine = PaperTradingEngine()
        summary = engine.get_summary()
        assert summary.initial_capital == 100000.0
        assert summary.cash == 100000.0
        assert summary.total_trades == 0
        assert summary.open_positions == 0
        assert summary.total_pnl == 0.0

    def test_custom_initial_capital(self) -> None:
        engine = PaperTradingEngine(initial_capital=50000.0)
        summary = engine.get_summary()
        assert summary.initial_capital == 50000.0
        assert summary.cash == 50000.0

    def test_min_capital_floor(self) -> None:
        engine = PaperTradingEngine(initial_capital=100.0)
        assert engine._initial_capital == 1000.0  # clamped
        assert engine._cash == 1000.0

    def test_negative_initial_capital(self) -> None:
        engine = PaperTradingEngine(initial_capital=-5000.0)
        assert engine._initial_capital == 1000.0  # clamped
        assert engine._cash == 1000.0


# ---------------------------------------------------------------------------
# Opening positions
# ---------------------------------------------------------------------------


class TestOpenPositions:
    def test_open_long(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        assert result["accepted"] is True
        assert result["position_id"] is not None
        assert result["reversal"] is False
        assert result["reason"] == "ok"

        summary = engine.get_summary()
        assert summary.open_positions == 1
        # 1 BTC at $50k should cost $50k
        assert summary.cash == pytest.approx(50000.0)

    def test_open_short(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)
        assert result["accepted"] is True
        assert result["position_id"] is not None

        summary = engine.get_summary()
        assert summary.open_positions == 1
        # Short proceeds are credited to cash ($130k) while the $30k notional
        # is tracked as margin. Equity stays at the initial $100k.
        assert summary.cash == pytest.approx(130000.0)
        assert summary.margin_used == pytest.approx(30000.0)
        assert summary.equity == pytest.approx(100000.0)
        assert summary.total_pnl == pytest.approx(0.0)

    def test_quantity_scaled_to_cash(self, engine: PaperTradingEngine) -> None:
        """Requesting more than available cash should scale down."""
        result = engine.execute_signal("BTC-USD", "long", 10.0, 50000.0)
        assert result["accepted"] is True
        summary = engine.get_summary()
        # Should only spend available cash (100k)
        assert summary.cash == pytest.approx(0.0)
        # Should own ~2 BTC (100k / 50k)
        assert len(engine._positions) == 1
        assert engine._positions[0].quantity == pytest.approx(2.0)

    def test_zero_quantity_rejected(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("BTC-USD", "long", 0.0, 50000.0)
        assert result["accepted"] is False
        assert "Quantity" in result["reason"]

    def test_negative_quantity_rejected(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("BTC-USD", "long", -1.0, 50000.0)
        assert result["accepted"] is False


# ---------------------------------------------------------------------------
# Closing positions
# ---------------------------------------------------------------------------


class TestClosePositions:
    def test_close_long_with_profit(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        pos_id = result["position_id"]

        # Close at $55k = $5k profit
        trade = engine.close_position(pos_id, 55000.0)
        assert trade is not None
        assert trade.pnl == pytest.approx(5000.0)
        assert trade.pnl_pct == pytest.approx(10.0)
        assert trade.exit_reason == "signal"

        summary = engine.get_summary()
        assert summary.open_positions == 0
        assert summary.total_trades == 1
        assert summary.total_pnl == pytest.approx(5000.0)

    def test_close_long_with_loss(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        pos_id = result["position_id"]

        trade = engine.close_position(pos_id, 45000.0)
        assert trade is not None
        assert trade.pnl == pytest.approx(-5000.0)
        assert trade.pnl_pct == pytest.approx(-10.0)

    def test_close_short_with_profit(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)
        pos_id = result["position_id"]

        # Close at $2,700 = $3,000 profit (10 * 300)
        trade = engine.close_position(pos_id, 2700.0)
        assert trade is not None
        assert trade.pnl == pytest.approx(3000.0)

    def test_close_short_with_loss(self, engine: PaperTradingEngine) -> None:
        result = engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)
        pos_id = result["position_id"]

        # Close at $3,300 = $3,000 loss
        trade = engine.close_position(pos_id, 3300.0)
        assert trade is not None
        assert trade.pnl == pytest.approx(-3000.0)

    def test_close_nonexistent_position(self, engine: PaperTradingEngine) -> None:
        trade = engine.close_position("nonexistent-id", 50000.0)
        assert trade is None

    def test_close_with_exit_reason(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        pos_id = engine._positions[0].id
        trade = engine.close_position(pos_id, 55000.0, exit_reason="take_profit")
        assert trade is not None
        assert trade.exit_reason == "take_profit"


# ---------------------------------------------------------------------------
# Stop-loss / Take-profit
# ---------------------------------------------------------------------------


class TestStopLossTakeProfit:
    def test_stop_loss_hit_long(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=48000.0)
        # Candle low triggers stop loss
        closed = engine.check_sl_tp("BTC-USD", high=51000.0, low=47000.0)
        assert len(closed) == 1
        assert closed[0].exit_reason == "stop_loss"
        assert closed[0].pnl == pytest.approx(-2000.0)  # (48000 - 50000) * 1

    def test_take_profit_hit_long(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, take_profit=55000.0)
        # Candle high triggers take profit
        closed = engine.check_sl_tp("BTC-USD", high=56000.0, low=51000.0)
        assert len(closed) == 1
        assert closed[0].exit_reason == "take_profit"
        assert closed[0].pnl == pytest.approx(5000.0)

    def test_stop_loss_hit_short(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("ETH-USD", "short", 10.0, 3000.0, stop_loss=3200.0)
        # Candle high triggers stop loss for short
        closed = engine.check_sl_tp("ETH-USD", high=3300.0, low=2900.0)
        assert len(closed) == 1
        assert closed[0].exit_reason == "stop_loss"

    def test_take_profit_hit_short(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("ETH-USD", "short", 10.0, 3000.0, take_profit=2700.0)
        # Candle low triggers take profit for short
        closed = engine.check_sl_tp("ETH-USD", high=2950.0, low=2600.0)
        assert len(closed) == 1
        assert closed[0].exit_reason == "take_profit"

    def test_sl_tp_not_hit(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=48000.0, take_profit=55000.0)
        # Candle stays within range
        closed = engine.check_sl_tp("BTC-USD", high=52000.0, low=49000.0)
        assert len(closed) == 0

    def test_sl_and_tp_both_reached_long_assumes_stop_first(self, engine: PaperTradingEngine) -> None:
        """When a candle spans both levels, assume the adverse long exit."""
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=49000.0, take_profit=51000.0)
        # Both TP and SL levels breached
        closed = engine.check_sl_tp("BTC-USD", high=51500.0, low=48500.0)
        assert len(closed) == 1
        assert closed[0].exit_reason == "stop_loss"

    def test_sl_and_tp_both_reached_short_assumes_stop_first(self, engine: PaperTradingEngine) -> None:
        """When a candle spans both levels, assume the adverse short exit."""
        engine.execute_signal("ETH-USD", "short", 10.0, 3000.0, stop_loss=3100.0, take_profit=2900.0)
        closed = engine.check_sl_tp("ETH-USD", high=3150.0, low=2850.0)
        assert len(closed) == 1
        assert closed[0].exit_reason == "stop_loss"


class TestGapThroughStops:
    """A candle that opens beyond the stop fills at the open, not the level."""

    def test_long_stop_gap_fills_at_open(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=49000.0)

        closed = engine.check_sl_tp(
            "BTC-USD",
            high=48500.0,
            low=47000.0,
            open_price=48000.0,
        )

        assert len(closed) == 1
        assert closed[0].exit_reason == "stop_loss"
        assert closed[0].exit_price == pytest.approx(48000.0)
        assert closed[0].pnl == pytest.approx(-2000.0)

    def test_long_stop_without_gap_keeps_stop_level(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=49000.0)

        closed = engine.check_sl_tp(
            "BTC-USD",
            high=50000.0,
            low=48000.0,
            open_price=49500.0,
        )

        assert len(closed) == 1
        assert closed[0].exit_price == pytest.approx(49000.0)
        assert closed[0].pnl == pytest.approx(-1000.0)

    def test_short_stop_gap_fills_at_open(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("ETH-USD", "short", 10.0, 3000.0, stop_loss=3100.0)

        closed = engine.check_sl_tp(
            "ETH-USD",
            high=3300.0,
            low=3150.0,
            open_price=3200.0,
        )

        assert len(closed) == 1
        assert closed[0].exit_reason == "stop_loss"
        assert closed[0].exit_price == pytest.approx(3200.0)
        assert closed[0].pnl == pytest.approx(-2000.0)

    def test_short_stop_without_gap_keeps_stop_level(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("ETH-USD", "short", 10.0, 3000.0, stop_loss=3100.0)

        closed = engine.check_sl_tp(
            "ETH-USD",
            high=3150.0,
            low=3000.0,
            open_price=3050.0,
        )

        assert len(closed) == 1
        assert closed[0].exit_price == pytest.approx(3100.0)
        assert closed[0].pnl == pytest.approx(-1000.0)

    def test_gap_stop_wins_when_candle_spans_both_levels(self, engine: PaperTradingEngine) -> None:
        """The adverse gap fill must win over an optimistic take-profit."""
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=49000.0, take_profit=51000.0)

        closed = engine.check_sl_tp(
            "BTC-USD",
            high=52000.0,
            low=47000.0,
            open_price=48000.0,
        )

        assert len(closed) == 1
        assert closed[0].exit_reason == "stop_loss"
        assert closed[0].exit_price == pytest.approx(48000.0)

    def test_take_profit_stays_at_level_on_favourable_gap(self, engine: PaperTradingEngine) -> None:
        """A favourable gap must not credit more than the configured target."""
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=48000.0, take_profit=55000.0)

        closed = engine.check_sl_tp(
            "BTC-USD",
            high=57000.0,
            low=55000.0,
            open_price=56000.0,
        )

        assert len(closed) == 1
        assert closed[0].exit_reason == "take_profit"
        assert closed[0].exit_price == pytest.approx(55000.0)
        assert closed[0].pnl == pytest.approx(5000.0)

    @pytest.mark.parametrize("bad_open", [0.0, -1.0])
    def test_non_positive_open_falls_back_to_stop_level(
        self,
        engine: PaperTradingEngine,
        bad_open: float,
    ) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=49000.0)

        closed = engine.check_sl_tp("BTC-USD", high=49500.0, low=48000.0, open_price=bad_open)

        assert len(closed) == 1
        assert closed[0].exit_price == pytest.approx(49000.0)

    def test_gap_fill_applies_adverse_slippage_once(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, slippage_pct=0.01)
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=49000.0)

        closed = engine.check_sl_tp(
            "BTC-USD",
            high=48500.0,
            low=47000.0,
            open_price=48000.0,
        )

        assert len(closed) == 1
        # Gap reference 48,000 sold 1% lower, not the 49,000 stop level.
        assert closed[0].exit_price == pytest.approx(47520.0)
        # Entry filled at 50,500 after 1% slippage.
        assert closed[0].pnl == pytest.approx(-2980.0)


# ---------------------------------------------------------------------------
# Reversal signals
# ---------------------------------------------------------------------------


class TestReversals:
    def test_opposite_signal_reverses(self, engine: PaperTradingEngine) -> None:
        """Opposite direction closes existing and opens new."""
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        result = engine.execute_signal("BTC-USD", "short", 1.0, 55000.0)
        assert result["accepted"] is True
        assert result["reversal"] is True
        assert result["closed_trade"] is not None
        assert result["closed_trade"]["pnl"] == 5000.0  # 55k - 50k profit on long

        summary = engine.get_summary()
        assert summary.open_positions == 1  # New short position open
        assert summary.total_trades == 1  # Only the closed long counts

    def test_same_direction_ignored(self, engine: PaperTradingEngine) -> None:
        """Same direction while position open is ignored."""
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        result = engine.execute_signal("BTC-USD", "long", 0.5, 52000.0)
        assert result["accepted"] is False
        assert "Already in" in result["reason"]

        summary = engine.get_summary()
        assert summary.open_positions == 1  # Still just the original

    def test_rejected_reversal_keeps_existing_position(self) -> None:
        """A reversal that cannot fund the new side must not close the old one."""
        engine = PaperTradingEngine(initial_capital=1000.0)
        assert engine.execute_signal("BTC-USD", "short", 1.0, 900.0)["accepted"] is True
        assert engine.execute_signal("ETH-USD", "long", 1.0, 100.0)["accepted"] is True

        # The BTC short is now underwater enough to consume all free margin.
        engine.mark_to_market("BTC-USD", 1001.0)
        before = engine.snapshot()

        result = engine.execute_signal("ETH-USD", "short", 1.0, 100.0)

        assert result["accepted"] is False
        assert result["reason"] == "Insufficient cash"
        assert engine.snapshot() == before


# ---------------------------------------------------------------------------
# Portfolio summary
# ---------------------------------------------------------------------------


class TestPortfolioSummary:
    def test_summary_after_profitable_trades(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        pos_id = engine._positions[0].id
        engine.close_position(pos_id, 55000.0)

        engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)
        pos_id2 = engine._positions[0].id
        engine.close_position(pos_id2, 2700.0)

        summary = engine.get_summary()
        assert summary.total_trades == 2
        assert summary.winning_trades == 2
        assert summary.losing_trades == 0
        assert summary.win_rate == 100.0
        assert summary.total_pnl == pytest.approx(8000.0)  # 5000 + 3000

    def test_summary_with_mixed_results(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        engine.close_position(engine._positions[0].id, 55000.0)  # +5000

        engine.execute_signal("BTC-USD", "long", 1.0, 60000.0)
        engine.close_position(engine._positions[0].id, 55000.0)  # -5000

        summary = engine.get_summary()
        assert summary.total_trades == 2
        assert summary.winning_trades == 1
        assert summary.losing_trades == 1
        assert summary.win_rate == 50.0
        assert summary.total_pnl == pytest.approx(0.0)

    def test_summary_total_return_pct(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        engine.close_position(engine._positions[0].id, 55000.0)

        summary = engine.get_summary()
        # 100k initial, now 100k + 5k profit = 105k
        # return = (105/100 - 1) * 100 = 5%
        assert summary.total_return_pct == pytest.approx(5.0)

    def test_summary_drawdown(self, engine: PaperTradingEngine) -> None:
        """Sequence of trades to produce a drawdown."""
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        engine.close_position(engine._positions[0].id, 55000.0)  # peak: 105k

        engine.execute_signal("BTC-USD", "long", 1.0, 60000.0)
        engine.close_position(engine._positions[0].id, 30000.0)  # big loss

        summary = engine.get_summary()
        # 100k → 105k → 45k after loss
        # Drawdown from peak 105k to 45k = 60/105 ≈ 57.14%
        assert summary.max_drawdown_pct > 0


class TestRealisticAccounting:
    """P0-4: fees, adverse slippage, marks, and short cash accounting."""

    def test_entry_applies_slippage_and_commission(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            commission_pct=0.001,
            slippage_pct=0.001,
        )
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)

        assert result["accepted"] is True
        assert result["fill_price"] == pytest.approx(50050.0)
        assert result["commission"] == pytest.approx(50.05)

        summary = engine.get_summary()
        assert summary.cash == pytest.approx(49899.95)
        assert summary.equity == pytest.approx(99949.95)
        assert summary.total_pnl == pytest.approx(-50.05)

    def test_exit_applies_slippage_and_commission(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            commission_pct=0.001,
            slippage_pct=0.001,
        )
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        trade = engine.close_position(result["position_id"], 55000.0)

        assert trade is not None
        assert trade.exit_price == pytest.approx(54945.0)
        assert trade.entry_commission == pytest.approx(50.05)
        assert trade.exit_commission == pytest.approx(54.945)
        # Gross 4,895 minus both commissions.
        assert trade.pnl == pytest.approx(4790.005, abs=0.01)

        summary = engine.get_summary()
        assert summary.cash == pytest.approx(104790.005, abs=0.01)
        assert summary.total_pnl == pytest.approx(4790.005, abs=0.01)
        assert summary.equity == pytest.approx(summary.cash)

    def test_intra_trade_marks_create_drawdown(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0)
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)

        engine.mark_to_market("BTC-USD", 45000.0)
        summary = engine.get_summary()
        assert summary.equity == pytest.approx(95000.0)
        assert summary.total_pnl == pytest.approx(-5000.0)
        assert summary.max_drawdown_pct == pytest.approx(5.0)

        # A recovery does not erase the earlier peak-to-trough drawdown.
        engine.mark_to_market("BTC-USD", 48000.0)
        assert engine.get_summary().max_drawdown_pct == pytest.approx(5.0)

    def test_profitable_short_cash_margin_and_pnl_reconcile(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0)
        result = engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)

        summary = engine.get_summary()
        assert summary.cash == pytest.approx(130000.0)
        assert summary.margin_used == pytest.approx(30000.0)
        assert summary.equity == pytest.approx(100000.0)
        assert summary.total_pnl == pytest.approx(0.0)

        engine.mark_to_market("ETH-USD", 2700.0)
        summary = engine.get_summary()
        assert summary.cash == pytest.approx(130000.0)
        assert summary.equity == pytest.approx(103000.0)
        assert summary.total_pnl == pytest.approx(3000.0)

        trade = engine.close_position(result["position_id"], 2700.0)
        assert trade is not None
        assert trade.pnl == pytest.approx(3000.0)

        summary = engine.get_summary()
        assert summary.cash == pytest.approx(103000.0)
        assert summary.margin_used == pytest.approx(0.0)
        assert summary.equity == pytest.approx(103000.0)
        assert summary.total_pnl == pytest.approx(3000.0)


class TestPerSymbolSlippage:
    """A per-symbol override replaces the global rate; everything else falls back."""

    def test_entry_uses_override_and_global_fallback(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            slippage_pct=0.001,
            slippage_by_symbol={"btc-usd": 0.01},
        )

        btc = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        eth = engine.execute_signal("ETH-USD", "short", 1.0, 3000.0)

        assert btc["fill_price"] == pytest.approx(50500.0)
        assert eth["fill_price"] == pytest.approx(2997.0)

    def test_exit_uses_position_symbol_override(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            slippage_pct=0.001,
            slippage_by_symbol={"BTC-USD": 0.01},
        )
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)

        trade = engine.close_position(result["position_id"], 55000.0)

        assert trade is not None
        assert trade.entry_price == pytest.approx(50500.0)
        assert trade.exit_price == pytest.approx(54450.0)
        assert trade.pnl == pytest.approx(3950.0)

    def test_short_round_trip_uses_override_on_both_legs(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            slippage_pct=0.001,
            slippage_by_symbol={"ETH-USD": 0.02},
        )
        result = engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)

        trade = engine.close_position(result["position_id"], 2700.0)

        assert result["fill_price"] == pytest.approx(2940.0)
        assert trade is not None
        assert trade.exit_price == pytest.approx(2754.0)
        assert trade.pnl == pytest.approx(1860.0)

    def test_zero_override_disables_slippage_for_symbol(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            slippage_pct=0.01,
            slippage_by_symbol={"BTC-USD": 0.0},
        )

        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)

        assert result["fill_price"] == pytest.approx(50000.0)

    @pytest.mark.parametrize("bad_pct", [-0.001, 1.0, 1.5])
    def test_invalid_override_rate_is_rejected(self, bad_pct: float) -> None:
        with pytest.raises(ValueError, match="between 0 and 1"):
            PaperTradingEngine(slippage_by_symbol={"BTC-USD": bad_pct})

    def test_blank_symbol_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            PaperTradingEngine(slippage_by_symbol={"  ": 0.001})


class TestCarryCosts:
    """Annualized borrow (short) and funding (long) accrual."""

    T0 = datetime(2026, 1, 1, tzinfo=UTC)
    T1 = T0 + timedelta(days=1)

    @staticmethod
    def _reset_clock(engine: PaperTradingEngine, at: datetime) -> None:
        for position in engine.get_open_positions():
            position.last_accrual_at = at

    def test_long_pays_funding_on_entry_notional(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, funding_rate_pct=0.10)
        assert engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)["accepted"] is True
        position = engine.get_open_positions()[0]
        self._reset_clock(engine, self.T0)

        accrued = engine.accrue_carry(self.T1)

        expected = 50000.0 * 0.10 / 365.0
        assert accrued == pytest.approx(expected)
        assert position.carry_cost == pytest.approx(expected)
        assert position.last_accrual_at == self.T1
        assert engine.get_summary().carry_cost == pytest.approx(expected, abs=0.01)
        assert engine.get_summary().equity == pytest.approx(100000.0 - expected, abs=0.01)

    def test_short_pays_borrow_not_funding(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            borrow_rate_pct=0.10,
            funding_rate_pct=0.50,
        )
        assert engine.execute_signal("BTC-USD", "short", 1.0, 50000.0)["accepted"] is True
        position = engine.get_open_positions()[0]
        self._reset_clock(engine, self.T0)

        accrued = engine.accrue_carry(self.T1)

        expected = 50000.0 * 0.10 / 365.0
        assert accrued == pytest.approx(expected)
        assert position.carry_cost == pytest.approx(expected)

    def test_same_timestamp_is_idempotent(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, borrow_rate_pct=0.10)
        engine.execute_signal("BTC-USD", "short", 1.0, 50000.0)
        position = engine.get_open_positions()[0]
        self._reset_clock(engine, self.T0)

        first = engine.accrue_carry(self.T1)
        second = engine.accrue_carry(self.T1)

        assert first > 0.0
        assert second == 0.0
        assert position.carry_cost == pytest.approx(first)
        assert position.last_accrual_at == self.T1

    def test_older_timestamp_does_not_rewind_the_clock(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, borrow_rate_pct=0.10)
        engine.execute_signal("BTC-USD", "short", 1.0, 50000.0)
        position = engine.get_open_positions()[0]
        self._reset_clock(engine, self.T0)

        engine.accrue_carry(self.T1)
        accrued = engine.accrue_carry(self.T0)

        assert accrued == 0.0
        assert position.last_accrual_at == self.T1

    def test_zero_rate_still_advances_the_clock(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0)
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        position = engine.get_open_positions()[0]
        self._reset_clock(engine, self.T0)

        assert engine.accrue_carry(self.T1) == 0.0
        assert position.carry_cost == 0.0
        assert position.last_accrual_at == self.T1

    def test_close_settles_long_funding_into_cash_and_pnl(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, funding_rate_pct=0.10)
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        self._reset_clock(engine, self.T0)

        trade = engine.close_position(result["position_id"], 51000.0, exit_at=self.T1)

        expected_carry = 50000.0 * 0.10 / 365.0
        assert trade is not None
        assert trade.carry_cost == pytest.approx(expected_carry)
        assert trade.pnl == pytest.approx(1000.0 - expected_carry, abs=0.01)
        assert engine.get_summary().cash == pytest.approx(101000.0 - expected_carry)
        assert engine.get_summary().total_pnl == pytest.approx(1000.0 - expected_carry, abs=0.01)
        assert engine.get_summary().carry_cost == pytest.approx(expected_carry, abs=0.01)

    def test_close_settles_short_borrow_into_cash_and_pnl(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, borrow_rate_pct=0.10)
        result = engine.execute_signal("BTC-USD", "short", 1.0, 50000.0)
        self._reset_clock(engine, self.T0)

        trade = engine.close_position(result["position_id"], 49000.0, exit_at=self.T1)

        expected_carry = 50000.0 * 0.10 / 365.0
        assert trade is not None
        assert trade.carry_cost == pytest.approx(expected_carry)
        assert trade.pnl == pytest.approx(1000.0 - expected_carry, abs=0.01)
        assert engine.get_summary().cash == pytest.approx(101000.0 - expected_carry)
        assert engine.get_summary().total_pnl == pytest.approx(1000.0 - expected_carry, abs=0.01)

    def test_per_symbol_rate_overrides_and_falls_back(self) -> None:
        engine = PaperTradingEngine(
            initial_capital=100000.0,
            borrow_rate_pct=0.10,
            borrow_rate_by_symbol={"btc-usd": 0.20},
        )
        assert engine.execute_signal("BTC-USD", "short", 1.0, 50000.0)["accepted"] is True
        assert engine.execute_signal("ETH-USD", "short", 1.0, 40000.0)["accepted"] is True
        self._reset_clock(engine, self.T0)

        engine.accrue_carry(self.T1)

        by_symbol = {position.symbol: position.carry_cost for position in engine.get_open_positions()}
        assert by_symbol["BTC-USD"] == pytest.approx(50000.0 * 0.20 / 365.0)
        assert by_symbol["ETH-USD"] == pytest.approx(40000.0 * 0.10 / 365.0)

    def test_snapshot_restore_keeps_carry_and_clock(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, borrow_rate_pct=0.10)
        engine.execute_signal("BTC-USD", "short", 1.0, 50000.0)
        self._reset_clock(engine, self.T0)
        snapshot = engine.snapshot()
        engine.accrue_carry(self.T1)

        engine.restore_snapshot(snapshot)

        position = engine.get_open_positions()[0]
        assert position.carry_cost == 0.0
        assert position.last_accrual_at == self.T0

    def test_failed_reversal_restores_pre_close_carry(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, borrow_rate_pct=0.10)
        engine.execute_signal("BTC-USD", "short", 1.0, 50000.0)
        self._reset_clock(engine, self.T0)

        # Closing the short at 200k drives cash negative, so the long reversal
        # has no buying power and is rejected after the provisional close.
        result = engine.execute_signal("BTC-USD", "long", 1.0, 200000.0)

        assert result["accepted"] is False
        restored = engine.get_open_positions()
        assert len(restored) == 1
        assert restored[0].side == "short"
        assert restored[0].carry_cost == 0.0
        assert restored[0].last_accrual_at == self.T0

    @pytest.mark.parametrize("bad_rate", [-0.001, 10.0])
    def test_invalid_global_carry_rate_is_rejected(self, bad_rate: float) -> None:
        with pytest.raises(ValueError, match="between 0 and 10"):
            PaperTradingEngine(borrow_rate_pct=bad_rate)

    @pytest.mark.parametrize("bad_rate", [-0.001, 10.0])
    def test_invalid_per_symbol_carry_rate_is_rejected(self, bad_rate: float) -> None:
        with pytest.raises(ValueError, match="between 0 and 10"):
            PaperTradingEngine(funding_rate_by_symbol={"BTC-USD": bad_rate})

    def test_blank_carry_symbol_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            PaperTradingEngine(borrow_rate_by_symbol={"  ": 0.10})


# ---------------------------------------------------------------------------
# Reset
# ---------------------------------------------------------------------------


class TestReset:
    def test_reset_clears_state(self, engine: PaperTradingEngine) -> None:
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        engine.close_position(engine._positions[0].id, 55000.0)
        engine.reset()

        summary = engine.get_summary()
        assert summary.cash == 100000.0
        assert summary.total_trades == 0
        assert summary.open_positions == 0
        assert summary.total_pnl == 0.0


# ---------------------------------------------------------------------------
# Multi-symbol
# ---------------------------------------------------------------------------


class TestMultiSymbol:
    def test_positions_in_different_symbols(self, engine: PaperTradingEngine) -> None:
        result1 = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)
        result2 = engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)
        assert result1["accepted"] is True
        assert result2["accepted"] is True

        summary = engine.get_summary()
        assert summary.open_positions == 2


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    def test_insufficient_cash(self) -> None:
        """submit_order with entry_price=0 yields 0 quantity → insufficient cash (line 154)."""
        engine = PaperTradingEngine(initial_capital=100000.0)
        result = engine.execute_signal("BTC-USD", "long", 1.0, 0.0)
        assert result["accepted"] is False

    def test_check_sltp_skips_other_symbol(self, engine: PaperTradingEngine) -> None:
        """check_sl_tp should skip positions for other symbols (line 242)."""
        engine.execute_signal("ETH-USD", "long", 1.0, 2000.0)
        closed = engine.check_sl_tp("BTC-USD", high=100000.0, low=0.0)
        assert closed == []
        assert len(engine._positions) == 1


# ---------------------------------------------------------------------------
# Volume participation (IOC liquidity cap)
# ---------------------------------------------------------------------------


class TestVolumeParticipation:
    """IOC market fills capped at a fraction of candle volume."""

    def test_fill_is_capped_at_participation_fraction(self) -> None:
        engine = PaperTradingEngine(initial_capital=1_000_000.0, max_volume_participation_pct=0.10)
        result = engine.execute_signal("ETH-USD", "long", 1000.0, 100.0, volume=5000.0)

        assert result["accepted"] is True
        assert result["order_status"] == "partially_filled"
        assert result["requested_quantity"] == pytest.approx(1000.0)
        assert result["filled_quantity"] == pytest.approx(500.0)  # 10% of 5000
        assert result["unfilled_quantity"] == pytest.approx(500.0)
        assert result["liquidity_capped"] is True
        assert "volume participation cap" in result["unfilled_reason"]
        assert "IOC" in result["unfilled_reason"]

        position = engine.get_open_positions()[0]
        assert position.quantity == pytest.approx(500.0)
        assert position.requested_quantity == pytest.approx(1000.0)
        assert position.entry_order_status == "partially_filled"

        summary = engine.get_summary()
        assert summary.cash == pytest.approx(1_000_000.0 - 500.0 * 100.0)
        assert summary.open_positions == 1

    def test_missing_volume_means_no_cap(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.10)
        assert engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, volume=None)["order_status"] == "filled"

    def test_non_positive_volume_means_no_cap(self) -> None:
        """Some sources report zero volume; unknown liquidity must not halt trading."""
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.10)
        assert engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, volume=0.0)["order_status"] == "filled"
        assert engine.execute_signal("ETH-USD", "long", 1.0, 3000.0, volume=-5.0)["order_status"] == "filled"

    def test_full_fill_when_volume_exceeds_request(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.10)
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, volume=100.0)

        assert result["order_status"] == "filled"
        assert result["filled_quantity"] == pytest.approx(1.0)
        assert result["unfilled_quantity"] == pytest.approx(0.0)
        assert result["liquidity_capped"] is False
        assert "unfilled_reason" not in result

    def test_participation_one_allows_full_volume(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=1.0)
        result = engine.execute_signal("ETH-USD", "long", 100.0, 100.0, volume=100.0)

        assert result["order_status"] == "filled"
        assert result["filled_quantity"] == pytest.approx(100.0)

    def test_short_fill_is_capped_too(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.10)
        result = engine.execute_signal("ETH-USD", "short", 50.0, 3000.0, volume=200.0)

        assert result["order_status"] == "partially_filled"
        assert result["filled_quantity"] == pytest.approx(20.0)
        position = engine.get_open_positions()[0]
        assert position.quantity == pytest.approx(20.0)
        assert position.margin == pytest.approx(20.0 * 3000.0)

    def test_cash_binds_below_liquidity_cap(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.10)
        # Volume capacity is 10 units; cash affords only 2.
        result = engine.execute_signal("BTC-USD", "long", 10.0, 50000.0, volume=100.0)

        assert result["accepted"] is True
        assert result["order_status"] == "partially_filled"
        assert result["filled_quantity"] == pytest.approx(2.0)
        assert result["liquidity_capped"] is False
        assert "insufficient buying power" in result["unfilled_reason"]

    def test_rejection_when_nothing_fits(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.10)
        # Consumes all cash, so the next long has zero buying power.
        engine.execute_signal("BTC-USD", "long", 2.0, 50000.0)

        result = engine.execute_signal("ETH-USD", "long", 10.0, 100.0, volume=1000.0)

        assert result["accepted"] is False
        assert result["reason"] == "Insufficient cash"
        assert result["order_status"] == "rejected"
        assert result["filled_quantity"] == 0.0
        assert result["unfilled_quantity"] == pytest.approx(10.0)
        assert result["unfilled_reason"] == "Insufficient cash"
        assert len(engine.get_open_positions()) == 1

    @pytest.mark.parametrize("bad_pct", [-0.001, 1.01])
    def test_invalid_participation_is_rejected(self, bad_pct: float) -> None:
        with pytest.raises(ValueError, match="between 0 and 1"):
            PaperTradingEngine(max_volume_participation_pct=bad_pct)

    def test_zero_participation_disables_the_cap(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.0)
        result = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, volume=1.0)

        assert result["order_status"] == "filled"
        assert result["filled_quantity"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# Partial closes
# ---------------------------------------------------------------------------


class TestPartialCloses:
    """Partial exits realize one lot and keep the remainder open."""

    T0 = datetime(2026, 1, 1, tzinfo=UTC)
    T1 = T0 + timedelta(days=1)

    def _reset_clock(self, engine: PaperTradingEngine, at: datetime) -> None:
        for position in engine.get_open_positions():
            position.last_accrual_at = at

    def test_partial_long_close_keeps_remainder_open(self) -> None:
        engine = PaperTradingEngine(initial_capital=200000.0)
        position_id = engine.execute_signal("BTC-USD", "long", 2.0, 50000.0, stop_loss=47000.0, take_profit=60000.0)[
            "position_id"
        ]

        trade = engine.close_position(position_id, 55000.0, quantity=1.0)

        assert trade is not None
        assert trade.quantity == pytest.approx(1.0)
        assert trade.position_id == position_id
        remaining = engine.get_open_positions()
        assert len(remaining) == 1
        assert remaining[0].id == position_id
        assert remaining[0].quantity == pytest.approx(1.0)
        assert remaining[0].entry_price == pytest.approx(50000.0)
        assert remaining[0].stop_loss == pytest.approx(47000.0)
        assert remaining[0].take_profit == pytest.approx(60000.0)
        assert engine.get_summary().open_positions == 1

    def test_partial_close_allocates_commission_and_carry_proportionally(self) -> None:
        engine = PaperTradingEngine(initial_capital=200000.0, commission_pct=0.001, funding_rate_pct=0.10)
        position_id = engine.execute_signal("BTC-USD", "long", 2.0, 50000.0)["position_id"]
        self._reset_clock(engine, self.T0)

        trade = engine.close_position(position_id, 55000.0, exit_at=self.T1, quantity=1.0)

        total_carry = 100000.0 * 0.10 / 365.0
        half_carry = total_carry / 2.0
        assert trade is not None
        assert trade.entry_commission == pytest.approx(50.0)  # half of 100000 * 0.001
        assert trade.exit_commission == pytest.approx(55.0)  # 55000 * 0.001
        assert trade.carry_cost == pytest.approx(half_carry)
        assert trade.pnl == pytest.approx(5000.0 - 50.0 - 55.0 - half_carry, abs=0.01)

        remaining = engine.get_open_positions()[0]
        assert remaining.entry_commission == pytest.approx(50.0)
        assert remaining.carry_cost == pytest.approx(half_carry)
        assert remaining.last_accrual_at == self.T1

        # Closing the remainder at the same timestamp charges no extra carry;
        # the two lots together settle the full one-day funding charge.
        rest = engine.close_position(position_id, 56000.0, exit_at=self.T1)
        assert rest is not None
        assert rest.carry_cost == pytest.approx(half_carry)
        assert engine.get_summary().cash == pytest.approx(
            200000.0
            - 100.0
            - 100000.0  # entry
            + 55000.0
            - 55.0
            - half_carry  # first lot
            + 56000.0
            - 56.0
            - half_carry,  # second lot
            abs=0.01,
        )

    def test_partial_short_close_updates_margin(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0)
        position_id = engine.execute_signal("ETH-USD", "short", 10.0, 3000.0)["position_id"]

        trade = engine.close_position(position_id, 2900.0, quantity=4.0)

        assert trade is not None
        assert trade.quantity == pytest.approx(4.0)
        assert trade.pnl == pytest.approx(400.0)
        remaining = engine.get_open_positions()[0]
        assert remaining.quantity == pytest.approx(6.0)
        assert remaining.margin == pytest.approx(6.0 * 3000.0)
        summary = engine.get_summary()
        assert summary.cash == pytest.approx(118400.0)  # 130000 - 4*2900
        assert summary.margin_used == pytest.approx(18000.0)
        assert summary.total_pnl == pytest.approx(400.0)

    def test_quantity_at_least_position_closes_all(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0)
        position_id = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)["position_id"]

        trade = engine.close_position(position_id, 55000.0, quantity=5.0)

        assert trade is not None
        assert trade.quantity == pytest.approx(1.0)
        assert engine.get_open_positions() == []

    def test_invalid_partial_quantity_is_ignored(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0)
        position_id = engine.execute_signal("BTC-USD", "long", 1.0, 50000.0)["position_id"]

        assert engine.close_position(position_id, 55000.0, quantity=0.0) is None
        assert engine.close_position(position_id, 55000.0, quantity=-1.0) is None
        assert engine.close_position(position_id, 55000.0, quantity=float("nan")) is None
        assert len(engine.get_open_positions()) == 1
        assert engine.get_closed_trades() == []

    def test_stop_close_is_limited_by_volume_and_rest_exits_later(self) -> None:
        engine = PaperTradingEngine(initial_capital=1_000_000.0, max_volume_participation_pct=0.10)
        engine.execute_signal("BTC-USD", "long", 10.0, 50000.0, stop_loss=47000.0)

        first = engine.check_sl_tp("BTC-USD", high=51000.0, low=46000.0, open_price=50000.0, as_of=self.T0, volume=50.0)

        assert len(first) == 1
        assert first[0].quantity == pytest.approx(5.0)  # 10% of 50
        remaining = engine.get_open_positions()
        assert len(remaining) == 1
        assert remaining[0].quantity == pytest.approx(5.0)

        # Unknown volume on the next candle closes the remainder in full.
        second = engine.check_sl_tp(
            "BTC-USD",
            high=51000.0,
            low=46000.0,
            open_price=50000.0,
            as_of=self.T1,
            volume=0.0,
        )

        assert len(second) == 1
        assert second[0].quantity == pytest.approx(5.0)
        assert engine.get_open_positions() == []
        assert engine.get_summary().total_trades == 2

    def test_dust_volume_exit_is_a_no_op(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0, max_volume_participation_pct=0.10)
        engine.execute_signal("BTC-USD", "long", 1.0, 50000.0, stop_loss=47000.0)

        closed = engine.check_sl_tp(
            "BTC-USD",
            high=51000.0,
            low=46000.0,
            open_price=50000.0,
            as_of=self.T0,
            volume=1e-11,
        )

        assert closed == []
        assert len(engine.get_open_positions()) == 1

    def test_reversal_after_partial_close(self) -> None:
        engine = PaperTradingEngine(initial_capital=100000.0)
        position_id = engine.execute_signal("BTC-USD", "long", 2.0, 50000.0)["position_id"]
        engine.close_position(position_id, 52000.0, quantity=1.0)

        result = engine.execute_signal("BTC-USD", "short", 1.0, 51000.0)

        assert result["accepted"] is True
        assert result["reversal"] is True
        assert result["closed_trade"] is not None
        assert result["closed_trade"]["quantity"] == pytest.approx(1.0)
        positions = engine.get_open_positions()
        assert len(positions) == 1
        assert positions[0].side == "short"

    def test_snapshot_restore_preserves_entry_order_metadata(self) -> None:
        engine = PaperTradingEngine(initial_capital=200000.0, max_volume_participation_pct=0.10)
        engine.execute_signal("ETH-USD", "long", 1000.0, 100.0, volume=5000.0)
        snapshot = engine.snapshot()

        restored = PaperTradingEngine(initial_capital=200000.0)
        restored.restore_snapshot(snapshot)

        position = restored.get_open_positions()[0]
        assert position.quantity == pytest.approx(500.0)
        assert position.requested_quantity == pytest.approx(1000.0)
        assert position.entry_order_status == "partially_filled"


class TestAssetClassification:
    """Crypto is priced from Binance; everything else from Yahoo."""

    def test_mapped_crypto_symbol(self) -> None:
        assert is_crypto("BTC-USD") is True
        assert data_source_for("BTC-USD") == "binance"
        assert asset_type_for("BTC-USD") == "crypto"

    def test_equity_symbol(self) -> None:
        assert is_crypto("AAPL") is False
        assert data_source_for("AAPL") == "yahoo"
        assert asset_type_for("AAPL") == "stock"

    def test_crypto_pair_not_in_map_falls_back_to_yahoo(self) -> None:
        # ETH-BTC is a Binance pair; ETH-EUR is not in the canonical map.
        assert is_crypto("ETH-BTC") is True
        assert data_source_for("ETH-EUR") == "yahoo"
