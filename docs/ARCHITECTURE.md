# BrowserOps Architecture

## Product boundary

BrowserOps is an enterprise browser-operations product, not a general-purpose chat UI. Its first vertical slice is a CRM + support-ticket workflow: retrieve context, prepare a follow-up proposal, obtain human approval, execute a bounded write, independently verify the postcondition, and retain evidence.

## Current implementation versus target

| Capability | Current demo | Target |
|---|---|---|
| CRM and ticket data | Deterministic local fixtures | Pluggable enterprise connectors |
| Persistence | SQLite-backed demo store | PostgreSQL for shared deployment |
| User interface | Lightweight browser UI | Full Next.js operations workbench |
| Agent planning | Not yet implemented | Single-agent task planner |
| Browser execution | Browser Use baseline adapter only | Controlled Playwright executor |
| Approval | Demo approval workflow | Authenticated RBAC and approval policy |
| Verification | Demo store postcondition check | Independent read-only verifier per connector |
| Evidence | Proposal and decision records | Immutable trace/artifact evidence |
| Runtime | Synchronous demo API | Durable worker/runtime when long-running tasks require it |
| Evaluation | Seed OpsBench fixtures | Held-out business benchmark and failure/security suites |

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

The model never receives unrestricted host access. Browser Use 1.0's persistent Python REPL is a research baseline and is not considered a sandbox. Untrusted tasks must not run through that adapter.

## Cloud-first engineering

- GitHub branches and pull requests are the source of truth.
- GitHub Actions runs provider-free unit, integration, static, and fixture tests.
- Codespaces/devcontainer provides a reproducible cloud development environment.
- Dependabot proposes dependency updates.
- CodeQL scans first-party code.
- GitHub Releases and GHCR are introduced when a deployable artifact exists.
- GitHub-hosted runners validate CPU/API behavior; they do not replace local GPU, real identity-provider, or production-browser validation.

## Technology decisions

- FastAPI and Pydantic: API and request/response contracts.
- SQLite in the deterministic demo and CI; PostgreSQL for shared deployment.
- Playwright: planned controlled browser executor.
- Browser Use: pinned upstream comparison baseline.
- A small single-agent harness: planned decision loop.
- Temporal: deferred until durable long-running execution is required.
- Stagehand and WebMCP: optional adapters after the Playwright vertical slice is measured.
- MCP: expose a stable tool boundary after internal action schemas stabilize.
- A2A, multi-agent, Computer Use, and RL: deferred until a real product requirement and evaluation justify them.

## Security invariants

- Read-only by default.
- Side effects require explicit approval.
- Approval binds to an immutable proposal payload.
- Idempotency key is required for writes.
- Unknown outcomes are verified before retry.
- Secrets are never placed in prompts or committed.
- Demo reset functions are not exposed as unauthenticated production endpoints.
- Browser execution must be isolated from the developer host before untrusted workloads are allowed.
