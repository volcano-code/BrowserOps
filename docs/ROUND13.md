# Round 13 — installed services, operations and offline recovery

Round 13 supplies a candidate for the existing single-host secure workspace:
a Python wheel, a hashed dependency export, systemd services, workspace operations
endpoints, persistent supervisor presence, and offline backup/restore. The release
gate installs the wheel outside the checkout and exercises the actual service
units on Ubuntu 24.04.

This deployment profile does not publish a production release, create an external
host, enable paid model calls, or configure TLS, distributed scheduling or
replication.

## Installed package and services

The wheel includes all four runtime packages, workbench static resources and the
default public evaluation suite. Default evaluation no longer depends on the
repository's relative evals directory. An explicit --suite path still selects an
external suite. Installed console commands are:

| Command | Purpose |
|---|---|
| browserops-api | Environment-configured API startup with a validated port |
| browserops-agent | Task, worker, replay, evaluation and benchmark commands |
| browserops-admin | Host-only account and workspace administration |
| browserops-evidence | Portable ZIP checking and trusted-host reconciliation |
| browserops-isolation | Linux namespace and browser-binary preflight |

The bundle contains the wheel, runtime-requirements.txt, deployment templates,
documentation, uv.lock and release-manifest.json. The manifest binds the clean
source commit/tree, version, and included files' sizes and SHA-256 values. A hash
manifest detects disagreement with a trusted reference; it is not a digital
signature or an independent proof of who built the package. CI artifacts have a
finite retention period.

To reproduce the build gate on Ubuntu 24.04, use uv 0.13.13 and system
Python 3.12 in a clean checkout. Run
`bash scripts/check_release_build.sh artifacts/release/package` with a fresh
output path. The gate runs the real build and locked export, checks all entries
including dotfiles, then validates the wheel and committed files. Disabling
uv's generated .gitignore keeps the two-input contract intact. A pre-existing
directory or any extra file fails the gate.

CI uses uv for the hashed dependencies and the virtual environment's pip
with `--no-index --no-deps` for the local wheel. On this host profile pip records
the wheel SHA-256 in direct_url.json, which the installed-service check requires.

See [deployment instructions](../deploy/README.md) for installation commands. The
profile uses a non-root browserops account, the host Python interpreter,
root-owned code/browser files in /opt, and private state in /var/lib/browserops.
API and worker share the data directory. A worker template instance selects one
provisioned workspace.

The API listens on loopback. Operators configure the external HTTPS origin and
TLS termination for real deployments. CI uses the existing explicit loopback-HTTP
development opt-in with synthetic data.

Service settings preserve the namespaces required by the Chromium boundary.
Worker startup first runs packaged isolation preflight; a missing profile fails
startup. Preflight does not launch Chromium, so an actual verified fixture task
and its isolation report are separate host acceptance requirements.

Restart-on-failure is process supervision, not exactly-once execution. Graceful
stop signals the supervisor first and permits bounded child cleanup; systemd
kills remaining unit processes after the stop deadline. Crashes can still require
lease expiry and evidence reconciliation under the existing queue contract.

## Liveness, readiness and operations

| Endpoint | Access | Meaning |
|---|---|---|
| GET /health | Public | API can respond; no database or worker claim |
| GET /api/ops/status | Workspace administrator | Aggregate operational snapshot |
| GET /api/ops/ready | Workspace administrator | HTTP 200 when ready, 503 when degraded |
| GET /api/ops/metrics | Workspace administrator | Prometheus text snapshot |

Operations require the current secure session and selected workspace. Other user
roles and worker capabilities do not gain access. The service rechecks identity,
membership and binding under the existing identity-to-workspace guard. Demo mode
does not expose administration. Responses retain no-store protections.

The snapshot reports API/configuration and database availability; fresh, stale
and stopped supervisors; queued/running/terminal task counts; oldest queued age
and expired leases; archive states, retained ZIP bytes and quota.

Database readiness performs a bounded write probe and rolls it back without
changing business records. This checks whether the SQL write can currently
execute, not fsync or power-loss durability. Storage errors fail closed rather
than becoming healthy-looking zero counts. Public liveness remains useful when
operations readiness is degraded.

Fresh presence means a supervisor recently reported to the workspace database.
It does not establish that the browser, broker, model endpoint, grader or an
external website is currently usable. The snapshot explicitly reports
browser_capability as not_probed. Readiness is an operational signal, not a
security grant, resource reservation or business-success guarantee.

### Supervisor presence

Loop workers report while idle and during tasks. Presence is independent of the
task lease and grants no read capability. Graceful stop marks its instance
stopped. A hard-killed process becomes stale after the freshness window.

BROWSEROPS_WORKER_PRESENCE_INTERVAL_SECONDS defaults to 5 seconds, accepts 0.1
through 60 seconds, and has a freshness window of three intervals. Timestamps
use the database clock. New processes receive new registrations; reusing a
worker label does not renew a dead instance. The supported CLI retains its
identity store through the whole loop, including idle periods.

### Metrics

Examples of aggregate gauges:

