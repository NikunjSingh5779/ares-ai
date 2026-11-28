"""LangGraph state definitions for the agent pipeline.

Shared state schema for the multi-agent pipeline. Each agent receives
a typed slice of this state and returns its typed output.

Per AGENT I/O CONTRACTS: All agent inputs and outputs are Pydantic
models validated on receipt.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class MarketAnalystOutput(BaseModel):
    """Output from the Market Analyst Agent."""

    confidence: float = Field(..., ge=0, le=100, description="Confidence score (0-100)")
    direction: str = Field(..., pattern="^(long|short|flat)$")
    bias: str = Field(..., pattern="^(bullish|bearish|neutral)$", description="Directional bias")
    setup: str = Field(..., description="Pattern or indicator trigger")
    entry_zone: str = Field(..., description="Entry zone or exact level")
    stop_loss: str = Field(..., description="Stop loss level")
    targets: list[str] = Field(..., description="Take profit targets (Target 1, Target 2, etc.)")
    invalidation: str = Field(..., description="What would prove this thesis wrong")
    confluence: str = Field(..., description="List of confirming factors")
    indicators: dict[str, Any] = Field(
        default_factory=dict,
        description="Technical indicator values",
    )
    rationale: str = Field(..., description="Explanation of the analysis")
    used_fallback: bool = Field(default=False, description="True if LLM failed and rule-based fallback was used")
    fallback_reason: str | None = Field(default=None, description="Reason for fallback if used")


class QuantOutput(BaseModel):
    """Output from the Quant Agent."""

    confidence: float = Field(..., ge=0, le=100)
    direction: str = Field(..., pattern="^(long|short|flat)$")
    expected_return: float | None = None
    strategy_name: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    rationale: str = Field(...)
    used_fallback: bool = Field(default=False, description="True if LLM failed and fallback was used")
    fallback_reason: str | None = Field(default=None, description="Reason for fallback if used")


class NewsInput(BaseModel):
    """Input for the News Agent."""

    symbol: str = Field(..., description="Ticker symbol (e.g. BTC-USD, AAPL)")


class NewsOutput(BaseModel):
    """Output from the News Agent."""

    sentiment: float | None = None
    key_events: list[str] = Field(default_factory=list)
    impact_scores: dict[str, float] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list)
    rationale: str = Field(...)


class RiskOutput(BaseModel):
    """Output from the Risk Agent."""

    approved: bool = False
    max_position_size: float | None = None
    stop_loss: float | None = None
    risk_score: float = Field(..., ge=0, le=100)
    reasons: list[str] = Field(default_factory=list)
    rationale: str = Field(...)


class ConsensusOutput(BaseModel):
    """Output from the Consensus Engine."""

    approved: bool = False
    composite_confidence: float = Field(..., ge=0, le=100)
    agreement_metrics: dict[str, Any] = Field(default_factory=dict)
    rationale: str = Field(...)


class ExecutionOutput(BaseModel):
    """Output from the Execution Agent."""

    executed: bool = False
    order_id: str | None = None
    fill_price: float | None = None
    filled_quantity: float | None = None
    rationale: str = Field(...)


class JournalOutput(BaseModel):
    """Output from the Journal Agent."""

    entry_id: str | None = None
    mistakes: list[str] = Field(default_factory=list)
    lessons: list[str] = Field(default_factory=list)
    rationale: str = Field(...)


class ReflectionOutput(BaseModel):
    """Output from the Reflection Agent."""

    evaluation: str = Field(...)
    confidence_accuracy: float = Field(..., ge=0, le=100)
    improvement_suggestions: list[str] = Field(default_factory=list)
    knowledge_updates: list[str] = Field(default_factory=list)


class MemoryOutput(BaseModel):
    """Output from the Memory Agent."""

    relevant_memories: list[dict[str, Any]] = Field(default_factory=list)
    rolling_memory: list[dict[str, Any]] = Field(default_factory=list)
    consolidated: bool = False
    rationale: str = Field(...)


class VisionOutput(BaseModel):
    """Output from the Vision Agent (advisory, non-blocking)."""

    chart_pattern: str | None = None
    confidence: float = Field(default=0.0, ge=0, le=100)
    support_levels: list[float] = Field(default_factory=list)
    resistance_levels: list[float] = Field(default_factory=list)
    available: bool = True  # False when model is unreachable
    fallback_model: str | None = None  # Fallback model used when primary unavailable
    rationale: str = Field(...)


class KronosOutput(BaseModel):
    """Output from the Kronos Market Predictor Agent.

    Provides ML-powered OHLCV price predictions using the Kronos foundation model.
    """

    confidence: float = Field(..., ge=0, le=100, description="Confidence score (0-100)")
    direction: str = Field(default="flat", pattern="^(long|short|flat)$")
    bias: str = Field(default="neutral", pattern="^(bullish|bearish|neutral)$", description="Predicted trend bias")
    predicted_prices: list[float] = Field(default_factory=list, description="Predicted future close prices")
    predicted_change_pct: float = Field(default=0.0, description="Predicted price change percentage")
    predicted_range_pct: float = Field(default=0.0, description="Predicted price range as % of current price")
    current_price: float = Field(default=0.0, description="Current/recent price")
    model_used: str = Field(default="", description="Model identifier or 'trend_fallback'/'none'")
    rationale: str = Field(default="", description="Explanation of the prediction")


class PipelineStatus(BaseModel):
    """Tracks which agents have been executed and their results."""

    current_node: str = ""
    completed_nodes: list[str] = Field(default_factory=list)
    failed_nodes: list[str] = Field(default_factory=list)
    skipped_nodes: list[str] = Field(default_factory=list)
    start_time: str | None = None
    end_time: str | None = None

    @property
    def all_completed(self) -> bool:
        return len(self.failed_nodes) == 0 and len(self.completed_nodes) > 0


def _merge_pipeline_status(a: PipelineStatus, b: PipelineStatus) -> PipelineStatus:
    """Merge concurrent PipelineStatus updates from parallel graph branches.

    During fan-out (e.g. market_analyst and vision running in parallel),
    both nodes may return a pipeline_status update in the same super-step.
    This reducer merges them safely by combining completed/failed/skipped
    lists and taking the latest current_node.
    """
    return PipelineStatus(
        current_node=b.current_node or a.current_node,
        completed_nodes=list(set(a.completed_nodes + b.completed_nodes)),
        failed_nodes=list(set(a.failed_nodes + b.failed_nodes)),
        skipped_nodes=list(set(a.skipped_nodes + b.skipped_nodes)),
        start_time=a.start_time or b.start_time,
        end_time=b.end_time or a.end_time,
    )


def _merge_dicts(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Merge two dicts from parallel graph branches (shallow merge, b wins on conflict)."""
    return {**a, **b}


