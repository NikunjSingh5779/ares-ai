/* ─── ARES AI API Types ──────────────────────────────────────────
 * Mirrors the Pydantic models from agents/state.py and
 * paper_trading/engine.py for type-safe frontend access.
 * ────────────────────────────────────────────────────────────── */

// ─── Agent Outputs ──────────────────────────────────────────────

export interface MarketAnalystOutput {
  confidence: number;
  direction: "long" | "short" | "flat";
  bias: "bullish" | "bearish" | "neutral";
  setup: string;
  entry_zone: string;
  stop_loss: string;
  targets: string[];
  invalidation: string;
  confluence: string;
  indicators: Record<string, number | string>;
  rationale: string;
  used_fallback?: boolean;
  fallback_reason?: string | null;
}

export interface QuantOutput {
  confidence: number;
  direction: "long" | "short" | "flat";
  expected_return?: number | null;
  strategy_name: string;
  params: Record<string, unknown>;
  rationale: string;
}

export interface NewsOutput {
  sentiment: number;
  key_events: string[];
  impact_scores: Record<string, number>;
  sources: string[];
  rationale: string;
}

export interface RiskOutput {
  approved: boolean;
  max_position_size?: number | null;
  stop_loss?: number | null;
  risk_score: number;
  reasons: string[];
  rationale: string;
}

export interface ConsensusOutput {
  approved: boolean;
  composite_confidence: number;
  agreement_metrics: Record<string, unknown>;
  rationale: string;
}

export interface ExecutionOutput {
  executed: boolean;
  order_id?: string | null;
  fill_price?: number | null;
  filled_quantity?: number | null;
  rationale: string;
}

export interface JournalOutput {
  entry_id?: string | null;
  mistakes: string[];
  lessons: string[];
  rationale: string;
}

export interface ReflectionOutput {
  evaluation: string;
  confidence_accuracy: number;
  improvement_suggestions: string[];
  knowledge_updates: string[];
}

export interface MemoryOutput {
  relevant_memories: MemoryRecord[];
  consolidated: boolean;
  rationale: string;
}

export interface MemoryRecord {
  type: "trade" | "agent_output" | "user_preference";
  content: string;
  importance: number;
  metadata?: Record<string, unknown>;
}

export interface VisionOutput {
  chart_pattern?: string | null;
  confidence: number;
  support_levels: number[];
  resistance_levels: number[];
  available: boolean;
  rationale: string;
}

export interface KronosOutput {
  confidence: number;
  direction: "long" | "short" | "flat";
  bias: "bullish" | "bearish" | "neutral";
  predicted_prices: number[];
  predicted_change_pct: number;
  predicted_range_pct: number;
  current_price: number;
  model_used: string;
  rationale: string;
}

// ─── Pipeline Status ────────────────────────────────────────────

export interface PipelineStatus {
  current_node: string;
  completed_nodes: string[];
  failed_nodes: string[];
  skipped_nodes: string[];
  start_time?: string | null;
  end_time?: string | null;
}

// ─── Agent State (full pipeline result) ─────────────────────────

export interface AgentState {
  request_id: string;
  session_id: string;
  symbol: string;
  request: string;
  request_type: string;
  interval?: string;
  execute_trades?: boolean;
  pipeline_status: PipelineStatus;
  errors: Array<{ agent: string; error: string; error_type: string }>;
  model_chain_used: Record<string, string[]>;
  degraded: boolean;
  total_latency_ms: number;
  agent_latencies?: Record<string, number>;

  market_analyst?: MarketAnalystOutput | null;
  quant?: QuantOutput | null;
  news?: NewsOutput | null;
  vision?: VisionOutput | null;
  consensus?: ConsensusOutput | null;
  risk?: RiskOutput | null;
  execution?: ExecutionOutput | null;
  journal?: JournalOutput | null;
  reflection?: ReflectionOutput | null;
  memory?: MemoryOutput | null;
  kronos?: KronosOutput | null;
}

// ─── Portfolio & Trading ────────────────────────────────────────

export interface PortfolioSummary {
  initial_capital: number;
  cash: number;
  total_pnl: number;
  total_return_pct: number;
  win_rate: number;
  total_trades: number;
  winning_trades: number;
  losing_trades: number;
  open_positions: number;
  max_drawdown_pct: number;
  equity?: number;
  margin_used?: number;
  carry_cost?: number;
}

export interface OpenPosition {
  id: string;
  symbol: string;
  side: "long" | "short";
  quantity: number;
  entry_price: number;
  entry_at: string;
  stop_loss?: number | null;
  take_profit?: number | null;
  strategy_name: string;
  entry_commission?: number;
  margin?: number;
  carry_cost?: number;
  last_accrual_at?: string | null;
}

export interface ClosedTrade {
  symbol: string;
  side: "long" | "short";
  quantity: number;
  entry_price: number;
  exit_price: number;
  entry_at: string;
  exit_at: string;
  pnl: number;
  pnl_pct: number;
  exit_reason: string;
  strategy_name: string;
  entry_commission?: number;
  exit_commission?: number;
  carry_cost?: number;
  fees?: number;
}

// ─── Signal Response ────────────────────────────────────────────

