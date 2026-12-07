# Round 12 — durable execution evidence

Round 12 gives secure workspace runs a persistent, permissioned evidence archive.
An operator can download a portable ZIP, an administrator can set its retention
period and export access records, and a host operator can recover a missed capture
without repeating the browser task. Archives live in the existing workspace
SQLite database, independently of the original attempt directory.

## Completion and capture are separate states

The worker first commits its existing fenced terminal result. After the child
process has stopped, its waiters have drained, and capability cleanup has been
attempted, the host reconciles the current terminal attempt's evidence. The
archive commit checks the workspace's random database binding, run, attempt,
registered source directory, terminal status, raw task digest and raw result
digest again. A supervisor for an older attempt cannot seal a replacement
attempt's evidence.

Business status and evidence status are deliberately separate. A verified answer
can have evidence in `not_captured` or `failed` state after a disk error, exhausted
quota or supervisor death. These conditions do not change a verified answer into
a failed business run, and recovery does not issue another browser/model request.
The worker's response and the workbench expose evidence availability separately.
When identity token-row cleanup fails, the worker emits a stable diagnostic and
still attempts capture; current terminal/cancelled/expired lease state continues
to deny the old capability, even if its token row remains until expiry or host
cleanup.

| Evidence status | Meaning |
|---|---|
| `pending` | The queue row has not reached a terminal state |
| `not_available` | A terminal run had no execution attempt, such as queued cancellation |
| `not_captured` | A terminal attempt has no committed archive or capture-failure record |
| `failed` | Capture failed with a stable error code and may be retried |
| `ready` | A sealed archive is within its retention period |
| `expired` | Download is denied by the database clock; bytes still count toward quota |
| `pruned` | Expired ZIP bytes were removed; fingerprints and audit records remain |

Automatic capture applies to the **current terminal attempt of secure queued
runs**. It does not archive superseded attempts, direct demo/evaluation runs, or
attempts with no registered source directory. An interrupted task can have a
diagnostic archive, but that archive does not turn it into a completed task.

## Archive format and verification

Version 1 is a deterministic, uncompressed ZIP containing `manifest.json`,
`queue.json`, and allowed raw artifacts under `files/`. The queue snapshot includes
the original task/result JSON strings as well as their parsed values. This permits
recomputation of their exact original string digests. Worker IDs, lease tokens,
session tokens and service capabilities are not queue export fields.

The raw file allowlist is:

- `events.jsonl`, `run.json`, and `worker-result.json`;
- `isolation-report.json`, `browser-evidence.json`, and `blocked-requests.json`;
- screenshots named `step-NNN.png` through five-digit step numbers.

Capture walks directory components with no-follow directory descriptors and opens
files relative to the registered attempt directory. It rejects symlinks, hard
links, FIFOs, non-regular files and files that change while being read. Unknown
filenames are ignored rather than exported. Limits are 10 MiB per source file,
64 MiB per ZIP and 128 ZIP members including the two metadata files. Directory
scanning and journal event counts also have explicit limits.

The verifier checks the exact ZIP encoding, filename and member inventory,
canonical manifest, byte lengths, file SHA-256 digests and original journal hash
chain. It rejects compressed/duplicate/traversing/link members and container
padding or unrecognized metadata before returning any result. It never extracts
archive paths onto the host filesystem. Screenshot references are checked against
their archived basenames and hashes, making a sealed ZIP portable even though an
original journal retains its historical absolute capture path.

A completed archive must have mutually consistent queue, runtime, worker, browser
and complete journal records. Failed/cancelled attempts may retain a valid journal
prefix or a torn final append, explicitly identified as diagnostic evidence with
partial/absent journal integrity. Known BrowserOps bearer/session strings,
authentication headers and credential fields cause capture to fail with a stable
code. This is a narrow credential detector, not a guarantee that arbitrary model
or page text contains no secrets. Execution traces, customer observations and
screenshots can contain workspace data and must be handled accordingly.

