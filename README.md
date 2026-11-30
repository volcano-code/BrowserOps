# BrowserOps

**An approval-first browser operations platform for enterprise customer workflows.**

BrowserOps helps operations teams inspect customer and support-ticket data, prepare follow-up proposals, approve business writes, verify the resulting records, and retain an auditable trail. The first product slice is a CRM + customer-support operations demo.

## What works today

- Deterministic CRM data: 100 synthetic customers.
- Support-ticket data: 60 synthetic tickets linked to customers.
- Customer worklist with priority and inactivity filters.
- Support-ticket filters and customer detail.
- Browser-based operations dashboard served by FastAPI.
- Follow-up proposals that do not mutate CRM data.
- Human approval and rejection workflow.
- Idempotent approval-bound follow-up creation.
- Independent postcondition verification against persisted SQLite state.
- SQLite persistence across demo server restarts.
- Provider-free API integration tests and GitHub Actions CI.

**Not implemented yet:** autonomous LLM planning, external CRM connectors, controlled Playwright execution, production authentication/RBAC, isolated browser sandbox, PostgreSQL deployment, and production-grade immutable audit storage. The current UI uses an operator-prepared proposal; it does not claim to be an autonomous AI agent.

## Product workflow

1. Filter customers who need attention.
2. Review their related support tickets.
3. Submit a follow-up proposal.
4. Approve or reject the proposal.
5. On approval, create exactly one follow-up task.
6. Independently verify the saved customer, title, and status.
7. Review the follow-up in the operations workspace.

No business record is created when a proposal is submitted. The demo approval flow is for local evaluation only and is not a substitute for production authentication or role-based access control.

## Run the demo

Requirements: Python 3.12 and uv.

```bash
uv sync --locked --dev
uv run pytest -q
uv run python -m browserops_demo
```

Open http://127.0.0.1:3100.

The demo database defaults to `.data/browserops-demo.sqlite3`. Override it with `BROWSEROPS_DEMO_DB_PATH`. The dataset uses a fixed reference date so OpsBench tasks remain deterministic.

## API

- `GET /health`
- `GET /api/summary`
- `GET /crm/customers?priority=high&inactive_days=14`
- `GET /crm/customers/{customer_id}`
- `GET /tickets?status=open`
- `GET /approvals`
- `POST /approvals` (proposal only; requires `Idempotency-Key`)
- `POST /approvals/{approval_id}/approve`
- `POST /approvals/{approval_id}/reject`
- `GET /followups`

Interactive API documentation is available at http://127.0.0.1:3100/docs.

## Cloud-first development

GitHub is the source of truth for development:

- GitHub Actions runs tests, Ruff, Pyright, and OpsBench validation.
- Codespaces uses `.devcontainer/devcontainer.json`.
- Dependabot checks Python and GitHub Actions dependencies.
- CodeQL scans Python code.
- Pull requests use the repository review template.

See [docs/CLOUD_DEVELOPMENT.md](docs/CLOUD_DEVELOPMENT.md).

## Upstream foundation

- [Browser Use](https://github.com/browser-use/browser-use) 1.0.4
- Upstream commit: `480d0bd508ce10dcf27a4716f2f87355a08e8372`
- License: MIT; attribution is preserved in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

Browser Use remains a comparison baseline. Its persistent Python REPL is not a security sandbox. Do not send untrusted tasks or host secrets through the baseline adapter.

## Architecture and roadmap

- [Product requirements](docs/PRD.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Cloud development](docs/CLOUD_DEVELOPMENT.md)
- [Roadmap](docs/ROADMAP.md)
- [OpsBench](evals/opsbench/README.md)
