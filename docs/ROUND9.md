# Round 9 — reproducible secure runtime measurements

Round 9 adds a fixture-only benchmark for the authenticated read-only queue. It
runs the actual worker CLI, one isolated Chromium per attempt, a real private
FastAPI workspace, and independent host-side answer verification. The benchmark
also measures cancellation and recovery after an actual supervisor `SIGKILL`.
It produces observations tied to a code revision and runner; it does not establish
production capacity or a service-level objective.

Round 9's recorded fault runs exposed a TTL-live capability after supervisor death.
[Round 10](ROUND10.md) adds lease-bound read authority and actual HTTP probes to the
same benchmark. The historical Round 9 reports remain unchanged; current runs
distinguish stored/TTL-live token rows from permission to perform a business read.

## Run the benchmark

Use the supported Linux host and Chromium/bubblewrap setup from
[Round 8](ROUND8.md#host-setup-and-preflight). Required namespaces and pidfd support
must be available. A missing isolation prerequisite fails the command; there is
no unisolated fallback.

Default isolated headless attempts select the current installed Playwright
registry's headless shell, matching Playwright's native headless launch. An explicit
`BROWSEROPS_CHROMIUM_EXECUTABLE` remains supported. Preflight resolves and hashes
the same selected binary; the adapter fails closed if it is missing rather than
selecting another cached revision. See [binary selection](ROUND8.md#chromium-binary-selection)
for the installation and dependency-upgrade contract.

```bash
uv sync --locked --dev
uv run python scripts/check_browser_isolation.py
uv run python -m browserops_agent benchmark \
  --output artifacts/runtime-benchmark \
  --concurrency 1 2 4 --samples-per-level 12 --fault-repetitions 1
```

The output directory must be new. Omitting `--output` creates a unique directory
under `artifacts/`. Exit status is `0` only when all configured load and fault
acceptance checks pass, `1` for an executed benchmark that fails, and `2` for CLI
configuration or output-creation errors. The benchmark has no model-provider
option. It removes inherited model credentials/configuration from worker
environments and uses the deterministic fixture planner only.

Defaults are 12 measured tasks at each of 1, 2 and 4 workers, a warmup batch sized
at one task per configured worker, one cancellation probe, and one supervisor-crash probe.
This is 36 measured tasks, 7 warmup tasks, and 2 fault tasks (the crash task has two
attempts). Workers compete for warmup tasks; individual assignments are not pinned
and this does not guarantee every worker completes a warmup. Configurable limits are:

| Option | Default | Accepted range |
|---|---:|---|
| `--concurrency` | `1 2 4` | Distinct integers from 1 through 8 |
| `--samples-per-level` | 12 | 1–500, at least the largest worker count |
| `--warmup-per-worker` | 1 | 1–10 |
| `--fault-repetitions` | 1 | 1–10 for each fault kind |
| `--poll-seconds` | 0.025 | 0.005–1 seconds |
| `--batch-timeout-seconds` | 180 | 10–3600 seconds |
| `--total-timeout-seconds` | 600 | 30–7200 seconds |

Larger sample/repetition counts require a suitable total deadline. Completion and
cleanup are bounded; the total deadline starts the controller's cancellation and
cleanup path, so it is not a strict maximum wall time including teardown.

## Workload and measurement boundary

Each concurrency level gets a fresh synthetic secure workspace. It contains the
same 100 customers and 60 tickets used by the demo. The task sequence repeats:
customer `CUST-0005` lookup, high-priority customers inactive for at least 14 days,
and open tickets for `CUST-0005`. The submitted tasks contain no expected answer
rows. Every task is independently graded against the original business snapshot.

Workers are started before warmup. Warmups warm executable and host caches; the
worker still launches a fresh browser for every measured attempt. A finite batch
is enqueued through the trusted queue API. This includes enqueue/claim overhead,
queue waiting, attempt startup, kernel preflight, browser startup, fixture
planning, browser reads, worker grading and durable completion. It excludes HTTP
submission and UI latency. Controller regrading and evidence export occur after
the batch timing window. During polling, the controller also observes owned
worker descendants at a target interval of 100 milliseconds. This observation
work runs inside the timing window, so its overhead is included in batch makespan
and throughput. Scheduling and short process lifetimes can leave descendants
unobserved between checks.

| Measurement | Source and meaning |
|---|---|
| Queue wait | Fractional SQLite `claimed` event time minus `queued` event time |
| Active duration | Fractional terminal event time minus `claimed` event time |
| End-to-end duration | Fractional terminal event time minus `queued` event time |
| Observed duration | Controller monotonic time before an enqueue through its first terminal observation |
| Batch makespan | Controller monotonic time before the first enqueue through the end of terminal polling |
| Verified throughput | Independently verified tasks observed within the window divided by the full batch makespan |
| Peak observed running | Maximum running-row count seen by polling; short overlaps can be missed |

The queue row's human-readable timestamps have second precision and are **not**
used for latency measurement. The event table retains fractional wall-clock
seconds. A clock rollback, malformed event sequence or unexpected retry invalidates
a load sample instead of silently clamping it. Controller monotonic and database
wall clocks are never subtracted from each other. Polling-based measurements
include observation delay, which is recorded through the polling interval.

Results freeze at the observation cutoff. A task finishing during later grading
cannot enter an earlier throughput numerator. Failed, cancelled, unverified and
incomplete tasks remain in sample counts; available timing summaries include
failure samples. Warmups have separate summaries and are excluded from the measured
throughput. Completed phase reports are saved incrementally. An interrupted phase
can lack a complete sample set and always makes the overall run unsuccessful.

Quantiles use the nearest-rank rule. With the default 12 measured samples per
level, both P95 and P99 are the observed maximum. At least 20 and 100 observations,
respectively, are needed merely for those ranks to fall below the maximum; those
sample sizes do not create confidence guarantees. Do not describe these small
shared-runner observations as a production P99 or an SLA. Throughput is verified
business tasks per second, not HTTP QPS or maximum sustainable capacity.

## Real fault probes

The private server has a test-only, bounded gate on a reviewed business read.
Authentication/workspace binding remains available. Each probe waits until an
actually launched, isolated browser request reaches that gate, then injects the
fault while the attempt is active. The gate is not part of the production app.

**Cancellation:** the controller requests cancellation through the queue API,
observes durable `cancelled`, and measures when tracked attempt descendants stop
running. Acceptance requires no published result, no business-state mutation,
the correct cancellation events, and retirement of the attempt's service token.

**Supervisor crash:** the controller sends `SIGKILL` to the owned supervisor only
and immediately starts a replacement worker. The 3-second lease expires through
the normal database clock; the controller never rewrites the lease or advances
time. Acceptance requires lease-expired/requeued/second-claim events, a verified
second attempt, and unchanged business state. While attempt 2 is active, the
controller submits a deliberately stale result with attempt 1's ownership token
through the ordinary queue API. The queue must reject it without publishing a
terminal result or adding an event.

The report separately records kill-to-reclaim, kill-to-verified-terminal and
kill-to-old-tracked-processes-stopped. Process identities include PID and process
starttime ticks; signals use Linux pidfds so a recycled PID is not signalled.
A zombie is classified as not running, not as reaped. The snapshot covers observed
descendants, not every possible future fork. Cleanup fallbacks run after measured
observations and cannot turn a failed lifecycle probe into a successful one.

A killed supervisor cannot execute its token-revocation `finally` block. At the
Round 9 revision, the old capability remained usable until TTL expiry or deletion
of the private fixture. Round 10 now checks the live attempt at every service
read, so cancellation, expiry or takeover denies access even if that row remains.
Current reports record stored rows, TTL-live rows and real HTTP probe outcomes
separately, without credential values or hashes. The replacement retires its own
capability normally. SIGKILL alone does not immediately expire a still-live lease;
see [the updated contract](ROUND10.md#authorization-boundary).

## Verification and exported evidence

A successful sample needs more than a `verified` queue status. The controller checks
exact agreement between the queue result, `worker-result.json` and `run.json`;
original task and goal; complete journal/hash-chain consistency; fixture usage
with zero tokens and cost; answer grounding in observed records; screenshot
hashes; and a fresh independent database grade from the original baseline.
The isolation report must show a launched Chromium, mandatory bubblewrap, all six
namespace checks and protected-path checks.

`report.json` records the configuration, source commit and dirty flag, dependency
versions, lockfile hash, Chromium binary hash, kernel, CPU/memory/cgroup information,
worker settings, raw samples and fault facts. `report.md` is the readable summary;
`samples.jsonl` contains both warmup and measured samples with their phase labels.

Resource snapshots are recorded in the environment manifest, before each worker
pool, before and after each warmup/measured batch, and after pool cleanup. The
before/after batch snapshots are collected outside the performance window. These
are point-in-time observations, not peak UID process/thread counts. Unavailable
cgroup statistics mean unknown, not unlimited resources. Cleanup facts distinguish
tracked descendants, those still running, observed zombies and cleanup errors;
remaining running descendants or cleanup errors fail the load level.

Browser startup failures record the startup stage, fixed exception categories,
sanitized error markers, browser connection status and a resource snapshot.
Raw exception text, credentials and environment values are not retained in those
diagnostics. A resource-related marker alone does not identify the exhausted
resource or establish an `RLIMIT_NPROC` cause.

The exporter copies original bytes for a bounded whitelist of execution JSON,
JSONL and requested screenshots. It records each exported file's size and SHA-256,
rejects symlinks, nonregular files, oversized evidence and recognized service-token
strings, and excludes databases/control files. Journal replay remains possible:

```bash
uv run python -m browserops_agent replay \
  artifacts/runtime-benchmark/evidence/RUN-C1-MEASURED-0000/attempt-001/events.jsonl
```

Synthetic temporary source paths remain in the original evidence to preserve its
hash chain. Those paths are provenance, not locations of exported screenshots.
Private workspace/identity databases live outside the report directory and are
removed after workers stop. Importing an app factory or `DemoStore` no longer
initializes the caller's default databases; explicit legacy `app`/`store` imports
still return the real objects. Fresh-process regression tests cover ambient
configuration isolation and preserve the existing default secure application.

Partial fault artifacts are retained as diagnostics on failure. They do not pass
successful-run verification. Journal hashes provide tamper evidence, not signed
authenticity against an attacker controlling the trusted host and all evidence.
The independent grader, broker and controller remain trusted host processes.

## Cloud gate and interpretation

Cloud CI schedules two independent jobs in parallel on separate fresh Ubuntu
24.04 runners. Each job installs the locked dependencies, Chromium, bubblewrap
and the distribution AppArmor profile, then requires the real kernel isolation
preflight. The test/evaluation job runs the complete pytest suite, static checks,
OpsBench evaluation and journal replay. The runtime job runs all benchmark levels
and fault probes on its own runner; it does not wait for the test/evaluation job.

The runtime job keeps the default profile: 1/2/4 workers, 12 measured tasks per
level (36 total), 7 warmup tasks, one repetition of each fault probe, and a
600-second total controller deadline. Both jobs must pass for Cloud CI to pass.
The benchmark gate requires correctness, real isolation, evidence integrity,
actual fault recovery and bounded completion. It has no numeric speed threshold
on a shared hosted runner.

The jobs preserve separate artifacts for seven days, including available partial
reports when a job fails:

| Artifact | Contents |
|---|---|
| `browserops-round9-evidence` | JUnit, workbench/security screenshots, isolation facts and OpsBench evaluation evidence |
| `browserops-round9-runtime` | Runtime `report.json`, `report.md`, `samples.jsonl` and whitelisted attempt evidence |

The runtime artifact does not include private workspace databases or control
state.

### Recorded cloud investigations

At commit [`2b8dca0`](https://github.com/volcano-code/BrowserOps/commit/2b8dca07209a32b4c2577d0f9f128f250f24ec6c),
[push run 47332355399](https://github.com/volcano-code/BrowserOps/actions/runs/47332355399)
passed all 811 tests and verified 12/12 measured tasks at each of one and two
workers; the four-worker warmup had two verified and two failed tasks, so its
measured batch and the fault probes did not run.
The benchmark remained **failed**: its `browser_session_start_failed` records
showed `enforced: true` after Chromium launch, but the subsequent context/route/page
stage was unrecorded ([artifact 15841715037](https://github.com/volcano-code/BrowserOps/actions/runs/47332355399/artifacts/15841715037),
subject to seven-day retention).
That run did not identify the failure cause, so the next comparison used a fresh
runtime job and additional startup/resource diagnostics.

The fresh-runner attempt at commit
[`2b4c431`](https://github.com/volcano-code/BrowserOps/commit/2b4c431a102aa61c39f92e9ef207d084b55ba08a),
[run 47334672561](https://github.com/volcano-code/BrowserOps/actions/runs/47334672561),
also **failed**: one and two workers each verified 12/12 measured tasks, while the
four-worker warmup verified two tasks and failed two at `page_create`, leaving its
measured batch and fault probes unexecuted. The diagnostics in
[artifact 15841392168](https://github.com/volcano-code/BrowserOps/actions/runs/47334672561/artifacts/15841392168)
(seven-day retention) recorded:

| Observation | Recorded value |
|---|---|
| Failed attempt `RUN-C4-WARMUP-0003` | `thread_creation_failed`, `resource_temporarily_unavailable`, `target_closed` |
| Current visible cgroup | `pids.peak = 522`, `pids.max = 17436`, `pids.events.max = 0` |
| Same-UID baseline before the four-worker pool | 9 visible processes, 50 threads |
| One- and two-worker cleanup | Zero tracked processes still running, zero observed tracked zombies, zero cleanup errors |
| Browser resource profile | `RLIMIT_NPROC = 512`, unchanged |

Together these observations strongly support pressure under the browser's
512 `RLIMIT_NPROC` budget, while the visible cgroup recorded no PID-limit hit.
They do not include a direct kernel rejection trace: the cumulative cgroup peak
and sampled same-UID thread counts cover different populations and times, so the
exact kernel cause remains qualified. The fresh-runner reproduction and cleanup
observations do not support attributing this failure solely to earlier test-suite
or worker leftovers.

The next correction selects Playwright's native headless-shell binary instead of
explicitly passing its public regular-Chromium executable path. It preserves the
512 limit, 1/2/4 concurrency, sample counts, deadlines and all acceptance checks;
the explicit browser override remains available. No passing four-worker or fault
result is claimed for that correction until a new cloud run completes.

Inspect the artifact from the latest push commit and both CI and CodeQL results.
A preflight report alone does not establish a launched browser, and a passing
fixture run does not establish live-model quality. These results cover one host,
a local SQLite queue, deterministic fixture planning and synthetic read-only
business data. Real model reliability/cost, external connectors, deployment
packaging, operational monitoring and deployment-specific resource controls
remain separate milestones.
