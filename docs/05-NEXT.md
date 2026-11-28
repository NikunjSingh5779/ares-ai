<!-- docs/05-NEXT.md -->
# Next — prioritized plan

Derived from `02-STATUS.md`. Each phase has an exit criterion that can be tested.
Do not start a phase before the previous exit criterion is met unless a human says so.

## Immediate next move (2026-11-04)

Paper-realism slice 3 (**partial fills/liquidity**, ADR-027) is **merged** as `854428c`
via PR #144. The branch/PR runs **43445079894** and **43445130807** and the post-merge
master run **43446142786** passed all five jobs; `postgres-integration` ran the
partial-entry/partial-exit round-trip and reported **25 passed**. Scope: IOC market
orders with a volume-participation cap (`PAPER_TRADING_MAX_VOLUME_PARTICIPATION_PCT`,
default `0.10`), volume-limited stop/TP exits, partial closes with proportional
commission/carry allocation, and partial-aware persistence (`partially_filled` status,
per-lot trade history) with **no schema change**. All paper-realism slices are now
done; operational items remain in `02-STATUS.md` gap #9 (`OPENROUTER_API_KEY` +
catalog dispatch) and gap #10 (pre-P1-A short-position reconciliation). Any further
paper-realism work (for example price-impact modelling) needs explicit human agreement.

The 2026-11-29 debugging pass fixed pipeline wiring (registered-agent cloning, one candle
window per run, quant consensus mapping, API-owned session ids, journal flush), the async
exchange clients, queue rate limiting, paper asset classification and `asset_type`
persistence, ORM/schema drift, the dashboard's win-rate/equity-curve/risk units and
read-only `/agents` page, nginx SSE buffering plus the frontend proxy, and the pre-commit
and load-test configuration. Local gates are green in `02-STATUS.md`. Still open:
PostgreSQL integration modules need `ARES_TEST_POSTGRES_URL` locally (CI runs them),
Alertmanager delivery, and real production secrets/TLS certificates.

## Phase 0 — capital safety (block release)

Completed 2026-10-21: **0.1 auth**, **0.2 one live-order path + fail-closed kill switch**,
**0.3 validated roster + universal fallback**, **0.4 realistic paper accounting**, and
**0.5 production config enforcement**. Phase 0 is closed. P1-A (durable paper ledger)
was committed as `9c16122` on 2026-10-21; P1-B (approved `/execute` plus client-order
idempotency) followed in the next commit, `feat(paper): require approved execution and
client order ids`. P1-C (paper writer serialization) is committed as `fix(paper): serialize
ledger writers with an advisory lock`. P1.4 (real-PostgreSQL integration job) is committed
as `test(paper): run the ledger suite against real PostgreSQL in CI`. P1.6 (role-based
authorization), the mypy cleanup, P1.5 (degraded health plus Prometheus-backed metrics), and
the Compose bootstrap fixes are committed and pushed at `34ff7b8`; docs reconciliation
`0d55263`, the handoff refresh `e406d5d`, and the conventional docs set are on top. The
Phase 1 Compose exit
was run successfully on 2026-10-21 (portfolio, positions, orders, and promotion record
identical across a full-stack restart). The Phase 2 slices through `88bdfef` passed
GitHub Actions run **39780873063** (feature slices) and **39785044719** (frontend CI)
on all five jobs: `lint`, `test`, `postgres-integration`, `frontend`, and `docker`;
the docs correction `8fb7c5b` passed run **39786478379**. The sixth Phase 2 slice
(read-only multi-turn chat) is verified and recorded in `02-STATUS.md`. The improvement-history
slice `c322f23` passed run **40097868595** on all five jobs, including
`postgres-integration` with all three modules. Phase 1 is closed.

