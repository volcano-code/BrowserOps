# Round 10 — read capabilities bound to live attempts

Round 9 measured real supervisor death and recovery, but found that the old
supervisor's read capability could remain usable until its independent TTL expired.
The recorded run at `f870fd6` recovered the task while an old capability still had
about 115 seconds of TTL. [PR #14](https://github.com/volcano-code/BrowserOps/pull/14)
contains that result and its original evidence.

Round 10 makes the current queue attempt part of every service read's authority.
A remaining credential row is not sufficient to authorize a read. The application
checks the actual queue and database binding while materializing the response.
The worker's normal token retirement remains useful cleanup; it is no longer the
only way to end an attempt's authority before TTL expiry.

## Authorization boundary

A worker credential binds all of:

- workspace and submitting user;
- the database's random instance binding;
- run ID and attempt count;
- owning worker ID and the SHA-256 of its lease token;
- an independent, bounded token expiry time.

Issuance validates these against the real queue row. A caller-supplied run snapshot
is only a claim to compare with persisted state. The raw bearer and raw lease token
are not copied into the identity database; tokens and binding hashes are not
included in public API responses or exported benchmark artifacts.

For each permitted service request, all identity checks must still pass and the
matching queue row must be `running`, have no committed cancellation request, and
have a lease expiry strictly later than the workspace database clock. The stored
workspace binding must match both the credential and trusted workspace context.

| Event | Effect on the old credential |
|---|---|
| Successful heartbeat for the same attempt | Continues to work within its own TTL; no token rotation is needed |
| Committed cancellation request | Subsequent service reads are denied, even while the worker is stopping |
| Lease expiry without a recovery sweep | Reads are denied immediately by the next live check |
| A new worker claims attempt 2 | Attempt 1's token cannot match the new attempt/fence |
| Verified, unverified, failed or cancelled terminal state | Reads are denied even if a token row remains |
| User disablement, password reset, membership revocation or explicit token retirement | Existing identity revocation continues to deny reads |
| Supervisor SIGKILL | Authority lasts at most until the last live lease expires or is otherwise invalidated |

The fault profile uses a 3-second lease and a 0.2-second heartbeat. The server does
not learn process death at the instant of SIGKILL. This change does not claim
instantaneous death detection or immediate physical deletion of every token row.
It removes the additional TTL-only authority window after lease invalidation.
Expired token rows are pruned on later issuance, or removed with the private
benchmark workspace; TTL expiry alone is not a background row-deletion mechanism.

## Read transaction and races

`identify_service_token()` checks identity metadata for trusted workspace routing.
It deliberately does **not** authorize a business read. `service_read_guard()` then
opens short transactions in the established order **identity -> workspace**.
Both use `BEGIN IMMEDIATE`, serializing the read against committed identity
revocation and queue cancellation, completion or takeover across connections.

The guard verifies the token and complete current attempt after obtaining the
necessary locks, materializes the local read, and checks expiry again before
releasing the result. A lease or token that expires during reading causes the
result to be discarded. A valid token cannot be reused with a cloned/provisioned
workspace that has a different database binding.

All seven existing service-allowed paths use this guard for GET and HEAD:

| Path | Scope |
|---|---|
| `/api/workspace` | Trusted workspace/database handshake |
| `/api/summary` | Workspace business summary |
| `/crm/customers` | Reviewed customer filtering |
| `/crm/customers/{customer_id}` | Customer and associated tickets |
| `/tickets` | Reviewed ticket filtering |
| `/followups` | Follow-up records |
| `/approvals` | Public approval records |

The guard enters and exits inside each synchronous endpoint on one thread. It
does not span an async dependency yield, network call, await or response delivery.
The registry resolves the context before the identity guard; resolving it while
holding identity would invert the registry's existing lock order.

This is a serialized local read boundary, not an atomic two-database commit or a
distributed transaction. Already authorized and materialized data may still be
sent after a later cancellation commits; previously delivered bytes cannot be
retracted. Tokens are scoped to a workspace attempt and the reviewed route set,
not to individual answer rows or only the task's goal.

Invalid credentials/attempts return a fixed 401 response. Database failures in
service authority checks return a fixed 503 without exception text or paths. If
security audit storage also fails, an existing denial is preserved. A successful
service response is withheld with a fixed 503 when its audit cannot be recorded.
No service token gains access to write, queue-management, membership, session or
human-operation APIs.

The short write reservations add contention between service reads and queue
updates. Reads stay local and bounded; no new speed claim follows from the guard.
The existing 1/2/4-worker runtime gate measures the resulting implementation on
its actual CI runner.

## Migration and operations

Capability metadata has its own version in `identity_schema_meta`. Migration
rebuilds the legacy unbound token table transactionally and retires its rows.
Users, password hashes, sessions, memberships, workspaces and queue/business data
are preserved. A fully migrated table survives reopening unchanged. An unsupported
future version or inconsistent/partial schema is rejected.

The new table requires complete binding columns; an old four-column INSERT cannot
create a usable credential. The old unbound issuance call is no longer supported.
Only trusted host worker code issues capabilities, after a real queue claim.

For an existing installation:

1. Stop the old web service and workers; do not run old and new authorization
   implementations against the same installation during this security upgrade.
2. Back up the identity and workspace databases using the installation's normal
   SQLite-consistent backup procedure.
3. Install the pinned code/dependencies and start the new service to migrate the
   identity catalog. Unsupported schemas fail startup instead of guessing bindings.
4. Start new workers against the same trusted data directory. Their normal queue
   recovery handles expired read-only attempts and issues new bound capabilities.
5. Verify an active task can read, cancellation denies the old bearer, and the
   configured Linux isolation profile still passes before accepting workloads.

This is an upgrade procedure, not a production deployment performed by the PR.
Schema migration cannot update the behavior of an already-running old binary.

## Acceptance and evidence

Focused tests cover binding substitutions, current lease renewal, cancellation,
unrecovered expiry, terminal states, takeover, current user authority, migration,
independent database connections and read/revocation ordering. HTTP tests exercise
every allowed GET/HEAD path, changes between dependency and endpoint, expiry
inside a read, database failures and audit failures without leaking business data.

The existing benchmark captures the **real worker bearer only in private fixture
memory** when its browser reaches the business-read gate. The controller probes
the ungated `/api/workspace` endpoint over HTTP:

- before injection, the credential must return 200 with the matching binding;
- after cancellation commits, the old credential must return 401;
- after supervisor SIGKILL and natural lease expiry/takeover, the old credential
  must return 401 while its own TTL is still live;
- the replacement's ordinary handshake and independently verified task completion
  must succeed; the old result-submission fence is tested as before.

No real-probe lease is rewritten and no database clock is advanced. Probe outcomes
are observed monotonic timings, with the configured polling/network overhead.
Remaining token rows and TTL-live rows are separate from HTTP authorization.
The runtime report schema is now version 2: `capabilities.active_rows` becomes
`ttl_live_rows`, and `capability_probe` records actual authorization observations.
`capability_authorization` identifies the `live_attempt_lease` contract. Historical
version-1 reports retain their original TTL-only interpretation.
The private token is never written to a report, screenshot, journal, error message
or exported file. Partial interrupted attempts remain diagnostics, not successes.

Run on a host meeting the [Round 8 prerequisites](ROUND8.md#host-setup-and-preflight):

```bash
uv sync --locked --dev
uv run python scripts/check_browser_isolation.py
uv run python -m browserops_agent benchmark \
  --output artifacts/runtime-benchmark \
  --concurrency 1 2 4 --samples-per-level 12 --fault-repetitions 1
```

Cloud CI retains the full test/static/evaluation job and the separate fresh-runner
runtime job. Both must pass. Artifacts are `browserops-round10-evidence` and
`browserops-round10-runtime`, retained for seven days. The runtime profile remains
36 measured tasks, 7 warmups and one probe of each fault type, with mandatory real
Chromium isolation and the original resource limits.

The fixture planner makes no paid model calls. This remains a single-host synthetic
read-only benchmark; 12 samples per level do not estimate production P95/P99 or
maximum capacity. For timing and independent grading/export boundaries, use the
[Round 9 measurement protocol](ROUND9.md). The controller, identity/queue stores,
read broker and host grader remain trusted components.