export interface SignalResponse {
  status: string;
  approved: boolean;
  executed: boolean;
  symbol: string;
  confidence: number;
  direction: string;
  rationale: string;
  pipeline_status: PipelineStatus;
  errors: Array<{ agent: string; error: string; error_type: string }>;
}

export interface SignalHistoryEntry {
  id: string;
  symbol: string;
  direction: string;
  confidence: number;
  composite_confidence: number;
  market_analyst_confidence: number;
  quant_confidence: number;
  news_sentiment: number;
  risk_score: number;
  risk_approved: boolean;
  is_consensus: boolean;
  rationale: string;
  is_executed: boolean;
  created_at: string;
  agent_outputs?: Record<string, unknown>;
}

export interface AnalyzeResponse {
  status: string;
  message: string;
  session_id: string;
}

// ─── Chat ───────────────────────────────────────────────────────

export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
}

export interface ChatResponse {
  reply: string;
  model: string;
  fallback_used: boolean;
}

// ─── Market data ────────────────────────────────────────────────

export interface Candle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface CandlesResponse {
  symbol: string;
  interval: string;
  source: string;
  count: number;
  candles: Candle[];
}

// ─── Settings ───────────────────────────────────────────────────

export interface SafetyLimits {
  max_position_size_pct: number;
  max_risk_score: number;
  min_consensus_confidence_pct: number;
  live_max_drawdown_pct: number;
  minimum_paper_trades: number;
  minimum_paper_days: number;
  live_trading_enabled: boolean;
}

export interface DashboardPreferences {
  default_symbol: string;
  live_refresh_seconds: number;
}

export interface SettingsResponse {
  safety: SafetyLimits;
  preferences: DashboardPreferences;
}

// Strategy drafts

export type StrategyType =
  | "momentum"
  | "mean_reversion"
  | "trend_following"
  | "arbitrage"
  | "grid"
  | "dca"
  | "ml"
  | "custom";

export interface StrategyConfig {
  indicators: string[];
}

export interface StrategyParameters {
  position_size_pct: number;
  stop_loss_pct: number;
  take_profit_pct: number;
}

export interface Strategy {
  id: string;
  name: string;
  description: string;
  strategy_type: StrategyType;
  config: StrategyConfig;
  parameters: StrategyParameters;
  version: number;
  status: string;
  paper_trade_closed_trades: number;
  live_trading_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface StrategyInput {
  name: string;
  description: string;
  strategy_type: StrategyType;
  config: StrategyConfig;
  parameters: StrategyParameters;
}

// ─── Agent Status ───────────────────────────────────────────────

export interface AgentStatusResponse extends AgentState {
  has_run: boolean;
}

// ─── Metrics & Risk ─────────────────────────────────────────────

export interface MetricsResponse {
  http_requests_total: number;
  agent_runs_total: number;
  agent_errors_total: number;
  agent_fallbacks_total: number;
  live_orders_total: number;
  kill_switch_active: boolean;
}

// ─── Journal & History ──────────────────────────────────────────

export interface JournalHistoryEntry {
  id: string;
  entry_type: string;
  title: string;
  content: string;
  sentiment: string;
  mistakes_detected: string[];
  lessons_learned: string[];
  created_at: string;
}

// ─── Backtest ─────────────────────────────────────────────────────

export interface BacktestMetrics {
  total_return_pct: number;
  sharpe_ratio: number;
  sortino_ratio: number;
  win_rate: number;
  profit_factor: number;
  max_drawdown_pct: number;
  total_trades: number;
  winning_trades: number;
  losing_trades: number;
  expectancy: number;
  recovery_factor: number;
  initial_capital: number;
  final_value: number;
  gross_profit: number;
  gross_loss: number;
}

export interface BacktestResult {
  symbol: string;
  metrics: BacktestMetrics;
  trades: ClosedTrade[];
  equity_curve: number[];
  signals_generated: number;
  start_date: string | null;
  end_date: string | null;
  errors: string[];
}

// ─── Live Trading ──────────────────────────────────────────────

export interface LiveStatusResponse {
  running: boolean;
  connected: boolean;
  mode: "human_approval" | "semi" | "auto";
  live_trading_enabled?: boolean;
  kill_switch: {
    active: boolean;
    triggered_by: string | null;
    triggered_at: string | null;
    max_drawdown_pct: number;
    storage_healthy?: boolean;
  };
  exchange: string;
  paper_record: PaperRecord;
}

export interface PaperRecord {
  trades?: number;
  days?: number;
  total_pnl?: number;
  max_drawdown_pct?: number;
  promotion: {
    trades: { current: number; required: number };
    days: { current: number; required: number };
    passed: boolean;
  };
}

export interface LivePosition {
  symbol: string;
  side: "long" | "short";
  quantity: number;
  entry_price: number;
  unrealized_pnl: number;
}

export interface LiveOrder {
  id: string;
  symbol: string;
  side: "buy" | "sell";
  type: string;
  quantity: number;
  price: number | null;
  filled: number;
  remaining: number;
  status: string;
}

export interface AuditEntry {
  order_intent: Record<string, unknown>;
  agent_chain: Record<string, unknown>[];
  risk_checks: Record<string, unknown>[];
  order_result: Record<string, unknown> | null;
  timestamp: string;
}
