# BrowserOps roadmap

The roadmap prioritizes a measurable customer-operations workflow. Checked items
describe implemented scope; model quality and production readiness require their
own evidence.

## R24 scope closure

- [x] Read paginated tables, recover known faults and preserve source screenshots.
- [x] Compare page-level ReAct, rule recovery and candidate grounding separately.
- [x] Evaluate original requests and executed goals independently on new synthetic tasks.
- [x] Connect confirmed Chinese requests to isolated workspace page reads and verified replay.

See [R24](ROUND24.md) for the supported paths and acceptance checks. Open items
below are possible extensions beyond the single-host synthetic project.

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
- [x] Durable leases, heartbeat, cancellation, and stale-run recovery added in Round 5 below.

## Phase 6 — durable read-only runtime (Round 5)

- [x] Atomic cross-connection idempotent submission and exclusive task claims.
- [x] Database-clock leases, fresh attempt tokens, heartbeat, and stale-result fencing.
- [x] Persistent attempt budgets and bounded recovery of expired supported read-only tasks.
- [x] Queued/running cancellation, terminal-result precedence, and lifecycle events.
- [x] Supervised attempt subprocesses, loop-mode workers, deadlines, and signal-driven shutdown.
- [x] Separate attempt evidence directories and persisted current-attempt path binding.
- [x] Transactional queue schema migration with conservative handling of old running tasks.
- [x] Workbench automatic refresh, cancellation, result details, and activity timeline.
- [x] Explicit compatible-provider enablement checked by both queue API and worker.
- [x] Concurrency, recovery, migration, cancellation, worker, and workbench acceptance tests.

This is a local SQLite queue shared by multiple processes on one host. Recovery
can repeat read operations and provider requests; it does not guarantee exactly-once
execution or billing. A supervised child process is not a production security
sandbox. CI outcomes must be checked against the actual code revision. See
[Round 5](ROUND5.md).

## Phase 7 — authenticated policy and approved execution

- [x] Local password authentication, revocable sessions, Origin/CSRF checks (Round 6).
- [x] Workspace-specific databases, queues, evidence roots, and viewer/operator/approver/admin RBAC.
- [x] Trusted task provenance, per-attempt workspace capabilities, and worker/database binding.
- [x] Workspace membership administration, security events, and safe legacy-data copy/import.
- [x] Session, role, cross-workspace, capability, revocation, and real workbench acceptance tests.
- [ ] Federated OIDC/SSO, MFA, and production account recovery.
- [x] Bind local CRM approvals to immutable payloads, customer snapshots, expiry, and revocable user authority (Round 7).
- [x] Separate human approval from explicitly authorized local execution, with current session and role checks under database locks.
- [x] Commit local follow-up and operation receipt atomically; reconcile lost acknowledgements and unavailable/mismatched readback without repeating writes.
- [x] Exercise approval/execution/recovery through HTTP and real Chromium acceptance tests.
- [x] Rootless Chromium isolation for secure workers with an independent host read broker and real kernel/browser acceptance (Round 8).
- [ ] Connector-specific external write ledger, unknown-outcome verification, and safe retry semantics.
      The Round 7 local SQLite transaction does not extend to a remote CRM, and
      the Round 5 read-only recovery policy does not authorize retrying writes.
- [ ] Enable a narrow approved-write agent path only after those gates are enforced.
- [ ] PostgreSQL and migrations when shared deployment requires them.

Round 6 authenticates the application APIs and read-only agent queue. Round 7 closes
the separate human-controlled local approval/execution workflow. Neither introduces
an autonomous agent write tool. See [Round 6](ROUND6.md) for identity and workspace
isolation, and [Round 7](ROUND7.md) for the approved-operation contract and its local
transaction boundary. [Round 8](ROUND8.md) adds the separate Chromium kernel
boundary; Python/Node and the independent grader remain trusted host processes.

## Phase 8 — broader evaluation and release

- [x] Expand public business tasks to five goal families, including customer/support joins, and version their acceptance contracts (Round 11).
- [x] Repeat public regression tasks with a bound dataset, reproducible ordering, failure-inclusive statistics and per-task consistency checks (Round 11).
- [ ] Preserve a truly unseen suite for live-model comparison; public fixture splits
      alone are not evidence of model generalization.
- [ ] Compare the controlled agent with pinned Browser Use and deterministic baselines.
- [x] Add real kernel isolation, route-bypass Chromium probes, parent-death checks and broker failure injection.
- [x] Add fixture-only secure worker load measurements, independently verified throughput, and actual cancellation/SIGKILL lease-recovery probes with replayable evidence (Round 9).
- [x] Bind attempt capabilities to active leases and guard actual business reads; verify HTTP denial after cancellation or natural lease expiry/takeover while the old token TTL remains live (Round 10).
- [ ] Measure larger repeated workloads on a specified staging host before setting service objectives or capacity claims.
- [ ] Add external-connector verification and deployment-specific isolation/resource acceptance.
- [x] Durable workspace evidence archives, role-based downloads, bounded portable verification, retention and audit export (Round 12).
- [x] Quiescent host backup/restore with maintenance locking, fresh-destination validation and session/capability revocation (Round 13).
- [x] Installable wheel/dependency bundle, actual systemd service acceptance, scoped operational readiness and supervisor/queue/evidence metrics (Round 13).
- [ ] Deployment-specific object storage, off-host replication, scheduled backups, and host capture-directory retention.
- [ ] Signed production releases, external TLS/deployment acceptance, collector credentials and operational alert delivery.
- [ ] Introduce a durable workflow engine only when measured recovery needs justify it.

## Technology integration policy

See [Technology Adoption Matrix](TECHNOLOGY_ADOPTION_MATRIX.md). Hermes remains an
external orchestrator candidate through a future narrow MCP boundary. Additional
orchestrators, browser adapters, Computer Use, and learning infrastructure need a
specific product requirement and evaluation before adoption.
