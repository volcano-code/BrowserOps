# BrowserOps

**An approval-first browser operations platform for enterprise customer workflows.**

BrowserOps helps operations teams inspect customer and support-ticket data, prepare follow-up proposals, approve business writes, verify the resulting records, and retain an auditable trail. The first product slice is a CRM + customer-support operations demo.

## What works today

- Deterministic CRM data: 100 synthetic customers.
- Support-ticket data: 60 synthetic tickets linked to customers.
- Customer worklist with priority and inactivity filters.
- Support-ticket filters and customer detail.
- Browser-based operations workspace served by FastAPI.
- SQLite persistence for customer, ticket, approval, and follow-up records.
- Follow-up proposals that do not mutate CRM business data.
- Human approval and rejection workflow.
- Idempotent approval-bound follow-up creation.
- Independent postcondition verification against persisted SQLite state.
- A controlled Playwright read-only executor with typed actions, per-run browser context, origin allowlist, and evidence records (Round 2).
- A bounded deterministic browser task runner; it is not yet an LLM-driven autonomous agent.
- Provider-free API and browser integration tests in GitHub Actions.

**Not implemented yet:** autonomous LLM planning, external CRM connectors, production authentication/RBAC, hardened network/OS sandbox, PostgreSQL deployment, production-grade immutable audit storage, and production multi-tenant deployment.

## Product workflow

1. User filters customers who need attention.
2. User reviews related support tickets.
3. User submits a follow-up proposal.
4. An operator approves or rejects the proposal.
5. An approved proposal creates exactly one follow-up task.
6. The system independently verifies the saved customer, title, and status.
7. The operator reviews the saved result and audit state.

The browser executor can now read the CRM UI and change local filter controls, but cannot submit business writes. The demo approval API is for local/cloud evaluation only and is not a substitute for production authentication or RBAC.

## Run the demo

Requirements: Python 3.12 and uv.

```bash
uv sync --locked --dev
uv run pytest -q
uv run python -m browserops_demo
```

Open http://127.0.0.1:3100.

## Controlled browser executor

Install Chromium and run the browser integration suite:

```bash
uv run playwright install --with-deps chromium
uv run pytest tests/test_browser_executor.py -q
```

The executor only accepts `navigate`, `observe`, `read_text`, `select_option`, and `screenshot`. It rejects unapproved origins and records action evidence. This is an application-level control, not a hardened OS/network sandbox. Do not run untrusted sites or production credentials through it yet.

## Cloud-first development

GitHub is the source of truth. GitHub Actions runs tests, browser integration checks, Ruff, Pyright, OpsBench validation, and CodeQL. Codespaces uses `.devcontainer/devcontainer.json`; Dependabot checks dependencies.

See:
- [Product requirements](docs/PRD.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Cloud development](docs/CLOUD_DEVELOPMENT.md)
- [Round 2 browser executor](docs/ROUND2.md)
- [Technology adoption matrix](docs/TECHNOLOGY_ADOPTION_MATRIX.md)
- [Roadmap](docs/ROADMAP.md)
- [OpsBench](evals/opsbench/README.md)

## Upstream foundation

- [Browser Use](https://github.com/browser-use/browser-use) 1.0.4
- Upstream commit: `480d0bd508ce10dcf27a4716f2f87355a08e8372`
- License: MIT; attribution is preserved in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