| # | Work | Files | Exit criterion | State |
|---|---|---|---|---|
| 0.1 | Auth on every non-public route + frontend session/API-key flow | `backend/core/dependencies.py`, `backend/main.py`, `backend/routers/**`, `frontend/src/lib/api.ts`, `frontend/src/components/AuthGate.tsx`, `frontend/src/app/login/page.tsx` | Route test enumerates `/api/v1` and fails on any unprotected path; UI sends the header; default/empty key returns 503 | **Done** |
| 0.2 | One fail-closed kill switch across API and runner; route all live orders through `execute_signal` | `live_trading/safety.py`, `live_trading/engine.py`, `agents/execution.py`, `scripts/run_live.py`, `backend/routers/live.py` | Integration test: Redis down → rejected; recovery still requires human re-arm; agent never calls `exchange.create_order`. Shared arm epoch: one `/live/arm` clears every process that had observed the store | **Done** |
| 0.3 | Refresh model roster + universal fallback | `configs/models.yaml`, `agents/models.py` | Every configured ID resolves in the live free catalog; exhausted chain reaches `openrouter/free` | **Done** — the free-only shape is CI-tested, and `.github/workflows/model-catalog.yml` probes the live catalog weekly (requires the `OPENROUTER_API_KEY` secret) |
| 0.4 | Realistic paper accounting: fees, slippage, mark-to-market, short proceeds; gap-through stops, per-symbol slippage, and borrow/funding carry | `paper_trading/engine.py`, `paper_trading/worker.py`, `paper_trading/ledger.py`, `agents/execution.py`, `configs/settings.py`, `backend/routers/trading.py`, `scripts/run_live.py`, schema/migration `0007` | Tests for fee-adjusted fill, intra-trade drawdown, and a profitable short; agent persists actual fill/quantity; a gapped stop fills at the candle open and a per-symbol override falls back to the global rate; carry accrues from `last_accrual_at`, is an open equity liability, and settles into cash/PnL at close | **Done** — extended 2026-11-04 |
| 0.5 | Enforce production config | `docker-compose.prod.yml`, `docker/docker-compose.prod.yml`, `configs/settings.py`, `.env.example` | Compose overlay sets `ENVIRONMENT=production`; validator rejects default API/JWT/DB secrets | **Done** |

## Phase 1 — one source of truth

P1-A completed 2026-10-21 and is committed as `9c16122`: PostgreSQL is the durable paper
ledger (`paper_trading/repository.py`), `PaperTradingLedger` coordinates the cache, and
the API, worker, and runner all use it. `positions.side`, cost, margin, and the equity
curve are persisted; `migrations/versions/` is tracked with one head. A restart-mid-trade
test and a manual PostgreSQL 16 round-trip pass.

P1-B is committed (`feat(paper): require approved execution and client order ids`):
`/execute` requires typed Market Analyst/Quant/Risk
approvals, the server re-runs consensus and derives price/size, and `client_order_id`
rejects duplicates with **409**. Tests and a real-PostgreSQL duplicate/restart check pass.

P1-C is committed (`fix(paper): serialize ledger writers with an advisory lock`): paper
writes take an in-process cache lock and a transaction-scoped PostgreSQL advisory lock
across hydrate → mutate → persist, so API, worker, and runner cannot lose each other's
updates. A writer that cannot get the lock within 10 s fails closed with **503**.

The Phase 1 exit was run on 2026-10-21 against the full `docker/docker-compose.yml` stack:
two concurrent approved fills persisted, all seven services restarted, and portfolio,
positions, orders, and the promotion record matched exactly before and after. A duplicate
`client_order_id` still returned **409** after the restart. Details and the startup fixes
are in `02-STATUS.md`.

| # | Work | Files | Exit criterion | State |
|---|---|---|---|---|
| 1.1 | Durable paper ledger, hydration, atomic persistence | `paper_trading/repository.py`, `paper_trading/ledger.py`, `paper_trading/engine.py`, `paper_trading/worker.py`, `backend/routers/trading.py`, `scripts/run_live.py`, schema/migrations | Restart preserves portfolio, positions, trades, and equity; failed writes restore the cache | **Done (P1-A)** |
| 1.2 | Secure `/execute`: require an approved signal/risk payload or explicitly mark manual paper trades | `backend/routers/trading.py`, `agents/execution.py`, schemas | A request without approval cannot create a position; manual trades are labeled/excluded from promotion | **Done (P1-B, approved-only; no manual path)** |
| 1.3 | Order idempotency + concurrent-writer safety | ledger/repository, order schema | Duplicate client order IDs are rejected; row locking or optimistic versions prevent lost updates across API/worker/runner | **Done (P1-B duplicates, P1-C writer lock)** |
| 1.4 | PostgreSQL integration test in CI | `tests/`, CI workflow | Testcontainers/Compose runs hydrate → fill → restart → close on a real database | **Done (P1.4)**; `postgres-integration` job |
| 1.5 | `/health` returns 503 when degraded; real Prometheus metrics | `backend/main.py`, `backend/core/metrics.py` | Compose healthchecks use the enriched health signal; `/api/v1/metrics` no longer reads `_last_state` | **Done (P1.5, committed and pushed)** |
| 1.6 | Role-based authorization for trading/live controls | auth/JWT/API-key mapping, route tests | Viewer cannot trade; operator/admin required for live start/kill/arm/mode changes | **Done (P1.6, committed and pushed)** |
| 1.E | Compose mid-trade restart exit | `docker/docker-compose.yml`, `docker/backend-entrypoint.sh`, `.gitattributes` | Portfolio, positions, orders, and promotion record identical after a full-stack restart; concurrent fills survive; duplicate IDs still 409 | **Done (2026-10-21)** |

