# Development guide

## Requirements

- Python 3.12.
- uv.
- Git for branch and commit management.

## Cloud-first development

Preferred path: open the repository in GitHub Codespaces. The devcontainer installs Python 3.12 and uv, installs the locked dependencies, and forwards port 3100 privately.

Alternatively, use GitHub Actions for provider-free tests and static checks. No local GPU, paid model API, or production browser account is required for the current demo.

## Setup

```bash
uv sync --locked --dev
uv run pytest -q
uv run ruff check .
uv run pyright
uv run python evals/opsbench/validate_tasks.py
```

## Run the demo

```bash
uv run python -m browserops_demo
```

Open http://127.0.0.1:3100. The default SQLite database is `.data/browserops-demo.sqlite3`. Set `BROWSEROPS_DEMO_DB_PATH` to use another location.

In Codespaces, set `BROWSEROPS_DEMO_HOST=0.0.0.0` if the forwarded port needs to bind to all container interfaces. Keep the forwarded port private.

## Demo workflow

1. Filter the customer worklist.
2. Select **Propose follow-up** for a customer.
3. Submit the proposal. This does not create a follow-up.
4. Open **Approvals** and approve or reject the proposal.
5. Approved proposals create one follow-up and trigger an independent postcondition check.
6. Open **Follow-ups** to inspect the saved result.

The demo approval API does not authenticate users. It is a local/cloud development fixture only and must not be exposed as a production business system.

## API and OpenAPI

- Swagger UI: http://127.0.0.1:3100/docs
- Health: http://127.0.0.1:3100/health
- Summary: http://127.0.0.1:3100/api/summary

## Browser Use baseline

The optional Browser Use adapter explicitly starts local Chromium, but Browser Use 1.0 executes Python in a persistent REPL and is not a sandbox. Use only trusted, authorized tasks and never pass host secrets. Controlled Playwright execution and isolated browser workers are future milestones.
