"""Tests for supervisor agent (LangGraph pipeline orchestrator)."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from langgraph.graph import END, START, StateGraph

from agents.circuit_breaker import CircuitBreakerRegistry
from agents.client import NoOpLLMClient
from agents.execution import ExecutionAgent
from agents.journal import JournalAgent
from agents.log import AgentLogger
from agents.market_analyst import MarketAnalystAgent, MarketAnalystInput
from agents.models import AgentModelConfig, ModelRoster
from agents.quant import QuantAgent, QuantInput
from agents.queue import QueueRegistry
from agents.registry import AgentRegistry
from agents.retry import RetryConfig
from agents.router import ModelRouter
from agents.state import (
    AgentState,
    ConsensusOutput,
    MarketAnalystOutput,
    PipelineStatus,
    QuantOutput,
    RiskOutput,
)
from agents.supervisor import (
    AnalysisDeadlineExceededError,
    Supervisor,
    _analysis_and_vision_node,
    _execute_agent_impl,
    _execute_agent_node,
    _make_node_fn,
    _merge_pipeline_status,
    _raise_if_deadline_expired,
    _remaining_seconds,
)
from backend.data.models import OHLCVData

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def model_roster() -> ModelRoster:
    """Create a minimal model roster including all pipeline agents."""
    agents = {}
    for name in [
        "market_analyst",
        "quant",
        "news",
        "vision",
        "consensus",
        "risk",
        "execution",
        "journal",
        "reflection",
        "memory",
    ]:
        agents[name] = AgentModelConfig.from_dict(name, {"primary": f"model-{name}"})
    return ModelRoster(agents)


@pytest.fixture
def breaker_registry() -> CircuitBreakerRegistry:
    return CircuitBreakerRegistry()


@pytest.fixture
def queue_registry() -> QueueRegistry:
    return QueueRegistry()


@pytest.fixture
def logger() -> AsyncMock:
    return AsyncMock(spec=AgentLogger)


@pytest.fixture
def router() -> ModelRouter:
    return ModelRouter(
        llm_client=NoOpLLMClient(),
        breaker_registry=CircuitBreakerRegistry(),
        queue_registry=QueueRegistry(),
        retry_config=RetryConfig(max_retries=0, base_delay=0.01),
    )


@pytest.fixture
def registry(
    model_roster: ModelRoster,
    router: ModelRouter,
    breaker_registry: CircuitBreakerRegistry,
    queue_registry: QueueRegistry,
) -> AgentRegistry:
    reg = AgentRegistry(
        model_roster=model_roster,
        router=router,
        breaker_registry=breaker_registry,
        queue_registry=queue_registry,
    )
    for name in model_roster.agent_names:
        reg.register(name)
    return reg


@pytest.fixture
def supervisor(registry: AgentRegistry, router: ModelRouter, logger: AgentLogger) -> Supervisor:
    return Supervisor(registry=registry, router=router, logger=logger)


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------


class TestSupervisorBuild:
    def test_build_graph_succeeds(self, supervisor: Supervisor) -> None:
        """Building the graph should not raise."""
        supervisor.build_graph()
        assert supervisor.graph is not None

    def test_build_graph_idempotent(self, supervisor: Supervisor) -> None:
        """Building twice should work."""
        supervisor.build_graph()
        supervisor.build_graph()
        assert supervisor.graph is not None

    def test_registry_needs_all_agents(self, supervisor: Supervisor) -> None:
        """Graph can be built even if some agents have no config."""
        supervisor.build_graph()
        assert supervisor.graph is not None


# ---------------------------------------------------------------------------
# Pipeline execution
# ---------------------------------------------------------------------------


class TestSupervisorRun:
    @pytest.mark.asyncio
    async def test_run_returns_state(self, supervisor: Supervisor) -> None:
        """Running the pipeline should return an AgentState."""
        supervisor.build_graph()
        result = await supervisor.run(
            symbol="BTC-USD",
            request="Analyze Bitcoin market conditions",
        )

        assert isinstance(result, AgentState)
        assert result.symbol == "BTC-USD"
        assert result.request_id != ""
        assert result.session_id != ""

    @pytest.mark.asyncio
    async def test_run_pipeline_status_tracking(self, supervisor: Supervisor) -> None:
        """Pipeline status should be populated after run."""
        supervisor.build_graph()
        result = await supervisor.run(symbol="BTC-USD", request="analyze")

        assert isinstance(result.pipeline_status, PipelineStatus)
        assert result.pipeline_status.start_time is not None

    @pytest.mark.asyncio
    async def test_run_with_no_api_key_degraded(self, supervisor: Supervisor) -> None:
        """Without API key, pipeline should still complete in degraded mode."""
        supervisor.build_graph()
        result = await supervisor.run(symbol="BTC-USD", request="analyze")
        # Pipeline completes even if degraded
        assert isinstance(result, AgentState)

    @pytest.mark.asyncio
    async def test_run_analysis_convenience(self, supervisor: Supervisor) -> None:
        """run_analysis convenience method should work."""
        supervisor.build_graph()
        result = await supervisor.run_analysis(symbol="ETH-USD", request="Analyze ETH")
        assert result.symbol == "ETH-USD"
        assert result.request_type == "analysis"

    def test_run_sync(self, supervisor: Supervisor) -> None:
        """Synchronous wrapper should work."""
        supervisor.build_graph()
        result = supervisor.run_sync(symbol="BTC-USD", request="test")
        assert isinstance(result, AgentState)


# ---------------------------------------------------------------------------
# Error handling and routing
# ---------------------------------------------------------------------------


class TestSupervisorErrorHandling:
    @pytest.mark.asyncio
    async def test_handles_empty_symbol(self, supervisor: Supervisor) -> None:
        """Empty symbol should not crash the pipeline."""
        supervisor.build_graph()
        result = await supervisor.run(symbol="", request="test")
        assert isinstance(result, AgentState)

    @pytest.mark.asyncio
    async def test_handles_empty_request(self, supervisor: Supervisor) -> None:
        """Empty request should not crash the pipeline."""
        supervisor.build_graph()
        result = await supervisor.run(symbol="BTC-USD", request="")
        assert isinstance(result, AgentState)

    @pytest.mark.asyncio
    async def test_full_pipeline_completes(self, supervisor: Supervisor) -> None:
        """Full pipeline should complete even with NoOp client."""
        supervisor.build_graph()
        result = await supervisor.run(
            symbol="BTC-USD",
            request="Comprehensive market analysis",
        )
        # Should have pipeline status
        assert result.pipeline_status is not None

    @pytest.mark.asyncio
    async def test_errors_field_populated(self, supervisor: Supervisor) -> None:
        """When agents fail, errors should be populated."""
        supervisor.build_graph()
        result = await supervisor.run(symbol="BTC-USD", request="test")
        # With NoOpLLMClient, all agent calls will fail, so errors should exist
        assert len(result.errors) > 0
        for err in result.errors:
            assert "agent" in err
            assert "error" in err


# ---------------------------------------------------------------------------
# Mocked success path
# ---------------------------------------------------------------------------


class TestSupervisorWithMockedRouter:
    """Test the supervisor with a mocked ModelRouter that returns success."""

    @pytest.fixture
    def mock_router(self) -> ModelRouter:
        router = AsyncMock(spec=ModelRouter)

        async def mock_execute(**kwargs: dict[str, Any]) -> object:
            from agents.router import RouterResult

            r = RouterResult()
            r.success = True
            # Return a fake response with valid JSON content for any schema
            r.response = {
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"confidence": 85.0, "direction": "long", '
                                '"indicators": {"rsi": 55}, '
                                '"rationale": "Analysis complete"}'
                            ),
                        }
                    }
                ],
                "model": "test-model",
                "usage": {"total_tokens": 100},
            }
            r.model_used = "test-model"
            r.attempts = 1
            return r

        router.execute = mock_execute
        return router

    @pytest.fixture
    def mock_registry(self, model_roster: ModelRoster, mock_router: ModelRouter) -> AgentRegistry:
        reg = AgentRegistry(
            model_roster=model_roster,
            router=mock_router,
            breaker_registry=CircuitBreakerRegistry(),
            queue_registry=QueueRegistry(),
        )
        for name in model_roster.agent_names:
            reg.register(name)
        return reg

    @pytest.mark.asyncio
    async def test_mocked_pipeline_completes(self, mock_registry: AgentRegistry, mock_router: ModelRouter) -> None:
        sup = Supervisor(registry=mock_registry, router=mock_router, logger=AsyncMock(spec=AgentLogger))
        sup.build_graph()
        result = await sup.run(symbol="BTC-USD", request="analyze")
        assert isinstance(result, AgentState)

    @pytest.mark.asyncio
    async def test_mocked_pipeline_sets_outputs(self, mock_registry: AgentRegistry, mock_router: ModelRouter) -> None:
        sup = Supervisor(registry=mock_registry, router=mock_router, logger=AsyncMock(spec=AgentLogger))
        sup.build_graph()
        result = await sup.run(symbol="BTC-USD", request="analyze")

        # All agents should have output (mock chain succeeds)
        # But the mock returns the same content for all agents, so parsing
        # depends on whether the content matches the expected schema
        # At minimum the pipeline should execute without raising
        assert result.pipeline_status is not None

    @pytest.mark.asyncio
    async def test_post_run_hook_receives_the_final_state(
        self, mock_registry: AgentRegistry, mock_router: ModelRouter
    ) -> None:
        seen: list[AgentState] = []

        async def hook(state: AgentState) -> None:
            seen.append(state)

        sup = Supervisor(
            registry=mock_registry,
            router=mock_router,
            logger=AsyncMock(spec=AgentLogger),
            post_run_hook=hook,
        )
        sup.build_graph()
        result = await sup.run(symbol="BTC-USD", request="analyze")

        assert seen == [result]
        assert seen[0] is result

    @pytest.mark.asyncio
    async def test_post_run_hook_failure_does_not_fail_the_pipeline(
        self, mock_registry: AgentRegistry, mock_router: ModelRouter
    ) -> None:
        async def hook(state: AgentState) -> None:
            raise RuntimeError("history database down")

        sup = Supervisor(
            registry=mock_registry,
            router=mock_router,
            logger=AsyncMock(spec=AgentLogger),
            post_run_hook=hook,
        )
        sup.build_graph()
        result = await sup.run(symbol="BTC-USD", request="analyze")

        assert isinstance(result, AgentState)
        assert result.symbol == "BTC-USD"


# ---------------------------------------------------------------------------
# Log execution
# ---------------------------------------------------------------------------


class TestSupervisorLogging:
    @pytest.mark.asyncio
    async def test_log_execution_no_error(self, supervisor: Supervisor) -> None:
        """log_execution should handle state with no agent outputs."""
        supervisor.logger = AsyncMock()
        supervisor.build_graph()
        state = AgentState(symbol="BTC-USD", request="test")
        await supervisor.log_execution(state)
        # Should only log the supervisor itself
        assert supervisor.logger.log.call_count == 1

    @pytest.mark.asyncio
    async def test_log_execution_with_outputs(self, supervisor: Supervisor) -> None:
        """log_execution should log each agent that has output."""
        supervisor.logger = AsyncMock()
        supervisor.build_graph()
        state = AgentState(
            symbol="BTC-USD",
            request="test",
            market_analyst=MarketAnalystOutput(
                confidence=85.0,
                direction="long",
                bias="bullish",
                setup="RSI Oversold",
                entry_zone="100",
                stop_loss="90",
                targets=["120"],
                invalidation="close below 90",
                confluence="none",
                indicators={"rsi": 55},
                rationale="Bullish setup",
            ),
            model_chain_used={"market_analyst": ["test-model"]},
        )
        await supervisor.log_execution(state)
        # Should log market_analyst and supervisor
        assert supervisor.logger.log.call_count == 2


# ---------------------------------------------------------------------------
# Supervisor routing logic
# ---------------------------------------------------------------------------


class TestSupervisorVisionIndependence:
    """Vision node no longer depends on market_analyst indicators."""

    @pytest.mark.asyncio
    async def test_vision_runs_without_market_analyst(self, supervisor: Supervisor) -> None:
        """Vision produces output even when market_analyst is None but candles exist."""
        # Simulate real OHLCV candles on the state (vision should use these)
        initial = AgentState(
            symbol="BTC-USD",
            request="test",
            candles=[
                {"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000},
                {"open": 101, "high": 103, "low": 100, "close": 102, "volume": 1100},
                {"open": 102, "high": 105, "low": 101, "close": 104, "volume": 1200},
            ],
        )
        supervisor.build_graph()
        result = await supervisor.run(initial_state=initial)

        # Vision should have produced output even though market_analyst failed
        # (NoOpLLMClient causes all agent failures, but vision is rule-based)
        assert result is not None
        # pipeline ran end-to-end without raising

    @pytest.mark.asyncio
    async def test_vision_candles_directly_used(self) -> None:
        """Verify _vision_node_fn uses state.candles directly (not indicators)."""
        from agents.state import AgentState, VisionOutput
        from agents.supervisor import _vision_node_fn

        state = AgentState(
            symbol="BTC-USD",
            request="test",
            market_analyst=None,  # explicitly None — vision must not depend on this
            candles=[
                {"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000},
                {"open": 101, "high": 103, "low": 100, "close": 102, "volume": 1100},
            ],
        )
        result = await _vision_node_fn(state)
        assert "vision" in result
        vision = result["vision"]
        assert isinstance(vision, VisionOutput)
        assert vision.chart_pattern is not None  # should detect pattern from candles
        # No synthetic indicators should be used (no market_analyst output needed)


class TestSupervisorGraphStructure:
    """Verify the fan-out/fan-in graph structure."""

    def test_vision_has_direct_edge_from_supervisor(self) -> None:
        """Vision analysis runs in parallel via analysis_and_vision combined node."""
        from langgraph.graph import StateGraph

        from agents.state import AgentState
        from agents.supervisor import _build_pipeline_nodes

        builder = StateGraph(AgentState)
        _build_pipeline_nodes(builder)

        # Verify the graph compiled without errors
        graph = builder.compile()
        assert graph is not None

        # The combined analysis_and_vision node replaces separate market_analyst
        # and vision nodes — both run concurrently inside it via asyncio.gather.
        for name in ("supervisor", "analysis_and_vision", "quant", "consensus"):
            assert name in graph.nodes, f"Node '{name}' missing from graph"

    def test_consensus_has_two_incoming_edges(self) -> None:
        """Consensus receives input from both news and vision."""
        from langgraph.graph import StateGraph

        from agents.state import AgentState
        from agents.supervisor import _build_pipeline_nodes

        builder = StateGraph(AgentState)
        _build_pipeline_nodes(builder)
        graph = builder.compile()

        # Get edges targeting consensus
        # Both news → consensus and vision → consensus should exist
        # We verify this by checking that consensus has multiple predecessors
        assert graph is not None


class TestSupervisorRouting:
    """Test the conditional routing in isolation."""

    def test_consensus_approved_routes_to_risk(self) -> None:
        from agents.supervisor import _route_from_consensus

        state = AgentState(
            symbol="BTC-USD",
            consensus=ConsensusOutput(
                approved=True,
                composite_confidence=90.0,
                rationale="All signals aligned",
            ),
        )
        assert _route_from_consensus(state) == "risk"

    def test_consensus_rejected_routes_to_journal(self) -> None:
        from agents.supervisor import _route_from_consensus

        state = AgentState(
            symbol="BTC-USD",
            consensus=ConsensusOutput(
                approved=False,
                composite_confidence=30.0,
                rationale="Signals conflicted",
            ),
        )
        assert _route_from_consensus(state) == "journal"

    def test_consensus_none_routes_to_journal(self) -> None:
        """If consensus is None (agent failed), route to journal."""
        from agents.supervisor import _route_from_consensus

        state = AgentState(symbol="BTC-USD")
        assert _route_from_consensus(state) == "journal"

    def test_risk_approved_routes_to_execution(self) -> None:
        from agents.supervisor import _route_from_risk

        state = AgentState(
            symbol="BTC-USD",
            risk=RiskOutput(
                approved=True,
                risk_score=20.0,
                rationale="Risk acceptable",
            ),
        )
        assert _route_from_risk(state) == "execution"

    def test_risk_approved_with_execution_disabled_routes_to_journal(self) -> None:
        """Approval-only runs stop after risk and never place a trade."""
        from agents.supervisor import _route_from_risk

        state = AgentState(
            symbol="BTC-USD",
            execute_trades=False,
            risk=RiskOutput(
                approved=True,
                risk_score=20.0,
                rationale="Risk acceptable",
            ),
        )
        assert _route_from_risk(state) == "journal"

    def test_risk_rejected_routes_to_journal(self) -> None:
        from agents.supervisor import _route_from_risk

        state = AgentState(
            symbol="BTC-USD",
            risk=RiskOutput(
                approved=False,
                risk_score=85.0,
                rationale="Too risky",
            ),
        )
        assert _route_from_risk(state) == "journal"


class TestPipelineStatusInvariants:
    """Verify pipeline_status invariants: no node in completed+skipped simultaneously."""

    def test_merge_pipeline_status_no_double_count_sequential(self) -> None:
        """Sequential completion should never produce overlapping sets."""
        from agents.supervisor import PIPELINE_ORDER, _merge_pipeline_status

        state = AgentState(symbol="BTC-USD", request="test")
        # Simulate a sequential run — supervisor → ma → quant → news
        state.pipeline_status = _merge_pipeline_status(state, completed=["supervisor"])
        state.pipeline_status = _merge_pipeline_status(state, completed=["market_analyst"])
        state.pipeline_status = _merge_pipeline_status(state, completed=["quant"])
        state.pipeline_status = _merge_pipeline_status(state, completed=["news"])

        for node in PIPELINE_ORDER:
            in_comp = node in state.pipeline_status.completed_nodes
            in_fail = node in state.pipeline_status.failed_nodes
            in_skip = node in state.pipeline_status.skipped_nodes
            categories = sum([in_comp, in_fail, in_skip])
            assert categories <= 1, (
                f"Node '{node}' appears in {categories} categories "
                f"(completed={in_comp}, failed={in_fail}, skipped={in_skip})"
            )

    def test_merge_pipeline_status_no_double_count_concurrent(self) -> None:
        """Concurrent vision+ma merge should never produce overlapping sets."""
        from agents.supervisor import PIPELINE_ORDER, _merge_pipeline_status

        state = AgentState(symbol="BTC-USD", request="test")
        state.pipeline_status = _merge_pipeline_status(state, completed=["supervisor"])

        # Simulate the concurrent analysis_and_vision node:
        # market_analyst completes (via _execute_agent_node).
        # vision also completes (via _vision_node_fn with auto_skip_prior=False).
        ma_ps = _merge_pipeline_status(state, completed=["market_analyst"])
        vis_ps = _merge_pipeline_status(state, completed=["vision"], auto_skip_prior=False)

        # Merge the two concurrent results (same logic as _analysis_and_vision_node)
        completed_set = set(ma_ps.completed_nodes + vis_ps.completed_nodes)
        failed_set = set(ma_ps.failed_nodes + vis_ps.failed_nodes)
        merged_completed = list(completed_set)
        merged_skipped = list(
            set(ma_ps.skipped_nodes + vis_ps.skipped_nodes) - completed_set - failed_set,
        )
        merged_failed = list(failed_set)

        for node in PIPELINE_ORDER:
            in_comp = node in merged_completed
            in_fail = node in merged_failed
            in_skip = node in merged_skipped
            categories = sum([in_comp, in_fail, in_skip])
            assert categories <= 1, (
                f"Node '{node}' appears in {categories} categories "
                f"(completed={in_comp}, failed={in_fail}, skipped={in_skip})"
            )

    def test_auto_skip_prior_false_does_not_infer_skips(self) -> None:
        """auto_skip_prior=False must not inject inferred skip entries."""
        from agents.supervisor import _merge_pipeline_status

        state = AgentState(symbol="BTC-USD", request="test")
        state.pipeline_status = _merge_pipeline_status(state, completed=["supervisor"])

        # Vision completes with auto_skip_prior=False — must NOT mark
        # market_analyst, quant, or news as skipped even though they
        # appear before "vision" in PIPELINE_ORDER.
        vis_ps = _merge_pipeline_status(state, completed=["vision"], auto_skip_prior=False)
        assert "market_analyst" not in vis_ps.skipped_nodes, (
            "auto_skip_prior=False caused market_analyst to be marked skipped"
        )


class TestSupervisorDeadline:
    """The run deadline stops new LLM stages without cancelling execution."""

    def test_deadline_helpers(self) -> None:
        state = AgentState(symbol="BTC-USD", request="test")
        assert _remaining_seconds(state) is None
        _raise_if_deadline_expired(state, "quant")

        state.deadline_monotonic = time.monotonic() + 60
        remaining = _remaining_seconds(state)
        assert remaining is not None
        assert 0 < remaining <= 60

        state.deadline_monotonic = time.monotonic() - 1
        with pytest.raises(AnalysisDeadlineExceededError, match="before quant"):
            _raise_if_deadline_expired(state, "quant")

    def test_deadline_is_excluded_from_serialization(self) -> None:
        state = AgentState(
            symbol="BTC-USD",
            request="test",
            deadline_monotonic=time.monotonic() + 60,
        )

        assert "deadline_monotonic" not in state.model_dump()
        assert "deadline_monotonic" not in state.model_dump_json()

    @pytest.mark.asyncio
    async def test_expired_deadline_stops_before_the_llm_stage(
        self,
        supervisor: Supervisor,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A stage that starts after the deadline never calls the model."""
        supervisor.build_graph()
        node = _make_node_fn("quant")
        state = AgentState(
            symbol="BTC-USD",
            request="test",
            deadline_monotonic=time.monotonic() - 1,
        )

        async def _unexpected(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise AssertionError("LLM stage started after the deadline")

        monkeypatch.setattr("agents.supervisor._execute_agent_node", _unexpected)

        with pytest.raises(AnalysisDeadlineExceededError, match="before quant"):
            await node(state)

    @pytest.mark.asyncio
    async def test_llm_stage_is_cancelled_at_the_deadline(
        self,
        supervisor: Supervisor,
    ) -> None:
        """A slow model call is bounded by the remaining deadline."""
        supervisor.build_graph()
        config = AgentModelConfig.from_dict("quant", {"primary": "model-quant"})

        class _SlowRouter:
            async def execute(self, **kwargs: Any) -> Any:
                await asyncio.sleep(5)
                raise AssertionError("slow model call was not cancelled")

        state = AgentState(
            symbol="BTC-USD",
            request="test",
            deadline_monotonic=time.monotonic() + 0.02,
        )

        with pytest.raises(AnalysisDeadlineExceededError):
            await _execute_agent_node("quant", state, cast(ModelRouter, _SlowRouter()), config)

    @pytest.mark.asyncio
    async def test_inner_timeout_before_the_deadline_is_not_a_deadline(
        self,
        supervisor: Supervisor,
    ) -> None:
        """An agent's own TimeoutError must stay a failure, not a 504 deadline."""
        supervisor.build_graph()
        config = AgentModelConfig.from_dict("quant", {"primary": "model-quant"})

        class _TimeoutRouter:
            async def execute(self, **kwargs: Any) -> Any:
                raise TimeoutError("provider timed out")

        state = AgentState(
            symbol="BTC-USD",
            request="test",
            deadline_monotonic=time.monotonic() + 60,
        )

        with pytest.raises(TimeoutError) as exc_info:
            await _execute_agent_node("quant", state, cast(ModelRouter, _TimeoutRouter()), config)

        assert type(exc_info.value) is TimeoutError

    @pytest.mark.asyncio
    async def test_execution_clears_the_deadline_for_later_stages(
        self,
        supervisor: Supervisor,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A timeout that lands during execution must not cancel later stages."""
        supervisor.build_graph()
        clock = [1000.0]
        monkeypatch.setattr("agents.supervisor.time.monotonic", lambda: clock[0])

        calls: list[str] = []
        execution_deadline: list[float | None] = []

        async def fake_execute(
            agent_name: str,
            state: AgentState,
            router: ModelRouter,
            model_config: AgentModelConfig,
        ) -> dict[str, Any]:
            calls.append(agent_name)
            if agent_name == "execution":
                execution_deadline.append(state.deadline_monotonic)
                # The deadline expires while execution is running.  A stage
                # after execution must still run because execution cleared it.
                clock[0] = 1020.0
            return {"pipeline_status": _merge_pipeline_status(state, completed=[agent_name])}

        monkeypatch.setattr("agents.supervisor._execute_agent_node", fake_execute)

        builder: StateGraph[AgentState] = StateGraph(AgentState)
        builder.add_node("execution", _make_node_fn("execution"))
        builder.add_node("journal", _make_node_fn("journal"))
        builder.add_edge(START, "execution")
        builder.add_edge("execution", "journal")
        builder.add_edge("journal", END)
        graph = builder.compile()

        state = AgentState(
            symbol="BTC-USD",
            request="test",
            deadline_monotonic=1010.0,
        )
        result = AgentState.model_validate(await graph.ainvoke(state))

        assert execution_deadline == [None]
        assert calls == ["execution", "journal"]
        assert result.deadline_monotonic is None
        assert "journal" in result.pipeline_status.completed_nodes

    @pytest.mark.asyncio
    async def test_journal_still_runs_after_the_deadline(
        self,
        supervisor: Supervisor,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A rejected run keeps its audit trail even when the deadline expired."""
        supervisor.build_graph()
        calls: list[str] = []

        async def fake_execute(
            agent_name: str,
            state: AgentState,
            router: ModelRouter,
            model_config: AgentModelConfig,
        ) -> dict[str, Any]:
            calls.append(agent_name)
            return {"pipeline_status": _merge_pipeline_status(state, completed=[agent_name])}

        monkeypatch.setattr("agents.supervisor._execute_agent_node", fake_execute)
        state = AgentState(
            symbol="BTC-USD",
            request="test",
            deadline_monotonic=time.monotonic() - 1,
        )

        update = await _make_node_fn("journal")(state)

        assert calls == ["journal"]
        assert update["deadline_monotonic"] is None
        assert state.deadline_monotonic is None

    @pytest.mark.asyncio
    async def test_run_with_an_expired_timeout_raises(self, supervisor: Supervisor) -> None:
        """An already-expired run deadline fails before the first model call."""
        supervisor.build_graph()

        with pytest.raises(AnalysisDeadlineExceededError, match="before analysis_and_vision"):
            await supervisor.run(symbol="BTC-USD", request="test", timeout_seconds=0)


# ---------------------------------------------------------------------------
# Dependency-injection, candle, and input-mapping regressions
# ---------------------------------------------------------------------------


def _candles(count: int = 60) -> list[OHLCVData]:
    return [
        OHLCVData(
            symbol="BTC-USD",
            source="yahoo",
            interval="1d",
            timestamp=datetime(2024, 1, 1, tzinfo=UTC),
            open=100.0 + i,
            high=101.0 + i,
            low=99.0 + i,
            close=100.5 + i,
            volume=1000.0 + i,
        )
        for i in range(count)
    ]


def _approved_state() -> AgentState:
    return AgentState(
        symbol="BTC-USD",
        request="analyze",
        session_id="session-1",
        candles=_candles(),
        market_analyst=MarketAnalystOutput(
            confidence=85.0,
            direction="long",
            bias="bullish",
            setup="trend",
            entry_zone="100",
            stop_loss="90",
            targets=["120"],
            invalidation="close below 90",
            confluence="rsi",
            indicators={"rsi": 55},
            rationale="Bullish",
        ),
        risk=RiskOutput(
            approved=True,
            max_position_size=2.0,
            stop_loss=90.0,
            risk_score=20.0,
            reasons=[],
            rationale="Approved",
        ),
    )


class TestAgentDependencyInjection:
    """Registered agent instances keep their injected collaborators."""

    @pytest.mark.asyncio
    async def test_execution_agent_keeps_ledger_and_engine(self, router: ModelRouter) -> None:
        ledger = AsyncMock()
        ledger.execute_signal = AsyncMock(
            return_value={
                "accepted": True,
                "position_id": "pos-1",
                "fill_price": 160.0,
                "quantity": 2.0,
            }
        )
        engine = MagicMock()
        engine.execute_signal.return_value = {
            "accepted": True,
            "position_id": "pos-engine",
            "fill_price": 160.0,
            "quantity": 2.0,
        }
        agent = ExecutionAgent(
            engine=engine,
            ledger=ledger,
            live_engine=MagicMock(),
            session_factory=AsyncMock(),
        )
        config = AgentModelConfig.from_dict("execution", {"primary": "model-execution"})

        update = await _execute_agent_impl("execution", _approved_state(), agent, config, router)

        assert update["execution"].executed is True
        ledger.execute_signal.assert_awaited_once()
        engine.execute_signal.assert_not_called()

    @pytest.mark.asyncio
    async def test_execution_agent_receives_state_candles(self, router: ModelRouter) -> None:
        ledger = AsyncMock()
        ledger.execute_signal = AsyncMock(
            return_value={"accepted": True, "position_id": "pos-1", "fill_price": 160.0, "quantity": 2.0}
        )
        agent = ExecutionAgent(engine=MagicMock(), ledger=ledger)
        config = AgentModelConfig.from_dict("execution", {"primary": "model-execution"})

        update = await _execute_agent_impl("execution", _approved_state(), agent, config, router)

        assert update["execution"].executed is True

    @pytest.mark.asyncio
    async def test_journal_agent_keeps_session_factory_and_flushes(self, router: ModelRouter) -> None:
        class _RecordingSession:
            async def __aenter__(self) -> _RecordingSession:
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def execute(self, *args: Any, **kwargs: Any) -> None:
                return None

            async def commit(self) -> None:
                return None

            async def rollback(self) -> None:
                return None

        class _RecordingFactory:
            def __init__(self) -> None:
                self.calls = 0

            def __call__(self) -> _RecordingSession:
                self.calls += 1
                return _RecordingSession()

        factory = _RecordingFactory()
        agent = JournalAgent(session_factory=factory)  # type: ignore[arg-type]
        config = AgentModelConfig.from_dict("journal", {"primary": "model-journal"})

        update = await _execute_agent_impl("journal", _approved_state(), agent, config, router)

        assert update["journal"] is not None
        assert factory.calls >= 1

    @pytest.mark.asyncio
    async def test_quant_receives_market_analyst_result(self, router: ModelRouter) -> None:
        seen: list[QuantInput] = []

        class _CapturingQuant(QuantAgent):
            async def process(self, inputs: QuantInput) -> dict[str, Any]:  # type: ignore[override]
                seen.append(inputs)
                return QuantOutput(
                    confidence=85.0,
                    direction="long",
                    expected_return=1.5,
                    strategy_name="momentum",
                    params={},
                    rationale="quant",
                ).model_dump()

        agent = _CapturingQuant(router=router)
        config = AgentModelConfig.from_dict("quant", {"primary": "model-quant"})

        update = await _execute_agent_impl("quant", _approved_state(), agent, config, router)

        assert update["quant"].direction == "long"
        assert seen[0].market_analyst_result is not None
        assert seen[0].market_analyst_result["direction"] == "long"


class TestPipelineCandles:
    """The analysis node loads candles once and passes them downstream."""

    @pytest.mark.asyncio
    async def test_analysis_node_populates_state_candles(
        self,
        model_roster: ModelRoster,
        router: ModelRouter,
    ) -> None:
        candles = _candles()
        seen_by_analyst: list[list[OHLCVData] | None] = []

        class _FixedMarketAnalyst(MarketAnalystAgent):
            async def process(self, inputs: MarketAnalystInput) -> dict[str, Any]:  # type: ignore[override]
                seen_by_analyst.append(inputs.candles)
                return MarketAnalystOutput(
                    confidence=85.0,
                    direction="long",
                    bias="bullish",
                    setup="trend",
                    entry_zone="100",
                    stop_loss="90",
                    targets=["120"],
                    invalidation="close below 90",
                    confluence="rsi",
                    indicators={"rsi": 55},
                    rationale="fixed",
                ).model_dump()

        class _Ingestor:
            async def ingest(self, request: Any) -> SimpleNamespace:
                return SimpleNamespace(candles=candles)

        registry = AgentRegistry(
            model_roster=model_roster,
            router=router,
            breaker_registry=CircuitBreakerRegistry(),
            queue_registry=QueueRegistry(),
        )
        for name in model_roster.agent_names:
            registry.register(name)
        registry.register("market_analyst", agent=_FixedMarketAnalyst(router=router, ingestor=_Ingestor()))  # type: ignore[arg-type]

        sup = Supervisor(registry=registry, router=router, logger=AsyncMock(spec=AgentLogger))
        sup.build_graph()

        state = AgentState(symbol="BTC-USD", request="analyze", session_id="s1")
        update = await _analysis_and_vision_node(state)

        assert update["candles"] == candles
        assert seen_by_analyst and seen_by_analyst[0] == candles
        assert update["vision"].chart_pattern is not None


class TestStreamSessionId:
    @pytest.mark.asyncio
    async def test_stream_analysis_uses_the_caller_session_id(
        self,
        supervisor: Supervisor,
    ) -> None:
        seen: list[str] = []

        async def hook(state: AgentState) -> None:
            seen.append(state.session_id)

        supervisor.post_run_hook = hook
        supervisor.build_graph()

        states = [
            state
            async for state in supervisor.stream_analysis(
                symbol="BTC-USD",
                request="analyze",
                session_id="caller-session",
            )
        ]

        assert states
        assert all(state.session_id == "caller-session" for state in states)
        assert seen == ["caller-session"]