~~~text
browserops_workspace_ready
browserops_worker_processes{state="fresh"}
browserops_queue_runs{state="queued"}
browserops_queue_expired_leases
browserops_evidence_archives{state="ready"}
browserops_evidence_retained_bytes
~~~

Labels use fixed state vocabularies. Task/worker IDs, customer values, paths,
user identities and credentials are excluded. Counts describe the observed
database state; they are not monotonic request counters. Time is in seconds and
storage is in bytes.

No monitoring server or alert delivery is provisioned. Administrators can inspect
the endpoints with an authenticated client; a long-running collector needs an
explicit credential/renewal policy. Never put session secrets in URLs, public
dashboards or committed scrape configuration.

## Offline backup and restore

The host-only CLI works without a checkout:

~~~bash
/opt/browserops/venv/bin/python -m browserops_demo.backup_cli backup \
  --data-dir /var/lib/browserops/data \
  --output /var/lib/browserops/backups/snapshot-001

/opt/browserops/venv/bin/python -m browserops_demo.backup_cli verify \
  /var/lib/browserops/backups/snapshot-001 \
  --manifest-sha256 EXPECTED_MANIFEST_SHA256

/opt/browserops/venv/bin/python -m browserops_demo.backup_cli restore \
  /var/lib/browserops/backups/snapshot-001 \
  --data-dir /var/lib/browserops/restored-data \
  --manifest-sha256 EXPECTED_MANIFEST_SHA256
~~~

Run as the state owner; a host administrator can use sudo -u browserops to select
that same service account. The maintenance lock requires the current owner and
0600 permissions. Create the backup parent directory beforehand with mode 0700.
Use the digest returned by backup, retained through a trusted channel. Both
destinations must not exist.
Successful commands emit JSON; failures use stable error codes and nonzero exit
status.

Stop the API, **every worker instance**, and administration operations first.
Each live identity-store lifetime holds a shared host maintenance lock. Backup
takes a nonblocking exclusive lock and returns maintenance_busy if supported
application, worker or admin processes remain active. Idle workers are included.
This is a cooperative protocol; unrelated programs directly editing SQLite files
are outside its boundary.

With services quiescent, backup snapshots the identity database and cataloged
workspace databases using SQLite backup, including committed WAL content. It
validates catalog/database bindings, integrity, inventory and digests. Private
staging output is atomically published without replacing a concurrent destination.
Restore validates first and publishes only to a new directory.

Restoration preserves users/passwords, memberships, business data, tasks, workspace
bindings and sealed evidence. It clears sessions, worker capabilities and old
supervisor registrations. Users sign in again and workers establish fresh
presence. Incomplete tasks retain existing lease/recovery semantics. Restoring a
snapshot does not authorize repeated external writes or cancel remote effects.

Backups contain private identity and business data. Protect their access and
select an appropriate off-host destination and retention policy. This command
does not encrypt, schedule, replicate or upload backups.

Original attempt directories are excluded; restored workspaces receive empty
capture directories. Sealed ZIPs remain available from the database. Failed or
missing captures cannot be reconstructed when their source files were excluded,
so reconcile required captures before backup. See [Round 12](ROUND12.md).

Verification checks supplied content consistency, not a signature or compatibility
with an older application version. Automatic schema downgrade and rollback to an
older binary are not implemented.

## Cloud release acceptance

A third independent CI job uses a fresh Ubuntu 24.04 runner to:

1. Build the wheel, export hashed locked dependencies and assemble the manifest.
2. Install without an editable project, with Chromium outside the service home.
3. Start the shipped systemd units under the dedicated account. Check module
   locations, installed wheel hash, actual service UID and NoNewPrivileges.
4. Provision synthetic accounts; check static resources, API liveness, queued
   backlog and readiness with/without a fresh supervisor.
5. Execute a real isolated task and download/verify its persistent ZIP.
6. Check viewer denial, bounded metrics, SIGKILL-to-stale behavior, and refusal
   to back up while the API or an idle worker remains alive.
7. Stop services, back up, delete the original data directory, restore, and start
   a fresh application.
8. Check old-session denial, fresh login, unchanged business data, identical ZIP
   download, fresh presence and another verified task.
9. Run the installed CLI's default public suite outside the source checkout.

The SIGKILL test temporarily disables restart in a runtime-only drop-in so
staleness is observable; shipped restart policy stays unchanged. The destructive
harness requires explicit GitHub fixture opt-in before using reserved service
paths. It is not a production installer.

Uploads allow only the candidate package, small reports, aggregate metrics/status,
synthetic portable ZIPs and packaged-evaluation summaries. Private databases and
backup directories are excluded. Full tests/evaluation and secure runtime remain
separate required jobs. Final results are added to the PR after all three jobs and
CodeQL complete.

## References

- [Hatch build selection](https://hatch.pypa.io/latest/config/build/)
- [systemd execution environment](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html)
- [Python 3.12 SQLite backup](https://docs.python.org/3.12/library/sqlite3.html#sqlite3.Connection.backup)
- [Prometheus metric naming](https://prometheus.io/docs/practices/naming/)
