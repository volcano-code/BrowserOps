# BrowserOps Architecture

## Product boundary

BrowserOps is an enterprise browser-operations product, not a general-purpose chat UI. Its first vertical slice is a CRM + support-ticket workflow: retrieve context, prepare a follow-up proposal, obtain human approval, execute a bounded write, independently verify the postcondition, and retain an auditable trail.

## Current implementation versus target

| Capability | Current implementation | Target |
|---|---|---|
| CRM and ticket data | 100 customers and 60 deterministic tickets | Pluggable enterprise connectors |
| Persistence | SQLite-backed demo store | PostgreSQL for shared deployment |
| User interface | Browser-based operations workspace | Richer multi-user workbench |
| Agent planning | Not yet implemented | Bounded model-backed single-agent planner |
| Browser execution | Playwright read-only controlled session + Browser Use comparison adapter | Sandboxed read/write executor after policy gates |
| Approval | Demo approval workflow | Authenticated RBAC and immutable approval binding |
| Verification | Demo store postcondition check | Independent read-only verifier per connector |
| Evidence | In-memory action evidence and screenshot artifacts | Durable immutable evidence store |
| Runtime | Deterministic bounded read-only runner | Durable runtime when long-running tasks require it |
| Evaluation | Eight seed OpsBench tasks and automated integration tests | Held-out business benchmark and failure/security suites |

## Runtime boundaries

1. **Task/API layer** accepts a task and validates its declared scope.
2. **Planner** (future) turns the request into a bounded plan and structured actions.
3. **Policy engine** checks tenant, user, target, action type, risk, and budget.
4. **Approval service** obtains an explicit decision for side effects.
5. **Executor** performs only typed, allowlisted browser actions.
6. **Operation ledger** records an idempotency key and action lifecycle.
7. **Verifier** independently reads the target system and checks postconditions.
8. **Evidence service** stores event metadata, hashes, screenshots, and artifacts.
9. **Observability** records traces, cost, latency, and failure categories.

The model must never receive unrestricted host access. Browser Use 1.0's persistent Python REPL is a research baseline and is not considered a sandbox. The Round 2 Playwright origin allowlist is an application-level guard, not an OS or network sandbox.

## Cloud-first engineering

- GitHub branches and pull requests are the source of truth.
- GitHub Actions runs provider-free API and browser integration tests, static checks, and fixture validation.
- Codespaces/devcontainer provides a reproducible cloud development environment.
- Dependabot proposes dependency updates.
- CodeQL scans first-party code.
- GitHub Releases and GHCR are introduced when a deployable artifact exists.
- GitHub-hosted runners validate CPU/API/browser behavior; they do not replace local GPU, real identity-provider, or production-browser validation.

## Technology decisions

- FastAPI and Pydantic: API and action contracts.
- SQLite in deterministic demo/CI; PostgreSQL for shared deployment.
- Playwright: controlled read-only browser executor.
- Browser Use 1.0.4: pinned upstream comparison baseline only.
- Bounded deterministic harness first; model-backed single-agent planner is the next milestone.
- Temporal: deferred until durable long-running execution is required.
- Stagehand and WebMCP: optional adapters after Playwright is measured.
- MCP: expose a stable tool boundary after internal action schemas and policy checks stabilize.
- Hermes Agent: external orchestrator candidate through MCP; do not embed its second agent runtime.
- A2A, multi-agent, Computer Use, and RL: deferred until a real product requirement and evaluation justify them.

## Security invariants

- Read-only by default.
- Browser executor cannot represent business writes.
- Side effects require explicit approval.
- Approval binds to an immutable proposal payload.
- Idempotency key is required for writes.
- Unknown outcomes are verified before retry.
- Secrets are never placed in prompts or committed.
- Demo reset functions are not exposed as unauthenticated production endpoints.
- Browser execution must be isolated from the developer host with network egress enforcement before untrusted workloads are allowed.