**Exit: met on 2026-10-21.** The full Compose stack was restarted with two open paper
positions. The post-restart JSON matched the pre-restart snapshot for portfolio, positions,
orders, and promotion record; both concurrent fills were present; a duplicate
`client_order_id` returned **409** without changing state. The test used synthetic symbols
so the background paper worker could not mark or stop the positions during the restart;
the `/execute` approval path and PostgreSQL ledger were the real ones. Startup also needed
the LF entrypoint fix, container-internal service hosts, a `0001` stamp when `init.sql`
pre-created the schema, and a Chroma server version/persistence path compatible with the
Python client.

## Phase 2 — product realism and UI

**Data and trust**
- `markets/page.tsx`: **done 2026-10-22** — real candles from
  `GET /api/v1/market/candles`, explicit **Analyze** action (no mount/symbol
  auto-run), `chart.remove()` on unmount, and a concurrent-run guard.
- `settings/page.tsx`: **done 2026-10-22** — loads and saves through
  `GET/PUT /api/v1/settings`; preferences live in the singleton `app_settings` row.
  Safety limits are read-only from the enforcing constants, including the **2%**
  position cap; the API URL comes from `NEXT_PUBLIC_API_URL`; no fake token or
  WebSocket preview remains; labels and `aria-live`/`role="alert"` are in place.
- `live/page.tsx`: **done 2026-10-22** — status and audit load concurrently with
  `Promise.all`; polling pauses while the tab is hidden and resumes on visibility;
  refreshes are single-flight and abort on unmount; control actions force a fresh
  read so stale polls cannot overwrite them. The interval comes from the saved
  `live_refresh_seconds` preference.