Offline checking does **not** rerun the independent business grader, prove that a
recorded kernel isolation report describes a real launch, or authenticate an
archive against an administrator who can replace every byte and digest. The
manifest states `business_reverified: false`. Record the archive's SHA-256 through
a separate trusted channel when it is used as a comparison reference.

```bash
uv run --no-sync python -m browserops_demo.evidence_cli verify downloaded-evidence.zip
uv run --no-sync python -m browserops_demo.evidence_cli verify downloaded-evidence.zip \
  --sha256 EXPECTED_64_CHARACTER_SHA256
```

The second command requires the actual expected digest, not the placeholder.
Verification succeeds with exit code 0 and a JSON manifest; invalid/unavailable
input returns a stable error code and a nonzero exit status. No workspace, browser
or provider is needed for verification.

## Durable storage and atomic receipts

Archive BLOB, canonical manifest, archive hash and capture receipt commit in one
workspace SQLite transaction. Schema creation and its version marker also commit
atomically. Existing ready archives cannot be replaced, and pruned tombstones
cannot be resurrected through reconciliation. Database triggers reinforce these
transitions and prohibit ordinary update/delete operations on evidence audit
records. Failed capture can later transition to a first successful seal.

The default per-workspace quota is **256 MiB of retained ZIP bytes**, including
expired archives that have not been pruned. Quota admission and archive insertion
share a write transaction, including across independent processes. This is not a
quota on the total database file, WAL, task history, audit metadata or source
capture directories. SQLite may reuse freed pages without shrinking its file.

Every download verifies the stored archive and its binding to the current
terminal row, rechecks expiry after integrity verification, and commits an access
receipt before returning bytes to the application. A failed audit write, expired
session, corrupt archive, workspace mismatch or invalid snapshot withholds the
payload. Policy updates, prune operations and evidence audit exports also have
same-database receipts. These receipts record an authorized materialization or a
denied request; they do not prove that an end user received every network byte.

Evidence uses the same SQLite WAL deployment as the queue. Connections explicitly
select `synchronous=FULL`; actual crash/power-loss guarantees still depend on the
filesystem and storage device. The feature provides persistence across process
restart and loss of source capture files, not replication, high availability,
object storage, encryption-at-rest provisioning or protection against host loss.
Back up the durable volume according to the deployment's recovery requirements.

## Access and workbench behavior

The API requires the existing secure workspace session. The service resolves its
trusted context first, then takes the identity-to-workspace lock order, rechecks
the current session, active user and role, materializes a bounded local result,
and rechecks authority before releasing it. Network delivery is outside those
locks. PUT/POST requests also require the existing Origin and CSRF checks.

| Action | Viewer | Operator | Approver | Administrator | Worker capability |
|---|---|---|---|---|---|
| Read archive status | Yes | Yes | Yes | Yes | No |
| Download ZIP | No | Yes | Yes | Yes | No |
| Read/change retention policy | No | No | No | Yes | No |
| Preview/prune expired archives | No | No | No | Yes | No |
| Export evidence audit | No | No | No | Yes | No |

| Endpoint | Behavior |
|---|---|
| `GET /api/agent/runs/{run_id}/evidence` | Current attempt's evidence metadata |
| `GET /api/agent/runs/{run_id}/evidence/download` | Verified ZIP attachment and `X-Evidence-SHA256` |
| `GET /api/evidence/policy` | Retention days and logical ZIP quota usage |
| `PUT /api/evidence/policy` | Strict body `{"retention_days": 30}` |
| `POST /api/evidence/prune` | Strict body `{"dry_run": true, "limit": 100}` |
| `GET /api/evidence/audit/export` | Bounded JSON attachment with continuation cursors |

The task detail view shows archive availability, expiry and its fingerprint.
Download uses a session-authenticated fetch with the selected workspace header;
neither tokens nor filesystem paths appear in its URL. The browser caps the
response, compares its SHA-256 and rejects a response from a superseded workspace
or session before creating the download. A viewer can inspect status but does not
receive a download button.

