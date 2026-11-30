# BrowserOps roadmap

The roadmap prioritizes a useful customer-operations workflow before adding optional frameworks.

## Phase 0 — repository and provenance

- [x] Create downstream repository.
- [x] Pin Browser Use 1.0.4 and record upstream commit.
- [x] Preserve upstream MIT notice.
- [x] Define safety boundary.

## Phase 1 — cloud-first engineering foundation

- [x] Python 3.12 / uv project and lockfile.
- [x] GitHub Actions CI for tests, lint, type checking, and fixture validation.
- [x] Codespaces devcontainer.
- [x] Dependabot configuration.
- [x] CodeQL workflow.
- [x] PR and issue templates.

## Phase 2 — CRM + support demo vertical slice

- [x] Deterministic customer and ticket fixtures.
- [x] SQLite persistence for demo and CI.
- [x] Customer worklist filters and customer detail.
- [x] Support-ticket filters.
- [x] Browser-based operations workspace.
- [x] Follow-up proposal separated from business write.
- [x] Human approval/rejection.
- [x] Idempotent approval-bound follow-up creation.
- [x] Independent follow-up postcondition verification.
- [x] Cloud CI fully green on the round-one branch (pytest, Ruff, Pyright, OpsBench, compileall).
- [ ] Codespaces runtime smoke test.

## Phase 3 — controlled browser execution

- [ ] Add Playwright executor with typed allowlisted actions.
- [ ] Browser context isolation and artifact capture.
- [ ] Read-only BrowserOps task runner against the demo UI.
- [ ] Keep Browser Use as baseline comparator.

## Phase 4 — agent decision loop

- [ ] Model gateway with capability metadata.
- [ ] Single-agent planner and bounded action loop.
- [ ] Context builder and structured action schema.
- [ ] Cost, step, and time budgets.
- [ ] No autonomous write actions before policy and approval gates.

## Phase 5 — production-grade safety and reliability

- [ ] Authentication, workspace isolation, and RBAC.
- [ ] Policy engine and immutable approval payload binding.
- [ ] Rootless browser worker and network egress policy.
- [ ] Durable operation ledger and unknown-outcome handling.
- [ ] PostgreSQL and Alembic migrations.
- [ ] Durable runtime only when long-running workflow requirements justify it.

## Phase 6 — evidence, evaluation, and deployment

- [ ] Evidence artifacts and audit export.
- [ ] Expand OpsBench to 30–50 high-quality business tasks.
- [ ] Independent graders and held-out test split.
- [ ] Browser Use baseline and Playwright deterministic baseline.
- [ ] Failure injection and security tests.
- [ ] Docker Compose deployment and GitHub Release.

## Deferred research

Stagehand, WebMCP, MCP server exposure, A2A, multi-agent orchestration, Computer Use, OpenShell, and Agentic RL remain optional research directions. Add them only when a measured product requirement justifies the integration.
