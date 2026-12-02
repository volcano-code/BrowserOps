# BrowserOps

**Controlled, verifiable browser operations for customer workflows.**

BrowserOps combines a synthetic CRM and support workspace with a bounded read-only
agent. The agent receives a typed business goal and a natural-language instruction,
chooses from a small tool registry, reads data through Playwright, and returns
structured records. An independent SQLite grader can check the answer and confirm
that the demo's business state is unchanged.

The separate demo application also implements follow-up proposals, approval and
rejection, idempotent follow-up creation, and saved-record verification. Those write
APIs are **not exposed to the Round 3 agent**.

## What works today

| Area | Implemented scope |
|---|---|
| Demo | FastAPI workspace, SQLite persistence, 100 synthetic customers and 60 linked tickets |
| Agent | Single-agent observe/decide/act loop, strict decisions, bounded context and execution |
| Planning providers | Deterministic fixture provider; optional OpenAI-compatible Chat Completions adapter |
| Tools | Customer lookup, customer filtering, ticket filtering, page observation, screenshots |
| Browser controls | Fresh context, origin/path/query/method policy, approved filter controls, redirect and WebSocket blocking |
| Verification | Complete answer records grounded in observations; optional independent read-only database grading |
| Evidence | Per-run event journal, run summary, browser evidence, blocked requests, requested screenshots |
| Evaluation | Executable read-only OpsBench suite, failure tests, adapter tests, real Chromium integration tests |

The fixture provider is a deterministic integration baseline, **not an LLM**. It
plans from the typed goal and copies browser observations. Passing its evaluation
does not establish a real model's planning quality, instruction following, or
resistance to prompt injection. No production deployment, arbitrary-site autonomy,
external CRM connection, or paid-model validation is implied.

## Quick start: an independently checked run

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), and a Linux/cloud
environment for the isolated demo helper.

```bash
uv sync --locked --dev
uv run playwright install --with-deps chromium
uv run python -m browserops_agent demo --output artifacts/round3-demo
```

The command starts an isolated synthetic demo and fresh database, uses the fixture
provider, and queries high-priority customers whose last contact was at least 14
days before the fixture date, **2026-11-30**. It records the run and grades against
the same database served to the browser. `verified` means this run passed the
implemented checks; inspect `run.json` for the actual outcome.

Use a new output directory for each run. Omitting `--output` selects a unique
default directory. Existing run evidence is not overwritten.

Inspect the recorded execution without issuing live browser actions:

```bash
uv run python -m browserops_agent replay artifacts/round3-demo/events.jsonl
```

## Task format and tools

Save a task such as this as `task.json`:

```json
{
  "task_id": "CUSTOMER-LOOKUP-EXAMPLE",
  "instruction": "Find customer CUST-0005 and return its complete customer record.",
  "goal": {
    "kind": "customer_lookup",
    "customer_id": "CUST-0005"
  }
}
```

```bash
uv run python -m browserops_agent demo --task task.json --output artifacts/customer-lookup
```

Supported goal kinds are `customer_lookup`, `customer_segment`, and `ticket_lookup`.
The typed goal defines acceptance criteria; free-form instructions do not grant
additional tools. The model cannot provide URLs, selectors, JavaScript, shell
commands, or write operations. Domain tools navigate to known JSON read endpoints
inside the guarded browser. This release does not infer arbitrary business goals
from prose or operate arbitrary website interfaces.

See [Round 3](docs/ROUND3.md) for the complete task, provider, command, budget, and
result contracts.

## Optional real model adapter

The `compatible` provider requires explicit environment configuration:
`BROWSEROPS_MODEL_BASE_URL`, `BROWSEROPS_MODEL_NAME`, and, where the endpoint requires
authentication, `BROWSEROPS_MODEL_API_KEY`. See [.env.example](.env.example).
The CLI reads the process environment; copying that file alone does not load it.

After configuring an endpoint you intend to call:

```bash
uv run python -m browserops_agent demo --provider compatible --output artifacts/model-demo
```

This opt-in command sends task and observation data to the configured provider and
may incur its usage charges. No model endpoint is called by the default fixture
run or provider-free CI. The adapter defaults to JSON object mode; strict JSON
schema mode is available for providers/models that support the required subset.
HTTP is accepted only for an explicit localhost/loopback model endpoint; remote
endpoints require HTTPS.

## Run the operations workspace and Agent task queue

Start the demo API and workbench:

```bash
uv run python -m browserops_demo
```

Open [http://127.0.0.1:3100](http://127.0.0.1:3100). The **Agent tasks** view lets
an operator submit one of the typed read-only goals and inspect persistent run
history. Submission only creates a queued record; it does not execute the task.

In a second terminal, start one worker to process the oldest queued run:

```bash
uv run python -m browserops_agent worker --once
```

To process a particular run returned by the API/UI:

```bash
uv run python -m browserops_agent worker --once --run-id RUN-ID-HERE
```

The worker reads `BROWSEROPS_AGENT_ORIGIN` (default
`http://127.0.0.1:3100`), `BROWSEROPS_AGENT_ARTIFACT_DIR` (default
`artifacts/agent-runs`), and the model environment when the compatible provider
is selected. The default fixture provider makes no external model calls. Selecting
the compatible provider can incur charges.

This is a single-process development queue. A worker crash can leave a run in
`running`; lease expiry, multi-worker recovery, authentication, RBAC, and tenant
isolation are not implemented. Do not expose the demo queue or approval API as a
production service.

For an agent run against this already running demo:

```bash
uv run python -m browserops_agent run --task task.json --origin http://127.0.0.1:3100 --database .data/browserops-demo.sqlite3 --output artifacts/existing-demo --provider fixture
```

The `--database` path must identify the exact database served by that origin.
Omitting it disables independent database grading and produces
`completed_unverified` on otherwise valid completion. Supplying an unrelated
database does not establish that the remote application was verified.

## Validation and cloud development

```bash
uv run pytest -q
uv run ruff check .
uv run pyright
uv run python evals/opsbench/validate_tasks.py
uv run python -m browserops_agent eval --suite evals/opsbench/tasks.readonly.v1.json --output artifacts/opsbench --provider fixture
```

GitHub is the source of truth. GitHub Actions runs tests, Chromium integration,
Ruff, Pyright, fixture checks, and CodeQL. Codespaces uses the checked-in devcontainer.
Evaluation evidence records the provider and actual outcomes; no success-rate claim
should be detached from its suite, provider, code revision, and run artifacts.

The browser policy is an application control for reviewed demo endpoints. It is
not an OS/network sandbox, and GET alone does not prove that an arbitrary endpoint
is read-only. Isolated workers and network egress enforcement are required before
untrusted websites or production credentials are introduced.

## Project references

- [Round 3 agent and evaluation guide](docs/ROUND3.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Roadmap](docs/ROADMAP.md)
- [Product requirements](docs/PRD.md)
- [Cloud development](docs/CLOUD_DEVELOPMENT.md)
- [Round 2 browser executor](docs/ROUND2.md)
- [OpsBench](evals/opsbench/README.md)
- [Technology adoption matrix](docs/TECHNOLOGY_ADOPTION_MATRIX.md)

## Upstream foundation

[Browser Use](https://github.com/browser-use/browser-use) **1.0.4** remains a pinned
comparison adapter. Its recorded upstream commit is
`480d0bd508ce10dcf27a4716f2f87355a08e8372`. The current controlled execution path uses
Playwright. MIT attribution is preserved in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