The administrator's workspace panel shows quota usage, a retention form, an
expired-archive preview and a separate removal action. Removal rechecks the
current expiry condition and processes at most 100 archives. Requests for demo
mode or worker service credentials cannot use the evidence APIs.

## Retention and audit export

Retention defaults to **30 days** and accepts integers from 1 to 365 days. A policy
change applies only to future successful seals; it does not extend or shorten
already sealed archives. Once the database clock reaches an archive's expiry,
download returns HTTP 410 even before physical pruning. Pruning clears only the
expired archive BLOB and retains its manifest, hash, attempt binding and audit
history. It is an explicit administrator action, not a background deletion job.

This policy covers the evidence vault. Original worker capture directories,
downloaded copies, SQLite/WAL remnants and backups require separate host or user
retention procedures. It does not claim complete data erasure or regulatory
compliance. Source files are retained for existing diagnostic/benchmark workflows.
An operator should not remove active attempt directories, and should preserve
failed/missing captures until reconciliation or an explicit host retention
decision has been made.

Audit export contains up to 1,000 events per page, ordered by integer ID. The first
page fixes `through_id` before writing its own export receipt. Continue with that
same `through_id` and the returned `next_after_id` until `has_more` is false. This
gives a finite export even though exports themselves are auditable. The workbench
retains those cursors between its “Export audit page” downloads. Audit records
contain fixed action metadata and identifiers, not raw task/provider/error text.
Database append-only triggers do not provide cryptographic authentication against
an administrator who controls the database file and schema.

## Recovering missed captures

Use the same trusted data directory as the API and worker. The command takes a
workspace and run ID; it never accepts a capture source directory from a caller.

```bash
uv run --no-sync python -m browserops_demo.evidence_cli reconcile \
  --workspace ops --run-id RUN_EXAMPLE
uv run --no-sync python -m browserops_demo.evidence_cli reconcile \
  --workspace ops --limit 100
```

The second command examines the latest 100 queue rows; use `--run-id` to recover an
older task. It leaves pending tasks alone, retries a failed/missing terminal
capture, and returns existing ready/expired/pruned status without changing its
seal. It cannot reconstruct source files lost before successful capture. A
crash after terminal business completion but before archival is a recoverable
`not_captured` state, not a cross-database or cross-filesystem atomic transaction.

The offline verify command needs no host administration authority. Reconciliation
is a trusted host operation requiring access to the data directory; it is not an
additional model tool or an unauthenticated HTTP capture endpoint.

## Validation and cloud gate

Tests cover malformed archives, real journal compatibility, safe filesystem
capture, immutable storage, multi-connection quota and download/prune races,
reopen durability, audit rollback, current-session and membership revocation,
cross-workspace access, capability denial, expiry and restore behavior. Browser
acceptance exercises workbench download and role-specific controls.

The dedicated cloud acceptance script starts a fresh synthetic secure workspace,
runs an actual isolated fixture task, downloads its ZIP over authenticated HTTP,
and saves private SQLite backups. It then stops the original workspace and deletes
its original capture tree. A fresh application opens those databases with an
empty artifact directory and must return identical archive bytes. It also checks
viewer denial, future-only policy changes, logical expiry, pruning, retained
tombstones, no resurrection and finite audit export. Expiry uses an explicitly
advanced **test vault clock**, not 31 days of elapsed time. The private database
copies are deleted and are not published as CI artifacts.

```bash
uv run --no-sync python scripts/check_evidence_vault.py
```

The CI evidence artifact contains the acceptance JSON, portable ZIP and manifest,
bounded audit export, UI-downloaded ZIP, screenshots and JUnit. A subsequent
separate CLI invocation must verify the downloaded ZIP. The existing 30-case,
three-repetition evaluation and the full secure runtime benchmark remain gates.
Runtime scheduling now includes host archive work between secure attempts; compare
measurements only with their code revision and stated timing boundary. These are
fixture integration checks and do not spend money on model calls.

See the draft PR's actual latest-commit checks and artifact links for measured
results. A documented gate is not itself evidence that the gate passed.
