# BrowserOps technology adoption matrix

Last reviewed: 2026-12-01

This is a decision register, not a promise to integrate every trending framework. A technology is adopted only when it solves a demonstrated product requirement and passes a measurable acceptance test.

## Product boundary

BrowserOps is the controlled, auditable business-execution layer for CRM and support workflows. It should own authorization, action policy, operation evidence, business postconditions, and reliability. It should not become a second general-purpose personal assistant or a bundle of competing agent frameworks.

## Adopt now — core path

| Technology | Role | Decision / acceptance |
|---|---|---|
| Browser Use | Upstream browser-agent comparison baseline | Keep pinned at 1.0.4 for reproducible comparison; never treat its Python REPL as a sandbox |
| Playwright | Controlled browser execution | Implement typed read-only actions first; same-origin guard, per-run context, evidence, and E2E tests |
| FastAPI + Pydantic | API and strict action contracts | Keep as the service boundary |
| SQLite in demo / PostgreSQL later | Deterministic demo and shared deployment | SQLite now; PostgreSQL only when multi-worker or multi-user deployment begins |
| Single-agent harness | Bounded plan/observe/act loop | Implement one bounded loop with step/time/token budgets; no framework sprawl |
| Policy + approval + operation ledger | Business safety | Required before enabling any external write |
| Independent verifier | Ground-truth postcondition checks | Required for success status |
| GitHub Actions + Codespaces | Cloud-first engineering | Provider-free tests and browser E2E on hosted Chromium |

## Adapter later — integrate behind stable interfaces

| Technology | What it contributes | Integration boundary |
|---|---|---|
| Hermes Agent (NousResearch) | Broad agent toolsets, browser automation, terminal/files, memory/session search, Skills, scheduled tasks, delegation, multiple terminal backends | Do not embed Hermes as BrowserOps' core runtime. Once BrowserOps has a stable MCP server, expose approved BrowserOps operations as MCP tools so Hermes can delegate a bounded business task to BrowserOps. Keep BrowserOps policy and verifier authoritative. |
| Stagehand | Semantic Observe / Act / Extract and browser session features | Optional browser adapter; compare against Playwright on the same benchmark before adoption |
| OpenHands Software Agent SDK | Agent Server, workspaces, tools, events, REST/WebSocket clients | Evaluate only for a future coding-agent/developer-automation connector; it is not the BrowserOps business workflow runtime |
| Agno / AgentOS | Agent runtime, persistence, RBAC, background runs, MCP and HITL | Compare with Temporal + custom harness if BrowserOps grows into a general multi-agent platform; do not run both runtimes in v1 |
| Mastra | TypeScript agent/workflow framework and frontend integration | Evaluate only if the product moves to a TypeScript-first agent backend; current Python + FastAPI stack is adequate |
| MCP | Standard tool discovery and invocation | Implement after internal action schema and authorization boundary stabilize; map each MCP tool to a policy-checked action |
| Agent Skills | Reusable workflow instructions and progressive disclosure | Use versioned, reviewed Skills for CRM procedures; a Skill is untrusted guidance, never an authorization grant |
| Temporal | Durable workflow orchestration, retries, timers, human waits | Add when real long-running tasks, worker failover, or durable waits exceed the current database-backed job model |
| Langfuse | LLM traces, prompt versions, cost and evaluation UI | Add when a model-backed planner exists and traces contain useful model spans |
| OpenTelemetry | Standard traces, metrics, logs | Add to API, browser worker and verifier as the execution pipeline expands |
| NVIDIA OpenShell / gVisor | Stronger agent execution isolation | Evaluate in a separate worker proof-of-concept; do not assume it replaces network policy or application authorization |

## Evaluate — controlled experiments before selection

| Technology | Evaluation question |
|---|---|
| Pydantic AI | Does its typed tool interface reduce custom harness code without hiding the execution policy? |
| LangGraph | Does a graph add value for branching and approval workflows beyond a small explicit state machine? |
| OpenAI Agents SDK / Responses tools | Can a hosted agent call BrowserOps tools while BrowserOps retains final authorization and evidence? |
| Google ADK / Microsoft Agent Framework | Compare only if a target employer or integration requires that ecosystem |
| BrowserGym / WorkArena / WebArena | Which benchmark tasks can be reproduced with stable environment and licensing? |
| OSWorld | Add only when desktop GUI control becomes a product requirement |
| OpenAI / Anthropic / Gemini Computer Use | Provider adapters for desktop or inaccessible UI; not required for DOM-first web workflows |
| Browser Use Cloud / Browserbase | Managed browser infrastructure comparison; account, privacy, cost and egress controls must be measured |

## Defer — no current product justification

- A2A multi-agent collaboration: BrowserOps currently owns one bounded business task and has no independent peer-agent requirement.
- Multi-agent swarms: increases orchestration and debugging cost before single-agent reliability is established.
- Agentic RL / Agent Lightning: wait for a stable evaluator, high-quality trajectories, and a measurable training objective.
- GraphRAG / vector database: current CRM filters and relational joins are deterministic; semantic retrieval is not yet needed.
- Kubernetes: unnecessary for the first single-workflow product release.
- Multiple simultaneous agent runtimes: avoid competing sources of truth for state, retries, and tool permissions.

## Hermes Agent: specific decision

Hermes is relevant and should not be ignored. Its upstream project documents a broad built-in tool registry, including browser, terminal, files, memory, session search, delegation, cron, and MCP tools; browser automation through persistent browser sessions and CDP; reusable Skills compatible with the Agent Skills open standard; and multiple terminal backends including local, Docker, SSH and hosted sandbox backends.

However, Hermes already contains its own general-purpose agent loop and browser execution. Forking or embedding its whole runtime would duplicate Browser Use, BrowserOps orchestration, and the permission model.

**Chosen integration:** Hermes is an external orchestrator/client. BrowserOps will expose a narrow MCP surface later, for example: `crm.find_customers` (read-only), `crm.get_customer_context` (read-only), `crm.propose_followup` (proposal only), `crm.get_operation_status`, and `crm.verify_followup`. A separate, policy-gated approval action may be added after authentication/RBAC. Hermes must never bypass BrowserOps authorization or call an unrestricted browser executor to perform BrowserOps business writes.

Upstream:
- https://github.com/NousResearch/hermes-agent
- https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/tools.md
- https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/browser.md

## Full-stack technology baseline

| Layer | Baseline | Notes |
|---|---|---|
| Frontend | Next.js + React + TypeScript | Add a separate frontend app when the product needs a richer SPA/workbench; current demo UI is intentionally lightweight |
| UI | Tailwind CSS + accessible component primitives | Avoid decorative complexity before task workflow is stable |
| AI UI | Vercel AI SDK | Optional; SSE and explicit event schema are sufficient for the current demo |
| Backend | Python 3.12 + FastAPI + Pydantic | Current project baseline |
| Persistence | SQLite now; PostgreSQL + Alembic later | Keep repositories portable |
| Browser | Playwright controlled executor | Current Round 2 milestone |
| Workflow | Explicit bounded state machine now; Temporal later | Choose based on measured durability requirements |
| Observability | OpenTelemetry; Langfuse optional | Do not send secrets or raw sensitive page content into traces |

## Review cadence

Review this matrix at each release, not every time a new repository trends. For each proposed addition record user problem, measurable benefit, security boundary, maintenance cost, benchmark, and fallback path.
