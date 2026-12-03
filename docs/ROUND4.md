# Round 4 — Agent workbench and persistent demo queue

## Goal

Expose the existing bounded read-only Agent through the CRM web workspace. Operators can submit a typed task, inspect queued/running/terminal state, and view the stored result. A separate worker executes the queued task against the same demo SQLite database through the guarded Playwright browser and independent grader.

## Implemented

- Persistent `agent_runs` table in the demo SQLite store.
- Idempotent task submission using a required `Idempotency-Key`.
- Strict task validation using the existing `AgentTask` contract.
- API:
  - `POST /api/agent/runs` — enqueue a read-only task; does not execute it.
  - `GET /api/agent/runs` — list recent runs.
  - `GET /api/agent/runs/{run_id}` — inspect one run and its result.
- Agent Tasks view in the CRM workbench for customer lookup, customer segment, and support-ticket lookup.
- Separate CLI worker:
  - `uv run python -m browserops_agent worker --once`
  - `uv run python -m browserops_agent worker --once --run-id RUN-ID`
- Worker stores terminal status, structured result, and error code; it returns the artifact directory to its CLI caller. Persisting that directory in the queue is added in [Round 5](ROUND5.md).
- Worker uses the configured demo origin and the exact demo database path for independent grading.

## Operator flow

1. Start the CRM demo: `uv run python -m browserops_demo`.
2. Open the Agent tasks view and submit a typed read-only task.
3. The API returns a run ID and `queued` status.
4. In a separate terminal, run the worker command.
5. Refresh the Agent task list to inspect the terminal state and result.
6. Inspect the run artifact directory and use the existing `replay` command on its `events.jsonl`.

## Environment

- `BROWSEROPS_AGENT_ORIGIN`: demo origin, default `http://127.0.0.1:3100`.
- `BROWSEROPS_AGENT_ARTIFACT_DIR`: artifact root, default `artifacts/agent-runs`.
- `BROWSEROPS_AGENT_MAX_STEPS`: maximum model decisions, default 8.
- `BROWSEROPS_AGENT_TIMEOUT_SECONDS`: agent-loop deadline, default 90 seconds.
- Compatible provider configuration remains under `BROWSEROPS_MODEL_*`.

## Safety and limitations

- The workbench only accepts the existing typed read-only goals. No write tool is exposed.
- The API is a development/demo endpoint with no authentication or RBAC. Do not expose it to untrusted users or production networks.
- The worker is single-process and processes one run per invocation. There is no lease, heartbeat, stale-running recovery, multi-worker scheduling, or durable retry.
- A worker crash may leave a run in `running`. It must be investigated; do not blindly reset/retry because the actual outcome may be unknown.
- The compatible provider sends task/observation content to the configured endpoint and may incur usage charges. Fixture mode is the default and provider-free.
- SQLite is the demo store. PostgreSQL, migrations, tenant isolation, and production retention are future milestones.
- This round adds a usable task workbench, not a production-grade durable job service.

## Acceptance tests

- Task submission validates strict goals and persists a queued run.
- Repeated submission with the same idempotency key and payload returns the same run.
- Reusing a key with a different task is rejected.
- Run state transitions are atomic and only a queued run can be claimed.
- A worker can execute a queued task against a live Chromium demo server and save an independently verified result.
- A second worker cannot claim the same already-running run.