def _merge_lists(a: list[Any], b: list[Any]) -> list[Any]:
    """Concatenate two lists from parallel graph branches."""
    return a + b


class AgentState(BaseModel):
    """Shared state for the LangGraph agent pipeline.

    Tracks all agent outputs, pipeline progress, and error information.
    Updated as the pipeline executes node by node.
    """

    # Input
    request_id: str = ""
    session_id: str = ""
    symbol: str = ""
    request: str = ""
    request_type: str = "analysis"
    # Candle interval used when the supervisor has to load market data.
    interval: str = "1d"
    # When false, the graph stops after risk and never executes a trade.
    # ``/signal`` uses this to mint a signed approval for ``POST /execute``.
    execute_trades: bool = True
    candles: list[Any] | None = None
    # Process-local deadline in monotonic seconds. The supervisor checks it
    # before starting another LLM stage; it is excluded from API serialization.
    deadline_monotonic: float | None = Field(default=None, exclude=True, repr=False)

    # Agent outputs (populated as pipeline executes)
    market_analyst: MarketAnalystOutput | None = None
    quant: QuantOutput | None = None
    news: NewsOutput | None = None
    vision: VisionOutput | None = None
    consensus: ConsensusOutput | None = None
    risk: RiskOutput | None = None
    execution: ExecutionOutput | None = None
    journal: JournalOutput | None = None
    reflection: ReflectionOutput | None = None
    memory: MemoryOutput | None = None
    kronos: KronosOutput | None = None

    # Pipeline metadata
    pipeline_status: PipelineStatus = Field(default_factory=PipelineStatus)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    model_chain_used: dict[str, list[str]] = Field(default_factory=dict)
    degraded: bool = False
    total_latency_ms: int = 0
    agent_latencies: dict[str, int] = Field(default_factory=dict)
    rolling_memory: list[dict[str, Any]] = Field(default_factory=list)