**React and accessibility**
- `usePipelinePolling.ts`: **done 2026-10-22; session-scoped 2026-11-29** — polling starts
  after `POST /analyze` is accepted, follows the returned `session_id`, one status request
  at a time, abort on unmount, and 1/2/4/8 s backoff under a 330 s safety timeout (30 s
  beyond the backend's 300 s analysis gate). `runAnalysis` rejects concurrent triggers;
  `refreshStatus` reads the last run without starting one.
- `api.ts`: **done 2026-10-22** — bounded request timeouts, caller `AbortSignal`
  support, and typed `ApiError`/`ApiTimeoutError`; the auth header and 401 redirect
  remain in place.
- Accessibility: **done 2026-10-24** — skip link to `#main-content`, sidebar
  `aria-label`/`aria-current`, labelled live controls, dialog roles/labels/Escape/
  initial focus, strategy-builder labels and `aria-pressed`, and muted-text contrast
  raised to `#8b8b93`/`#a1a1aa`. Lighthouse 13.5.0 scored **100** on `/login` and
  axe-core 4.14.0 reported **0 violations across 16 authenticated route shells**;
  the audit also fixed active-nav contrast, the market chart role, `/live`
  loading/error headings, `/backtests` labels, and chat-log keyboard access.
- Strategy builder: **done 2026-10-22** — drafts persist through
  `GET/POST/PUT /api/v1/strategies`; status, live enablement, and promotion fields
  stay server-owned; the form loads saved drafts and hands supported types to the
  backtest page. A mock-session test suite covers create/list/get/update and the
  404/409/422/503 boundaries.
- Chat: **done 2026-10-22; local fallback 2026-10-24** — `POST /api/v1/chat` sends a
  bounded (1–20 turn) history through a free-tier fallback chain and returns the reply
  plus the model/fallback metadata. The page keeps multi-turn state and sends prior
  turns; the service has no tools and cannot place orders, change modes, promote
  strategies, or bypass a safety gate. A `chat` entry in `configs/models.yaml` holds
  the remote IDs; the separate opt-in `local_chat` entry is appended when enabled or
  used alone when no remote key exists.
- Frontend lint/typecheck/test: **done 2026-10-22** — ESLint 9 flat config
  (`eslint . --max-warnings=0`), `tsc --noEmit`, and Vitest 5 + Testing Library
  (**18 tests**) run in the `frontend` CI job before `pnpm build`.
**Exit:** no page renders invented data; settings round-trip through the API (met
2026-10-22); live/pipeline polling is bounded and pause-aware (met 2026-10-22);
strategy drafts round-trip through the API (met 2026-10-22); chat is multi-turn and
read-only (met 2026-10-22); frontend lint, typecheck, and tests run in CI (met
2026-10-22); axe/Lighthouse pass met 2026-10-24 for the login page and the
authenticated route shells; data-populated states remain an optional follow-up.

**Phase 2 is closed as of 2026-10-24.**

## P1 reliability/safety (post-Phase 2)

- Analysis concurrency, cost budget, deadline, and per-session state: **done
  2026-10-28** — `backend/services/analysis_control.py` bounds concurrent runs
  (default one), enforces a rolling hourly run budget and a stage-start deadline,
  and stores results per `session_id`. The deadline is cleared once execution
  starts, so a timeout cannot cancel a committed fill. `/analyze` and
  `/analyze/stream` return **429** when busy or over budget; `/signal` returns
  **429/504**; `/agents/status` accepts `?session_id=`. See ADR-023 and the
  verified section in `02-STATUS.md`.
- Shared Redis kill-switch arm epoch: **done 2026-10-28** — `KillSwitch.arm()`
  atomically clears the active state and publishes an `arm:` token at
  `ares:kill_switch:arm_epoch`; every process clears its latch when it sees a new
  `arm:` token. A missing token or a recovered store alone never clears a latch. A
  process that latched before its first read needs one further arm. See ADR-024
  and `02-STATUS.md` gap #6.
- Signed, expiring `/execute` approvals: **done 2026-10-28** — `/signal` with
  `execute=false` stops after risk and returns a short-lived JWT bound to the
  symbol, side, and typed payload digest; `/execute` verifies it before consensus.
  See ADR-025 and `02-STATUS.md` gap #2.
- Scheduled live-catalog validation: **done 2026-10-30** —
  `.github/workflows/model-catalog.yml` runs `scripts/test_free_models.py` weekly
  and on demand, and fails when a critical agent has no working model. The first
  scheduled run (2026-11-02, **41478654653**) failed closed because the
  `OPENROUTER_API_KEY` repository secret is missing; add it, then run
  `workflow_dispatch`. See `02-STATUS.md` gap #9.
- Paper realism slice 1 — gap-through stop fills and per-symbol slippage: **done
  2026-11-03** — `check_sl_tp` accepts the candle open and fills a gapped stop at
  that open; `PAPER_TRADING_SLIPPAGE_BY_SYMBOL` overrides the global rate with
  global fallback.
- Paper realism slice 2 — borrow/funding carry: **merged 2026-11-04 as `b49223a`** — annualized
  `PAPER_TRADING_BORROW_RATE_PCT` (shorts) and `PAPER_TRADING_FUNDING_RATE_PCT`
  (longs), with per-symbol JSON overrides, accrue from `last_accrual_at`, show as
  an equity liability while open, and settle into cash/PnL at close. Persistence:
  `positions.carry_cost`/`last_accrual_at`, `trade_history.carry_cost`, migration
  `0007`.
- Paper realism slice 3 — partial fills/liquidity: **implemented 2026-11-04**
  (ADR-027) — IOC market orders capped at
  `PAPER_TRADING_MAX_VOLUME_PARTICIPATION_PCT` of candle volume, volume-limited
  stop/TP exits, partial closes with proportional commission/carry allocation, and
  partial-aware persistence (`partially_filled` status, per-lot trade history) with
  no schema change. All paper-realism slices are now implemented.
- Manual reconciliation of pre-P1-A short positions migrated as long: **open** —
  operational, needs production database access. See `02-STATUS.md` gap #10.

## Phase 3 — hygiene

- Keep `mypy .` green (clean on 218 files as of 2026-11-29).
- Keep verified numbers out of README; it points at `02-STATUS.md` as the single
  source of truth. Re-check roadmap status when a slice lands.
- Improvement engine: **metric rename and unsafe suggestion removed 2026-10-24;
  durable history and pipeline wiring landed 2026-10-24.** `win_rate` is now
  `execution_rate` (it measured executed/total), and the decline record no longer
  proposes lowering consensus confidence to 75%. `reflection_runs` and
  `improvement_records` (migration `0006`) persist history; a best-effort post-run
  hook analyzes it after every `/analyze` and live-runner pipeline pass. Remaining:
  suggestions are not linked to the exact config field they would change.
- Prometheus alert rules and one monitoring set: **done 2026-10-24** — 7 rules in
  `docker/monitoring/alert-rules.yml` (availability, 5xx rate, p95 latency, agent
  errors, fallback spike, live-order failure, kill switch), validated with
  `promtool`; both compose files mount the tracked set. Remaining: an Alertmanager
  target for delivery.
- Branch and Dependabot cleanup: **done 2026-10-26** — nine merged remote branches
  were deleted 2026-10-25 and the green Dependabot PRs #57, #56, and #67 landed.
  #114 consolidated 14 more bumps; #116 ported `lightweight-charts` v5 and closed
  #82; #104/#105/#106/#75 were closed as superseded by #115. The merged branches
  from #114/#115/#116 still exist and can be pruned with approval.

## Guardrails

- No phase may weaken a safety gate (see `01-SPEC.md`).
- Every change updates `02-STATUS.md` and the routed `CONTEXT.md` if the folder’s job changed.
- Code moves are a separate, explicitly approved change (ADR-002).
