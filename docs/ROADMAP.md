# BrowserOps roadmap

The roadmap prioritizes a measurable customer-operations workflow. Checked items
describe implemented scope; model quality and production readiness require their
own evidence.

## Phase 0 — repository and provenance

- [x] Downstream repository and upstream MIT attribution.
- [x] Browser Use 1.0.4 pin and recorded upstream commit.
- [x] Explicit product and execution boundaries.

## Phase 1 — cloud development foundation

- [x] Python 3.12, uv project, and dependency lockfile.
- [x] GitHub Actions tests, lint, type checking, and fixture validation.
- [x] Codespaces devcontainer, Dependabot, and CodeQL workflows.
- [x] PR and issue templates.

## Phase 2 — CRM and support demo

- [x] Deterministic customer/ticket fixtures and SQLite persistence.
- [x] Customer filters, details, support tickets, and browser workspace.
- [x] Follow-up proposals separated from business writes.
- [x] Demo approval/rejection, idempotent writes, and follow-up verification.
- [x] Round 1 cloud integration checks.

## Phase 3 — controlled browser execution (Round 2)

- [x] Typed Playwright actions and per-run BrowserContext lifecycle.
- [x] Origin guard and deterministic runner with step limit.
- [x] Action evidence, screenshots, and content hashes.
- [x] Chromium E2E tests validated on the Round 2 branch.

## Phase 4 — bounded read-only agent (Round 3)

- [x] Strict typed goals, decisions, rows, and complete answers.
- [x] Bounded context builder with explicit untrusted observation labels.
- [x] Single-agent observe/decide/act loop and narrow domain tool registry.
- [x] Explicit compatible model gateway, offline adapter tests, and fixture provider.
- [x] Step/time/context/output limits and reported-token stopping threshold.
- [x] Grounded completion checks and independent same-database read-only grader.
- [x] Path/query/method/filter policy, blocked redirects, and blocked WebSockets.
- [x] Local event journals, run summaries, browser evidence, and replay integrity checks.
- [x] Executable read-only evaluation suite and failure-path tests.
- [x] CLI commands for isolated demo, existing demo, evaluation, and replay.
- [ ] Validate an explicitly configured real model on a fixed suite and code revision.
- [ ] Measure live-model reliability, prompt-injection behavior, latency, and cost.

Fixture-provider success validates the integrated execution and grading path. It is
not a language-model benchmark. Round 3 does not expose autonomous writes or claim
general website autonomy.

## Phase 5 — Agent workbench and queued execution (Round 4)

- [x] Persistent demo Agent run records and idempotent task submission.
- [x] API for enqueueing, listing, and inspecting Agent runs.
- [x] Workbench UI for typed read-only task submission and run history.
- [x] Separate single-run worker using the guarded browser and independent grader.
- [x] Cloud tests for queue idempotency, state transitions, and real Chromium worker execution.
- [ ] Durable multi-worker leases, heartbeat, cancellation, and stale-run recovery.
- [ ] Authentication/RBAC and workspace isolation before exposing the task API outside the demo.

## Phase 6 — authenticated policy and approved execution

- [ ] Authentication, workspace isolation, and RBAC.
- [ ] Bind approvals to immutable operation payloads and relevant user authority.
- [ ] Rootless isolated browser worker with independent network egress policy.
- [ ] Durable operation ledger, unknown-outcome verification, and safe retry semantics.
- [ ] Enable a narrow approved-write agent path only after those gates are enforced.
- [ ] PostgreSQL and migrations when shared deployment requires them.

## Phase 7 — broader evaluation and release

- [ ] Expand high-quality business tasks and version their acceptance contracts.
- [ ] Preserve a truly unseen suite for live-model comparison; public fixture splits
      alone are not evidence of model generalization.
- [ ] Compare the controlled agent with pinned Browser Use and deterministic baselines.
- [ ] Add external-connector verification, more failure injection, and isolation tests.
- [ ] Durable evidence storage, access controls, retention, and audit export.
- [ ] Deployable packaging, release validation, and operational monitoring.
- [ ] Introduce a durable workflow engine only when measured recovery needs justify it.

## Technology integration policy

See [Technology Adoption Matrix](TECHNOLOGY_ADOPTION_MATRIX.md). Hermes remains an
external orchestrator candidate through a future narrow MCP boundary. Additional
orchestrators, browser adapters, Computer Use, and learning infrastructure need a
specific product requirement and evaluation before adoption.
