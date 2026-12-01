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
- [x] Cloud CI for the round-one branch.

## Phase 3 — controlled browser execution (Round 2)

- [x] Playwright typed action schema.
- [x] Per-run BrowserContext and page lifecycle.
- [x] Same-origin request guard.
- [x] Read-only action runner with step budget.
- [x] Action evidence and screenshot hashing.
- [x] Cloud Chromium E2E tests (pending first green run on Round 2 branch).

## Phase 4 — model-backed Agent decision loop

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
- [ ] Temporal only if measured durability needs justify it.

## Phase 6 — evidence, evaluation, and deployment

- [ ] Durable evidence artifacts and audit export.
- [ ] Expand OpsBench to 30–50 high-quality tasks.
- [ ] Independent graders and held-out test split.
- [ ] Browser Use baseline and Playwright deterministic baseline.
- [ ] Failure injection and security tests.
- [ ] Docker Compose deployment and GitHub Release.

## Technology integration policy

See [Technology Adoption Matrix](TECHNOLOGY_ADOPTION_MATRIX.md). Hermes Agent is an external orchestrator candidate through MCP, not a second embedded runtime. Stagehand, WebMCP, A2A, Computer Use, OpenShell, and Agentic RL are introduced only when a benchmark or product requirement justifies them.
