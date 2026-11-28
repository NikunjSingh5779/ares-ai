"""Supervisor Agent — LangGraph-based pipeline orchestrator.

Routes incoming requests through the full agent pipeline:

    Supervisor → [Market Analyst, Quant, News, Vision] → Consensus
    → Risk → Execution → Journal → Reflection → Memory

Per RELIABILITY section:
- If a required agent fails, the pipeline degrades gracefully
- "No signal" = "no trade" — a hard failure in any required agent
  causes trade rejection, never silent approval
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from agents.base import BaseAgent
from agents.log import AgentLogger
from agents.models import AgentModelConfig
from agents.registry import AgentRegistry
from agents.router import ModelRouter
from agents.state import (
    AgentState,
    ConsensusOutput,
    ExecutionOutput,
    JournalOutput,
    MarketAnalystOutput,
    MemoryOutput,
    NewsOutput,
    PipelineStatus,
    QuantOutput,
    ReflectionOutput,
    RiskOutput,
    VisionOutput,
)
from backend.core.metrics import record_agent_fallback

logger = logging.getLogger(__name__)

logger = logging.getLogger(__name__)


class AnalysisDeadlineExceededError(TimeoutError):
    """The analysis run deadline expired before or during a pipeline stage."""


def _raise_if_deadline_expired(state: AgentState, stage: str) -> None:
    """Stop starting new pipeline stages after the run deadline.

    The deadline is checked between stages rather than wrapped around the
    whole graph.  That keeps a timeout from cancelling an execution stage
    after the paper ledger or a broker has already accepted an order.
    """
    deadline = state.deadline_monotonic
    if deadline is not None and time.monotonic() >= deadline:
        raise AnalysisDeadlineExceededError(f"Analysis deadline exceeded before {stage}")


def _remaining_seconds(state: AgentState) -> float | None:
    """Return the time left before the run deadline, if one is set."""
    deadline = state.deadline_monotonic
    if deadline is None:
        return None
    return max(0.0, deadline - time.monotonic())


# ---------------------------------------------------------------------------
# Agent output schema registry — maps agent names to their Pydantic models
# ---------------------------------------------------------------------------

AGENT_OUTPUT_SCHEMAS: dict[str, type[Any]] = {
    "market_analyst": MarketAnalystOutput,
    "quant": QuantOutput,
    "news": NewsOutput,
    "vision": VisionOutput,
    "consensus": ConsensusOutput,
    "risk": RiskOutput,
    "execution": ExecutionOutput,
    "journal": JournalOutput,
    "reflection": ReflectionOutput,
    "memory": MemoryOutput,
}

# Pipeline order (as defined in CLAUDE.md)
PIPELINE_ORDER = [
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
]

# Required agents — if these fail, the pipeline must reject the trade
REQUIRED_AGENTS = {"market_analyst", "quant", "consensus", "risk"}

# Agents that gate the pipeline continuation
APPROVAL_GATES = {"consensus", "risk"}


# ---------------------------------------------------------------------------
# Node builder helpers
# ---------------------------------------------------------------------------


def _build_agent_messages(
    agent_name: str,
    state: AgentState,
    model_config: AgentModelConfig,
) -> list[dict[str, str]]:
    """Build chat messages for an agent from the current state."""
    system_prompt = (
        f"You are the {agent_name.replace('_', ' ').title()} Agent in the ARES AI trading system.\n"
        f"Analyze the current state and produce a structured JSON response matching your schema.\n"
        f"Return ONLY valid JSON without markdown formatting or explanation."
    )

    context_parts = [
        f"Session: {state.session_id}",
        f"Symbol: {state.symbol}",
        f"Request: {state.request}",
    ]

    # Include previous agent outputs for context
    for prev_agent in PIPELINE_ORDER:
        output = getattr(state, prev_agent, None)
        if output is not None:
            context_parts.append(f"\n{prev_agent}_output:\n{output.model_dump_json(indent=2)}")

    user_content = "\n".join(context_parts)

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]


def _try_parse_output(
    response_text: str | None,
    schema: type[Any],
    agent_name: str,
) -> tuple[Any | None, str | None]:
    """Try to parse JSON text into the typed output schema.

    Returns (parsed_output, error_message).
    If parsing succeeds, error_message is None.
    If parsing fails, parsed_output is None and error_message describes the issue.
    """
    if not response_text:
        return None, f"Empty response from {agent_name} agent"

    # Strip markdown fences if present
    text = response_text.strip()
    if text.startswith("```"):
        # Remove ```json ... ``` or just ```
        lines = text.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"Invalid JSON from {agent_name} agent: {e}"

    try:
        parsed = schema.model_validate(data)
        return parsed, None
    except Exception as e:
        logger.error(f"Unhandled exception: {e}", exc_info=True)
        return None, f"Schema validation failed for {agent_name}: {e}"


async def _execute_agent_node(
    agent_name: str,
    state: AgentState,
    router: ModelRouter,
    model_config: AgentModelConfig,
) -> dict[str, Any]:
    """Execute a single agent in the pipeline.

    Returns a state update dict with the agent's output (or error info).
    This is the core execution helper used by all LangGraph nodes.
    """
    update: dict[str, Any] = {}
    update["pipeline_status"] = PipelineStatus(
        current_node=agent_name,
        completed_nodes=state.pipeline_status.completed_nodes + [agent_name],
        failed_nodes=list(state.pipeline_status.failed_nodes),
        skipped_nodes=list(state.pipeline_status.skipped_nodes),
        start_time=state.pipeline_status.start_time,
    )
    update["pipeline_status"].current_node = agent_name
    update["pipeline_status"].completed_nodes = state.pipeline_status.completed_nodes.copy()
    update["pipeline_status"].failed_nodes = state.pipeline_status.failed_nodes.copy()
    update["pipeline_status"].skipped_nodes = state.pipeline_status.skipped_nodes.copy()
    update["pipeline_status"].start_time = state.pipeline_status.start_time

    # Get output schema
    schema = AGENT_OUTPUT_SCHEMAS.get(agent_name)
    if schema is None:
        update["pipeline_status"].failed_nodes = update["pipeline_status"].failed_nodes + [agent_name]
        update["errors"] = state.errors + [
            {
                "agent": agent_name,
                "error": f"No output schema registered for agent '{agent_name}'",
                "error_type": "schema_error",
            }
        ]
        return update

    # Build messages for this agent
    messages = _build_agent_messages(agent_name, state, model_config)

    # Execute via model router.  A remaining-deadline timeout cancels only
    # this LLM stage; it never reaches an execution/fill stage.
    remaining = _remaining_seconds(state)
    try:
        if remaining is not None:
            async with asyncio.timeout(remaining):
                router_result = await router.execute(
                    model_chain=model_config.model_chain,
                    messages=messages,
                    temperature=model_config.temperature,
                    max_tokens=model_config.max_tokens,
                    rpm=model_config.rpm,
                )
        else:
            router_result = await router.execute(
                model_chain=model_config.model_chain,
                messages=messages,
                temperature=model_config.temperature,
                max_tokens=model_config.max_tokens,
                rpm=model_config.rpm,
            )
    except TimeoutError as exc:
        # Only a timeout that coincides with the deadline is a run deadline.
        # An agent-internal TimeoutError (data fetch, DB, logging) stays a
        # normal failure so it cannot be reported as a retryable 504.
        if _remaining_seconds(state) == 0.0:
            raise AnalysisDeadlineExceededError(f"Analysis deadline exceeded during {agent_name}") from exc
        raise

    # Record model fallback metric
    if router_result.fallback_used:
        model_chain = model_config.model_chain
        record_agent_fallback(agent_name, model_chain[0] if model_chain else "unknown", router_result.model_used)

    # Record model chain used
    update["model_chain_used"] = {
        **state.model_chain_used,
        agent_name: model_config.model_chain,
    }

    # Merge errors
    all_errors = list(state.errors)
    for err in router_result.errors:
        all_errors.append(
            {
                "agent": agent_name,
                "model": err.get("model", ""),
                "error": err.get("error", ""),
                "error_type": err.get("error_type", ""),
            }
        )

    if router_result.degraded:
        update["degraded"] = True

    # Parse response if successful
    if router_result.success and router_result.response:
        response_text = router_result.response.get("choices", [{}])[0].get("message", {}).get("content", "")
        parsed, parse_error = _try_parse_output(response_text, schema, agent_name)

        if parsed is not None:
            # Success — set the output
            update[agent_name] = parsed
            update["pipeline_status"].completed_nodes = state.pipeline_status.completed_nodes + [agent_name]
            update["errors"] = all_errors

            # Set agent latencies dictionary
            current_latencies = state.agent_latencies.copy() if hasattr(state, "agent_latencies") else {}
            current_latencies[agent_name] = getattr(router_result, "total_latency_ms", 0)
            update["agent_latencies"] = current_latencies

            return update
        else:
            all_errors.append(
                {
                    "agent": agent_name,
                    "model": router_result.model_used,
                    "error": parse_error,
                    "error_type": "parse_error",
                }
            )

    # Agent failed — if required, mark as degraded
    if agent_name in REQUIRED_AGENTS:
        update["degraded"] = True

    # Set agent latencies dictionary
    current_latencies = state.agent_latencies.copy() if hasattr(state, "agent_latencies") else {}
    current_latencies[agent_name] = getattr(router_result, "total_latency_ms", 0)
    update["agent_latencies"] = current_latencies

    update["pipeline_status"].failed_nodes = state.pipeline_status.failed_nodes + [agent_name]
    update["errors"] = all_errors
    return update


# ---------------------------------------------------------------------------
# LangGraph node functions
# ---------------------------------------------------------------------------


def _make_node_fn(agent_name: str):
    """Factory: creates a LangGraph node function for an agent."""

    async def run_node(state: AgentState) -> dict[str, Any]:
        context = _get_agent_context(state)
        model_config = context["agent_configs"].get(agent_name)
        router = context["router"]
        registry = context.get("registry")

        if model_config is None:
            return {
                "pipeline_status": _merge_pipeline_status(state, failed=[agent_name]),
                "errors": state.errors
                + [
                    {
                        "agent": agent_name,
                        "error": f"No model config for agent '{agent_name}'",
                        "error_type": "config_error",
                    }
                ],
            }

        # Check for registered agent implementation
        if registry and registry.has_agent(agent_name):
            reg = registry.get(agent_name)
            if reg.agent is not None and not reg.agent.__class__.__name__.startswith("Stub"):
                return await _execute_agent_impl(
                    agent_name,
                    state,
                    reg.agent,
                    model_config,
                    router,
                )

        return await _execute_agent_node(agent_name, state, router, model_config)

    async def node_fn(state: AgentState) -> dict[str, Any]:
        execution = agent_name == "execution"
        post_decision = agent_name == "journal"
        if post_decision:
            # Journal is the first audit stage after a terminal decision.  It
            # and the stages after it are deterministic; let them finish even
            # when the deadline expired while the decision was being made.
            state.deadline_monotonic = None
        _raise_if_deadline_expired(state, agent_name)
        if execution:
            # The deadline has passed its last check and execution may now
            # commit a fill.  Never cancel this stage or any stage after it;
            # a timeout must not turn a committed trade into a retryable 504.
            state.deadline_monotonic = None
        update = await run_node(state)
        if execution or post_decision:
            update["deadline_monotonic"] = None
        return update

    return node_fn


def _merge_pipeline_status(
    state: AgentState,
    completed: list[str] | None = None,
    failed: list[str] | None = None,
    skipped: list[str] | None = None,
    *,
    auto_skip_prior: bool = True,
) -> PipelineStatus:
    """Merge new status entries into existing pipeline status.

    Args:
        state: Current agent state.
        completed: Nodes that finished successfully.
        failed: Nodes that failed.
        skipped: Nodes explicitly marked as skipped.
        auto_skip_prior: When True (default for sequential pipelines),
            infer that any node in PIPELINE_ORDER before the last
            completed/failed node and not yet accounted for was skipped.
            Pass False when the caller runs in a concurrent context
            where positional inference is invalid (e.g. vision running
            alongside market_analyst).
    """
    new_comp = state.pipeline_status.completed_nodes + (completed or [])
    new_fail = state.pipeline_status.failed_nodes + (failed or [])
    new_skip = list(state.pipeline_status.skipped_nodes + (skipped or []))

    if auto_skip_prior:
        current_node = (completed or failed or [""])[-1]
        if current_node in PIPELINE_ORDER:
            idx = PIPELINE_ORDER.index(current_node)
            for prev_agent in PIPELINE_ORDER[:idx]:
                if prev_agent not in new_comp and prev_agent not in new_fail and prev_agent not in new_skip:
                    new_skip.append(prev_agent)

    # Invariant: a node can never be in both completed/failed AND skipped.
    # This is enforced both here and explicitly in callers that merge
    # concurrent results.
    completed_set = set(new_comp + new_fail)
    new_skip = [n for n in new_skip if n not in completed_set]

    return PipelineStatus(
        current_node="",
        completed_nodes=new_comp,
        failed_nodes=new_fail,
        skipped_nodes=new_skip,
        start_time=state.pipeline_status.start_time,
    )


# ---------------------------------------------------------------------------
# Router functions
# ---------------------------------------------------------------------------


def _route_from_consensus(state: AgentState) -> str:
    """After consensus, route based on approval."""
    if state.consensus and state.consensus.approved:
        return "risk"
    # Rejected — skip risk and execution, go to journal
    return "journal"


def _route_from_risk(state: AgentState) -> str:
    """After risk, route based on approval and whether execution is enabled."""
    if state.risk and state.risk.approved and state.execute_trades:
        return "execution"
    # Rejected or approval-only — skip execution, go to journal
    return "journal"


async def _consensus_node_fn(state: AgentState) -> dict[str, Any]:
    """Deterministic consensus evaluation node.

    Replaces the generic LLM node for consensus. Evaluates Market Analyst
    and Quant outputs against confidence thresholds without an LLM call.
    Optionally considers Vision output as an advisory nudge.
    """
    from agents.consensus import ConsensusEngine

    ma = state.market_analyst.model_dump() if state.market_analyst else None
    q = state.quant.model_dump() if state.quant else None
    vision = state.vision.model_dump() if state.vision else None
    result = ConsensusEngine.evaluate(state.symbol, ma, q, vision_output=vision)

    return {
        "consensus": ConsensusOutput(**result),
        "pipeline_status": _merge_pipeline_status(state, completed=["consensus"]),
    }


async def _vision_node_fn(state: AgentState) -> dict[str, Any]:
    """Deterministic vision analysis node.

    Runs rule-based chart pattern detection on available OHLCV data.
    Advisory/non-blocking — never causes pipeline failure.
    Always produces a VisionOutput even when data is sparse.

    Data source: uses state.candles (real OHLCV data from pipeline
    input or upstream fetchers), NOT market_analyst indicators, making
    this node independent of the market_analyst → quant → news chain.
    """
    from agents.vision import VisionAgent, VisionInput

    # Use real OHLCV data from state.candles if available, falling
    # back to an empty list (VisionAgent gracefully degrades).
    candles: list[dict[str, Any]] = []
    if state.candles:
        for c in state.candles:
            if isinstance(c, dict):
                d = c
            elif hasattr(c, "model_dump"):
                d = c.model_dump()
            else:
                continue
            candles.append(
                {
                    "open": float(d.get("open", 0)),
                    "high": float(d.get("high", 0)),
                    "low": float(d.get("low", 0)),
                    "close": float(d.get("close", 0)),
                    "volume": float(d.get("volume", 0)),
                }
            )

    agent = VisionAgent()

    # Check available models from config for fallback tracking
    ctx = _get_agent_context(state)
    vision_config = ctx.get("agent_configs", {}).get("vision")
    model_chain = vision_config.model_chain if vision_config else []
    primary_model = model_chain[0] if model_chain else None
    fallback_model = model_chain[1] if len(model_chain) > 1 else None
    model_available = bool(primary_model)

    if model_available:
        agent.model_available = True

    try:
        raw_result = await agent.run(
            VisionInput(
                symbol=state.symbol,
                candles=candles,
            )
        )

        # Convert Pydantic FlexibleSchema to dict
        if hasattr(raw_result, "model_dump"):
            result: dict[str, Any] = raw_result.model_dump()
        elif isinstance(raw_result, dict):
            result = raw_result
        else:
            result = {}

        result["fallback_model"] = fallback_model
        result["available"] = model_available
        return {
            "vision": VisionOutput(**result),
            "pipeline_status": _merge_pipeline_status(state, completed=["vision"], auto_skip_prior=False),
        }
    except Exception as e:
        logger.error(f"Unhandled exception: {e}", exc_info=True)
        # Vision never blocks — return degraded result on any error
        return {
            "vision": VisionOutput(
                chart_pattern=None,
                confidence=0.0,
                support_levels=[],
                resistance_levels=[],
                available=False,
                fallback_model=fallback_model,
                rationale=f"Vision analysis unavailable: {e}",
            ),
            "pipeline_status": _merge_pipeline_status(state, failed=["vision"], auto_skip_prior=False),
        }


class _GraphContext:
    """Holding context injected into the graph at build time."""

    def __init__(
        self,
        router: ModelRouter,
        agent_configs: dict[str, AgentModelConfig],
        registry: AgentRegistry | None = None,
    ) -> None:
        self.router = router
        self.agent_configs = agent_configs
        self.registry = registry


_context: _GraphContext | None = None


def _get_agent_context(state: AgentState) -> dict[str, Any]:
    """Get the injected graph context."""
    if _context is None:
        raise RuntimeError("Supervisor graph not initialized. Call Supervisor.build_graph() first.")
    return {
        "router": _context.router,
        "agent_configs": _context.agent_configs,
        "registry": _context.registry,
    }


async def _execute_agent_impl(
    agent_name: str,
    state: AgentState,
    base_agent: BaseAgent[Any, Any],
    model_config: AgentModelConfig,
    router: ModelRouter,
) -> dict[str, Any]:
    """Execute a registered agent implementation directly.

    Instantiates the agent, builds input from state, and calls agent.run().
    This is the async path used by LangGraph nodes (M4+ real agents).
    """
    from agents.base import AgentContext as AgentCtx

    update: dict[str, Any] = {}
    update["pipeline_status"] = _merge_pipeline_status(state, completed=[agent_name])
    update["pipeline_status"].current_node = agent_name

    # Build AgentContext for this call
    agent_ctx = AgentCtx(
        session_id=state.session_id,
        request_id=state.request_id,
        symbol=state.symbol,
        model_preferences={
            "model_chain": model_config.model_chain,
            "rpm": model_config.rpm,
            "temperature": model_config.temperature,
            "max_tokens": model_config.max_tokens,
        },
    )

    # Build input from state — include previous agent outputs for downstream agents
    input_data: dict[str, Any] = {
        "symbol": state.symbol,
        "interval": state.interval or "1d",
        "lookback": 100,
        "request": state.request,
    }
    if getattr(state, "candles", None) is not None:
        input_data["candles"] = state.candles
    for prev in PIPELINE_ORDER:
        if prev == agent_name:
            break
        output = getattr(state, prev, None)
        if output is not None:
            # QuantInput names its upstream-context field differently.
            key = f"{prev}_result" if agent_name == "quant" and prev == "market_analyst" else f"{prev}_output"
            input_data[key] = output.model_dump()

    try:
        # Preserve the registered instance's injected collaborators (ledger,
        # live engine, session factory, ingestor, router) and only replace the
        # per-run context.  Re-instantiating the class with a subset of its
        # constructor arguments silently drops those dependencies.
        agent_instance = base_agent.clone_with_context(agent_ctx)

        remaining = _remaining_seconds(state)
        try:
            if remaining is not None and agent_name != "execution":
                async with asyncio.timeout(remaining):
                    output = await agent_instance.run(input_data)
            else:
                output = await agent_instance.run(input_data)
        except TimeoutError as exc:
            if _remaining_seconds(state) == 0.0:
                raise AnalysisDeadlineExceededError(f"Analysis deadline exceeded during {agent_name}") from exc
            raise

        # Journal normally buffers entries for batching.  A pipeline run is a
        # natural flush boundary; without it a single-run deployment never
        # persists a journal/signal row.
        if agent_name == "journal":
            writer = getattr(agent_instance, "writer", None)
            flush_remaining = getattr(writer, "flush_remaining", None)
            if callable(flush_remaining):
                await flush_remaining()

        # Set the output
        update[agent_name] = output
        update["model_chain_used"] = {
            **state.model_chain_used,
            agent_name: model_config.model_chain,
        }

        # Set agent latencies dictionary
        current_latencies = state.agent_latencies.copy() if hasattr(state, "agent_latencies") else {}
        current_latencies[agent_name] = agent_instance.execution_log.get("latency_ms", 0)
        update["agent_latencies"] = current_latencies

        return update

    except TimeoutError:
        raise
    except Exception as e:
        logger.error(f"Unhandled exception: {e}", exc_info=True)
        update["pipeline_status"].failed_nodes = state.pipeline_status.failed_nodes + [agent_name]
        update["errors"] = state.errors + [
            {
                "agent": agent_name,
                "error": str(e),
                "error_type": type(e).__name__,
            }
        ]
        if agent_name in REQUIRED_AGENTS:
            update["degraded"] = True
        return update


async def _load_pipeline_candles(state: AgentState) -> list[Any] | None:
    """Load the run's OHLCV window once for every downstream agent.

    MarketAnalyst and Quant support pre-fetched candles.  Supplying them via
    state avoids duplicate provider calls and, critically, gives execution and
    vision the same candles instead of an empty state slice.
    """
    if state.candles:
        return state.candles
    if not state.symbol:
        return None

    context = _get_agent_context(state)
    registry = context.get("registry")
    if registry is None:
        return None

    for name in ("market_analyst", "quant"):
        if not registry.has_agent(name):
            continue
        agent = registry.get(name).agent
        ingestor = getattr(agent, "ingestor", None)
        if ingestor is None:
            continue
        try:
            from backend.data.models import MarketDataRequest

            result = await ingestor.ingest(
                MarketDataRequest(
                    symbol=state.symbol,
                    interval=state.interval or "1d",
                    limit=100,
                )
            )
        except Exception:  # noqa: BLE001 - data failure degrades, it never approves a trade
            logger.warning("Pipeline candle load failed for %s", state.symbol, exc_info=True)
            return None
        candles = list(result.candles or [])
        return candles or None
    return None


async def _analysis_and_vision_node(state: AgentState) -> dict[str, Any]:
    """Run market_analyst analysis and vision analysis concurrently.

    Both agents execute in parallel via asyncio.gather within a single
    LangGraph node, avoiding multi-branch state-merge complexity while
    providing genuine concurrent execution.  The merged output contains
    both ``market_analyst`` and ``vision`` state keys so downstream
    nodes (quant, consensus, etc.) can consume them transparently.
    """
    _raise_if_deadline_expired(state, "analysis_and_vision")
    context = _get_agent_context(state)
    router = context["router"]
    registry = context.get("registry")
    ma_config = context["agent_configs"].get("market_analyst")

    candles = await _load_pipeline_candles(state)
    analysis_state = state.model_copy(update={"candles": candles}) if candles else state

    async def _run_ma():
        if registry and registry.has_agent("market_analyst"):
            reg = registry.get("market_analyst")
            if reg.agent is not None and not reg.agent.__class__.__name__.startswith("Stub"):
                return await _execute_agent_impl("market_analyst", analysis_state, reg.agent, ma_config, router)
        return await _execute_agent_node("market_analyst", analysis_state, router, ma_config)

    ma_result, vision_result = await asyncio.gather(
        _run_ma(),
        _vision_node_fn(analysis_state),
    )

    # Merge — MA fields take priority for shared keys; vision is separate
    merged: dict[str, Any] = dict(ma_result)
    merged["vision"] = vision_result.get("vision")
    if candles:
        merged["candles"] = candles

    # Merge pipeline_status from both
    ma_ps = ma_result.get("pipeline_status")
    vis_ps = vision_result.get("pipeline_status")
    if ma_ps is not None and vis_ps is not None and ma_ps is not vis_ps:
        completed_set = set(ma_ps.completed_nodes + vis_ps.completed_nodes)
        failed_set = set(ma_ps.failed_nodes + vis_ps.failed_nodes)
        merged["pipeline_status"] = PipelineStatus(
            current_node=ma_ps.current_node or vis_ps.current_node,
            completed_nodes=list(completed_set),
            failed_nodes=list(failed_set),
            skipped_nodes=list(
                set(ma_ps.skipped_nodes + vis_ps.skipped_nodes) - completed_set - failed_set,
            ),
            start_time=ma_ps.start_time or vis_ps.start_time,
            end_time=vis_ps.end_time or ma_ps.end_time,
        )

    return merged


# ---------------------------------------------------------------------------
# Node factory: creates all nodes with routing based on pipeline order
# ---------------------------------------------------------------------------


def _build_pipeline_nodes(graph: StateGraph[AgentState]) -> None:
    """Add all pipeline nodes and edges to the graph."""

    # Add supervisor node
    async def supervisor_node(state: AgentState) -> dict[str, Any]:
        return _supervisor_entry(state)

    graph.add_node("supervisor", supervisor_node)
    graph.add_edge(START, "supervisor")

    # Add the combined analysis+vision node (runs both concurrently
    # via asyncio.gather) — replaces the old sequential market_analyst
    # and vision nodes.
    graph.add_node("analysis_and_vision", _analysis_and_vision_node)
    graph.add_edge("supervisor", "analysis_and_vision")

    # Add remaining pipeline nodes (skip market_analyst and vision
    # since they are handled inside analysis_and_vision).
    for agent_name in PIPELINE_ORDER:
        if agent_name in ("market_analyst", "vision"):
            continue
        if agent_name == "consensus":
            graph.add_node("consensus", _consensus_node_fn)
        else:
            graph.add_node(agent_name, _make_node_fn(agent_name))

    # Sequential edges from the combined node through the rest of the pipeline
    graph.add_edge("analysis_and_vision", "quant")
    graph.add_edge("quant", "news")
    graph.add_edge("news", "consensus")

    # Consensus → risk or journal
    graph.add_conditional_edges(
        "consensus",
        _route_from_consensus,
        {"risk": "risk", "journal": "journal"},
    )

    # Risk → execution or journal
    graph.add_conditional_edges(
        "risk",
        _route_from_risk,
        {"execution": "execution", "journal": "journal"},
    )

    # Remaining chain
    graph.add_edge("execution", "journal")
    graph.add_edge("journal", "reflection")
    graph.add_edge("reflection", "memory")
    graph.add_edge("memory", END)


def _supervisor_entry(state: AgentState) -> dict[str, Any]:
    """Entry point — initialize the pipeline state."""
    now = datetime.now(UTC).isoformat()
    return {
        "pipeline_status": PipelineStatus(
            current_node="supervisor",
            completed_nodes=["supervisor"],
            failed_nodes=[],
            skipped_nodes=[],
            start_time=now,
        ),
        "request_id": state.request_id or str(uuid.uuid4()),
        "session_id": state.session_id or str(uuid.uuid4()),
    }


# ---------------------------------------------------------------------------
# Supervisor class (public API)
# ---------------------------------------------------------------------------


class Supervisor:
    """LangGraph-based pipeline orchestrator.

    Builds and runs the full agent pipeline as a LangGraph StateGraph.
    Each pipeline step is an agent node with typed I/O, circuit breaker,
    rate limiting, and fallback chains.

    Usage:
        supervisor = Supervisor(registry, router, logger)
        supervisor.build_graph()
        result = await supervisor.run(AgentState(symbol="BTC-USD", request="Analyze BTC"))
    """

    def __init__(
        self,
        registry: AgentRegistry,
        router: ModelRouter,
        logger: AgentLogger,
        post_run_hook: Callable[[AgentState], Awaitable[None]] | None = None,
    ) -> None:
        self.registry = registry
        self.router = router
        self.logger = logger
        self.post_run_hook = post_run_hook
        self.graph: CompiledStateGraph[AgentState, None, AgentState, AgentState] | None = None
        self._agent_configs: dict[str, AgentModelConfig] = {}

    async def _run_post_hook(self, state: AgentState) -> None:
        """Run the optional post-pipeline hook without failing the pipeline."""
        if self.post_run_hook is None:
            return
        try:
            await self.post_run_hook(state)
        except Exception:  # noqa: BLE001 - a history write must not change a trade result
            logger.warning("Post-run hook failed; pipeline result unchanged", exc_info=True)

    def build_graph(self) -> None:
        """Build the LangGraph state graph.

        Must be called before run().
        """
        global _context

        # Collect model configs from registry
        self._agent_configs = {}
        for name in PIPELINE_ORDER:
            try:
                reg = self.registry.get(name)
                if reg.model_config:
                    self._agent_configs[name] = reg.model_config
            except KeyError:
                continue

        # Inject context
        _context = _GraphContext(
            router=self.router,
            agent_configs=self._agent_configs,
            registry=self.registry,
        )

        # Build graph
        builder = StateGraph(AgentState)
        _build_pipeline_nodes(builder)
        self.graph = builder.compile()

    async def run(
        self,
        initial_state: AgentState | None = None,
        timeout_seconds: float | None = None,
        **kwargs: Any,
    ) -> AgentState:
        """Run the full agent pipeline.

        Args:
            initial_state: Pre-built AgentState, or...
            timeout_seconds: Optional deadline for starting new LLM stages.
                Execution and post-decision audit stages are never cancelled
                by this deadline once they begin.
            **kwargs: Fields to pass to AgentState constructor.

        Returns:
            Final AgentState with all agent outputs populated.
        """
        if self.graph is None:
            self.build_graph()

        state = initial_state or AgentState(**kwargs)
        if not state.request_id:
            state.request_id = str(uuid.uuid4())
        if not state.session_id:
            state.session_id = str(uuid.uuid4())
        if timeout_seconds is not None:
            state.deadline_monotonic = time.monotonic() + timeout_seconds

        result = await self.graph.ainvoke(state)  # type: ignore[union-attr]
        final_state = AgentState.model_validate(result)
        await self.log_execution(final_state)
        await self._run_post_hook(final_state)
        return final_state

    async def run_analysis(
        self,
        symbol: str,
        request: str,
        timeout_seconds: float | None = None,
        execute: bool = True,
    ) -> AgentState:
        """Convenience: run a full analysis pipeline for a symbol.

        Args:
            execute: When false, the graph stops after risk and does not place a
                paper trade. ``/signal`` uses this to return a signed approval
                for the separate ``/execute`` endpoint.
        """
        return await self.run(
            symbol=symbol,
            request=request,
            request_type="analysis",
            timeout_seconds=timeout_seconds,
            execute_trades=execute,
        )

    async def stream_analysis(
        self,
        symbol: str,
        request: str,
        timeout_seconds: float | None = None,
        session_id: str | None = None,
        candles: list[Any] | None = None,
        interval: str = "1d",
    ):
        """Run a full analysis pipeline and stream state updates incrementally.

        ``session_id`` lets the API own the identifier before logging and the
        post-run hook execute; otherwise the pipeline would persist a different
        session id than the one returned to the client.
        """
        from agents.state import AgentState

        if self.graph is None:
            self.build_graph()

        state = AgentState(
            symbol=symbol,
            request=request,
            request_type="analysis",
            request_id=str(uuid.uuid4()),
            session_id=session_id or str(uuid.uuid4()),
            candles=candles,
            interval=interval,
        )
        if timeout_seconds is not None:
            state.deadline_monotonic = time.monotonic() + timeout_seconds

        final_state = None
        async for event in self.graph.astream(state, stream_mode="values"):  # type: ignore[union-attr]
            final_state = AgentState.model_validate(event)
            yield final_state

        if final_state:
            await self.log_execution(final_state)
            await self._run_post_hook(final_state)

    def run_sync(self, **kwargs: Any) -> AgentState:
        """Synchronous convenience wrapper for testing."""
        import asyncio

        return asyncio.run(self.run(**kwargs))

    def get_graph(self) -> Any | None:
        """Get the compiled graph (for visualization)."""
        return self.graph

    async def log_execution(self, state: AgentState) -> None:
        """Log all agent outputs from a completed run."""
        failed = set(state.pipeline_status.failed_nodes)
        for agent_name in PIPELINE_ORDER:
            output = getattr(state, agent_name, None)
            if output is not None:
                chain = state.model_chain_used.get(agent_name, [])
                # Prefer the model the agent actually used (e.g. Kronos'
                # fallback marker) over the primary chain entry.
                reported_model = getattr(output, "model_used", None)
                await self.logger.log(
                    agent_name=agent_name,
                    model_used=reported_model or (chain[0] if chain else "unknown"),
                    model_chain=chain,
                    success=agent_name not in failed,
                    output_data=output.model_dump() if hasattr(output, "model_dump") else None,
                    latency_ms=state.agent_latencies.get(agent_name, 0) if hasattr(state, "agent_latencies") else 0,
                    degraded_mode=state.degraded,
                )

        # Explicitly log the supervisor summary row with consensus_score for the daily report
        supervisor_data = {}
        if getattr(state, "consensus", None) is not None:
            supervisor_data["consensus_score"] = state.consensus.composite_confidence  # type: ignore[union-attr]
            supervisor_data["approved"] = state.consensus.approved  # type: ignore[union-attr]

        total_ms = 0
        if state.pipeline_status.start_time:
            start_t = datetime.fromisoformat(state.pipeline_status.start_time)
            total_ms = int((datetime.now(UTC) - start_t).total_seconds() * 1000)

        await self.logger.log(
            agent_name="supervisor",
            model_used="supervisor",
            model_chain=[],
            success=True,
            output_data=supervisor_data,
            latency_ms=total_ms,
            degraded_mode=state.degraded,
        )
