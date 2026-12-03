# Round 5 — durable read-only task execution

## Delivered scope

Round 5 adds recovery and operator control to the Round 4 task workbench. Multiple
worker processes on one host can share a local SQLite queue, claim different tasks,
renew their leases, and recover expired attempts. Each attempt runs in a supervised
child process. The workbench shows current status, attempt counts, query results,
verification, and a persistent activity timeline, and can request cancellation.

The agent still accepts only `customer_lookup`, `customer_segment`, and
`ticket_lookup` goals. It has no business-write tool. Authentication, workspace
isolation, production browser isolation, external connectors, and live-model
validation remain separate stages. This round does not complete all cloud work.

## Start the workbench and workers

Install the locked dependencies and Chromium as described in the [README](../README.md).
Run the API and workers from the repository directory, with the same
`BROWSEROPS_DEMO_DB_PATH`. That database must be the one served by
`BROWSEROPS_AGENT_ORIGIN`; the independent grader relies on this operator-supplied
relationship.

In the API terminal:

```bash
uv run python -m browserops_demo
```

Open [http://127.0.0.1:3100](http://127.0.0.1:3100) and choose **Agent tasks**. In a
second terminal, run a worker that keeps polling:

```bash
uv run python -m browserops_agent worker --loop --worker-id worker-a
```

Another terminal may run `--loop --worker-id worker-b` against the same local
SQLite file. Each worker executes one attempt at a time. Automatic worker IDs are
unique when `--worker-id` is omitted. The label is operational metadata; the random
lease token is the authority for each claimed attempt.

For a single queue item or a particular run:

```bash
uv run python -m browserops_agent worker --once
uv run python -m browserops_agent worker --once --run-id RUN-ID-HERE
```

Single-run mode is the default. `--once` and `--loop` are mutually exclusive, and
`--run-id` cannot be combined with `--loop`. An empty queue in single-run mode exits
successfully. Loop mode waits between empty polls and stops on `SIGINT` or
`SIGTERM`. The worker prints a JSON outcome for each processed attempt.

## Queue and lease contract

Each submission persists a strict task, provider, idempotency key, and retry budget.
The public submission endpoint uses a budget of three attempts. Store-level callers
may choose an integer budget from one to ten; the budget is immutable for that
submission and cannot be changed by replaying an idempotency key.

Enqueue, claim, cancel, recovery, and terminal writes use explicit SQLite write
transactions. Concurrent requests with the same key and equivalent task return the
same run. A different task, provider, or retry budget under that key is a conflict.
Task JSON is normalized after validation. Task IDs and run IDs are validated before
execution, including legacy queued records.

A claim sets `worker_id`, a new random `lease_token`, and `lease_expires_at`, and
increments `attempt_count`. Heartbeats and terminal writes require the current
worker and token, `running` state, and a lease whose expiry is strictly later than
the database clock. At the exact expiry boundary the attempt has lost ownership.
A late heartbeat cannot resurrect it, and an old result cannot overwrite a later
attempt's outcome. Lease decisions use the SQLite clock rather than each worker's
wall clock.

| Condition | Persisted transition |
|---|---|
| Queued task is claimed | `queued` → `running`; new token and attempt number |
| Owned attempt completes and passes grading | `running` → `verified` |
| Owned attempt completes without independent verification | `running` → `completed_unverified` |
| Runtime, provider, process, or supervisor failure | `running` → `failed` |
| Cancellation of queued task | `queued` → `cancelled` immediately |
| Cancellation of running task | Set `cancel_requested_at`; owner stops and commits `cancelled` |
| Expired lease with cancellation requested | `running` → `cancelled`; no retry |
| Expired lease with a supported read-only task and remaining budget | `running` → `queued` |
| Expired lease after the final allowed attempt | `running` → `failed`, code `lease_exhausted` |

Every claim first runs expired-lease recovery. Looping workers therefore provide
recovery while polling, including after another worker dies. Recovery does not run
as an independent background service when no worker is active. The store also has
an explicit `recover_expired_agent_runs()` operation.

Only abandoned, expired attempts are eligible for automatic recovery. A recorded
provider error, failed answer verification, invalid task, or ordinary runtime
failure is terminal. The system does not automatically retry those outcomes. An
expired task that no longer passes the supported read-only contract is also failed.
This policy must not be reused for future write operations with unknown outcomes.

## Cancellation and shutdown

The cancellation endpoint is idempotent. Repeating it does not duplicate events or
change an already terminal result. A cancellation request that commits before a
successful terminal write wins: the queue records `cancelled` and suppresses the
answer. A completed terminal result is not changed by a later cancellation.

The supervisor checks cancellation through its heartbeat loop. Once cancellation
is requested, the store returns the flagged record without extending its lease.
The supervisor sends `SIGTERM` to the attempt process to allow coroutine cancellation
and browser cleanup, then forcibly stops its process group if the configured grace
period is exhausted. On the Linux/POSIX execution path, an attempt has its own
process session so browser descendants can also be cleaned up. The child also checks
its supervisor's process identity every 0.5 seconds. If it is reparented after the
supervisor dies, it cancels the active task and, if cleanup exceeds the grace period,
forcibly stops its own process group. This is process lifecycle control, not a
security sandbox.

On normal worker `SIGINT`/`SIGTERM`, the current attempt is stopped and, while its
lease is still valid, recorded as `failed / worker_shutdown`. Tasks that are still
queued remain queued. An abrupt process or host failure leaves the current lease
for a later worker to recover. If ownership has already expired, the old worker
reports `lease_lost` instead of claiming it committed a result.

The runtime deadline and the supervisor deadline serve different purposes. The
runtime bounds the model/tool loop; the supervisor deadline starts after a claim
and includes process launch and execution, followed by a separate cleanup grace
period. Waiting to acquire the database claim lock is outside that deadline.
Database operations can also wait for the configured SQLite lock timeout. These limits are not an exact end-to-end
response-time guarantee.

## API and workbench

| Method and path | Behavior |
|---|---|
| `POST /api/agent/runs` | Validate and enqueue; required `Idempotency-Key` of 8–128 characters; HTTP 202 |
| `GET /api/agent/runs?limit=25` | Recent runs and `allowed_providers`; limit 1–100 |
| `GET /api/agent/runs/{run_id}` | One run, its lifecycle metadata, and saved result |
| `POST /api/agent/runs/{run_id}/cancel` | Cancel queued work or request cancellation of the current attempt |
| `GET /api/agent/runs/{run_id}/events` | Ordered lifecycle events for the run |

Missing runs return HTTP 404. A submission with unknown envelope fields is rejected.
The public run representation exposes attempt count, retry budget, last heartbeat,
lease expiry, and cancellation request time. It omits worker identity, lease tokens,
idempotency keys, and local evidence paths. Event responses expose only `kind`,
`attempt_count`, `created_at`, and `code`.

The workbench refreshes its active task list and open details approximately every
two seconds while the view is visible. It shows **Cancelling** while a running task
has a cancellation request, and disables repeated cancel clicks. Result details
include full returned rows, independent verification, timestamps, and the activity
timeline. A valid empty query result is presented separately from an unfinished or
failed task. Refresh responses from an older view are ignored. A failed submission
can be retried with the same in-page task and idempotency key.

These endpoints remain a development interface without authentication or RBAC.
The provider enablement switch below is an operator configuration gate, not an
identity or tenant boundary.

## Configuration

The application reads process environment variables; `.env.example` is a reference
and is not automatically loaded.

| Variable | Default | Meaning |
|---|---|---|
| `BROWSEROPS_DEMO_DB_PATH` | `.data/browserops-demo.sqlite3` | Local SQLite file shared by API and workers |
| `BROWSEROPS_AGENT_ORIGIN` | `http://127.0.0.1:3100` | Demo application served by that database |
| `BROWSEROPS_AGENT_ARTIFACT_DIR` | `artifacts/agent-runs` | Attempt evidence root; `--output-root` overrides it |
| `BROWSEROPS_AGENT_MAX_STEPS` | `8` | Model decision budget per attempt |
| `BROWSEROPS_AGENT_TIMEOUT_SECONDS` | `90` | Agent-loop deadline in seconds |
| `BROWSEROPS_AGENT_LEASE_SECONDS` | `30` | Lease duration in seconds |
| `BROWSEROPS_AGENT_HEARTBEAT_SECONDS` | `5` | Lease/cancellation check interval |
| `BROWSEROPS_AGENT_ATTEMPT_TIMEOUT_SECONDS` | `150` | Supervisor attempt deadline |
| `BROWSEROPS_AGENT_SHUTDOWN_SECONDS` | `10` | Cooperative child shutdown grace period |
| `BROWSEROPS_AGENT_POLL_SECONDS` | `1` | Delay after an empty loop-mode poll |
| `BROWSEROPS_AGENT_ALLOW_COMPATIBLE` | disabled | Set exactly `1` to enable the compatible provider in the queue |

Worker durations must be finite, positive, and no greater than 3,600 seconds. The
heartbeat interval must be less than half the lease duration. Agent-loop limits
also retain their stricter `RunLimits` validation.

The queue rejects compatible-provider submissions unless
`BROWSEROPS_AGENT_ALLOW_COMPATIBLE=1` is present in the API environment. The worker
checks the same switch independently before launching an attempt, and the child
checks it when constructing the gateway. Configure it in both the API and worker
processes, together with the existing `BROWSEROPS_MODEL_*` settings, only when
intending to call that endpoint. Provider calls can incur charges. The fixture
provider remains the default and does not make model requests.

The direct `demo`, `run`, and `eval` commands keep their existing explicit
`--provider compatible` opt-in. The new queue switch does not silently change those
commands' contracts.

## Evidence and recovery boundaries

Each attempt has a separate directory such as
`artifacts/agent-runs/RUN-ID/attempt-001/`. The absolute current-attempt directory is
bound to the owned lease and persisted in the queue. Earlier attempt directories
are retained on disk; a later attempt does not overwrite them.

The child writes `worker-result.json` to communicate its outcome to the supervisor.
Once the runtime starts, its existing `run.json`, `events.jsonl`, browser evidence,
blocked-request report, and requested screenshots are also recorded. Startup
failure or forced termination can leave partial artifacts. Queue status is the
authoritative task outcome; an artifact written just before cancellation or lease
loss cannot replace the fenced queue result.

For a complete runtime journal, use the existing replay command:

```bash
uv run python -m browserops_agent replay artifacts/agent-runs/RUN-ID/attempt-001/events.jsonl
```

Queue events are written in the same transaction as lifecycle transitions; routine
heartbeats do not add timeline entries. This journal is stored in the local SQLite
file and has no independent immutable-storage, signature, retention, or access
control guarantee. Runtime artifact hashes retain the limitations described in
[Round 3](ROUND3.md).

A process can stop responding after sending a provider request. Its recovered
attempt may repeat reads or incur another provider charge. Fencing guarantees that
only a current owner can commit a queue result; it does not provide exactly-once
execution or exactly-once billing. The child's supervisor-loss watcher provides
cooperative cleanup and bounded escalation on the supported POSIX path, but a
suspended machine or blocked event loop cannot promise immediate cleanup. Deployment
process isolation and independent lifetime enforcement remain future work.

## Upgrade from Round 4

This is an operator runbook, not a claim that an existing deployment has been
upgraded or backed up.

1. Stop the API and **all Round 4 workers** before starting Round 5. Old worker code
   does not use lease tokens; a rolling upgrade with old workers is unsupported.
2. Make a consistent SQLite backup using SQLite's backup mechanism. Preserve any
   existing evidence directories. Do not copy an actively written WAL database as
   if its main file alone were a complete backup.
3. Start the updated application. Queue schema v2 is installed in an explicit
   transaction; migration failure rolls the queue changes back.
4. Queued and terminal records retain their payloads and outcomes. Old `running`
   records become `failed / legacy_worker_interrupted`, with a migration event.
   They have no trustworthy old lease and are not automatically retried.
5. Inspect migrated records, then start updated workers. If an interrupted task is
   still desired, submit a new read-only run after reviewing its previous evidence.

The Round 4 worker returned an evidence-directory path to its CLI caller but did
not persist that path in the queue. Durable current-attempt path binding is added
in Round 5.

## Validation and remaining stages

Run the repository checks without a paid provider:

```bash
uv sync --locked --dev
uv run playwright install --with-deps chromium
uv run pytest -q
uv run ruff check .
uv run pyright
uv run python evals/opsbench/validate_tasks.py
uv run python -m browserops_agent eval --provider fixture --output artifacts/round5-opsbench
```

Use a fresh evaluation output directory. Acceptance coverage includes independent
SQLite connections, concurrent enqueue/claim, exact lease expiry, stale-token
rejection, cancellation races, bounded recovery, reopen persistence, old-schema
migration and rollback, API contracts, worker lifecycle, and browser workbench
interaction. Actual test counts and CI outcomes belong to the matching code
revision's workflow run; this document does not imply that a pending run passed.

Next stages cover authentication/RBAC and workspace isolation, approval binding and
write-outcome reconciliation, rootless browser isolation and network policy,
PostgreSQL when deployment requires it, durable evidence access, external
connectors, and a measured live-model evaluation. The completed queue recovery
mechanism is specific to the current read-only workload and local SQLite deployment.
