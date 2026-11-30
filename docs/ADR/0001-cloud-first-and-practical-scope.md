# ADR 0001: Cloud-first development and practical product scope

- Status: Accepted
- Date: 2026-11-30

## Context

BrowserOps previously accumulated a broad list of agent frameworks and emerging protocols before delivering a complete business workflow. The repository currently contains a deterministic FastAPI CRM/ticket demo, two OpsBench seed tasks, and a Browser Use 1.0.4 baseline adapter. The next milestone must demonstrate useful behavior, not framework count.

## Decision

1. Use GitHub as the engineering source of truth: feature branches, PRs, Actions, Dependabot, CodeQL, and Codespaces.
2. Focus v1 on customer operations: retrieve CRM/ticket context, prepare follow-up proposals, require approval, execute idempotently, verify, and audit.
3. Keep the current demo deterministic and provider-free.
4. Use Playwright for the future controlled executor; keep Browser Use as a comparison baseline.
5. Use SQLite for the isolated demo/CI path and migrate to PostgreSQL for shared multi-user deployment.
6. Implement one bounded Agent loop before introducing multi-agent orchestration.
7. Defer Temporal, Stagehand, WebMCP, A2A, Computer Use, and RL until a measurable requirement exists.

## Consequences

- The first vertical slice is smaller and easier to test.
- The product has a concrete user and measurable workflow.
- Some advanced integrations are delayed, but can be added behind stable interfaces.
- Cloud CI can verify most API and deterministic business behavior without paid model calls or local GPU access.
