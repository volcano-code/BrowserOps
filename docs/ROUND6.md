# Round 6 — identity, roles, and workspace isolation

This document records the Round 6 boundary. [Round 7](ROUND7.md) extends it with
immutable approvals, explicit local execution, an operation ledger, and authority
versioning. In current secure mode, approval alone no longer creates a follow-up.

This round adds authenticated access to the existing CRM workbench, approval APIs,
and read-only task queue. The normal application and worker start in `secure` mode.
An explicit `demo` mode remains for synthetic evaluation and historical regression
tests. This is an application security boundary for a local, single-host deployment;
it does not complete the production deployment or approved-write agent milestones.

## Identity and data boundaries

A trusted control database stores local users, password hashes, session hashes,
workspace memberships, short-lived worker capability hashes, and security events.
Each provisioned workspace has its own business tables, task queue, event history,
and evidence directory:

| Item | Location under `BROWSEROPS_DATA_DIR` |
|---|---|
| Identity and membership catalog | `identity.sqlite3` |
| Workspace business data and queue | `workspaces/WORKSPACE_ID/data.sqlite3` |
| Workspace attempt evidence | `workspaces/WORKSPACE_ID/artifacts/RUN_ID/attempt-NNN/` |

Only host administration provisions these directories. HTTP requests select a
cataloged workspace with one `X-Workspace-ID` header; they cannot submit database or
artifact paths. Missing authentication returns 401, a missing/duplicate workspace
header returns 400, an unknown or inaccessible workspace returns 404, and an action
outside the current role returns 403. Resource IDs are looked up only in the selected
workspace database. Equal customer IDs, task IDs, or idempotency keys in different
workspaces do not share records.

`WorkspaceRegistry.get()` checks the trusted path, rejects symlink escape, and
verifies the database's persisted workspace ID and random `data_binding`. A cached
context is rejected if its binding changes. The worker resolves the queue, grader
database, and evidence root from this same context. Before starting a browser or
calling a model, its attempt checks authenticated `GET /api/workspace` against the
expected workspace ID and database-instance binding. Merely pointing at a different
database containing identical synthetic records cannot pass this check.

Host users who can alter the control database, workspace files, Python code, or
process environment remain trusted administrators. Directory checks do not isolate
a malicious operating-system user or defend against an attacker with equivalent
filesystem privileges.

## Role policy

| Action | Viewer | Operator | Approver | Admin |
|---|:---:|:---:|:---:|:---:|
| Read workspace CRM, tickets, follow-ups, approvals, runs and events | Yes | Yes | Yes | Yes |
| Submit read-only agent tasks | — | Yes | — | Yes |
| Cancel tasks in the workspace | — | Yes | — | Yes |
| Create follow-up proposals | — | Yes | — | Yes |
| Approve or reject proposals | — | — | Yes | Yes |
| Manage workspace memberships | — | — | — | Yes |
| Read workspace security events | — | — | — | Yes |

Operators may cancel any run in their workspace, including another member's run.
The policy is workspace-wide, not ownership-only. An admin can both propose and
approve; this release does not require two distinct people for a decision.

The API derives task submitters, proposal creators, and decision-makers from the
authenticated identity. Compatibility fields such as `created_by` and `approver`
cannot impersonate another user in secure mode. Task records persist the submitting
user and workspace outside model-controlled `task_json`. Reusing an idempotency key
with a different task, provider, retry budget, or submitting identity is a conflict.

Membership and account state are read on each request. Removing or demoting a member
changes authorization on their next request; disabling an account and resetting its
password also revoke its sessions. The last active workspace admin cannot be removed,
demoted, or disabled. Local administration is required to provision accounts; there
is no public registration endpoint.

## Sessions and request protection

Passwords contain 12–256 characters and use a random salt with stdlib scrypt
`N=2**15, r=8, p=3, dklen=32`. This is one of the configurations in the
[OWASP password storage guidance](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html).
The database never stores the password or raw bearer session/service token. Session
and service tokens contain 256 random bits and are stored as SHA-256 hashes.

An HTTPS session uses a `__Host-browserops-session` cookie with `Secure`, `HttpOnly`,
`SameSite=Strict`, and `Path=/`, without a Domain attribute. The server enforces an
eight-hour absolute lifetime and a thirty-minute idle lifetime. Logout invalidates
the session server-side. In explicitly enabled loopback HTTP development, the cookie
is named `browserops-dev-session` and cannot have the Secure flag.

Login requires JSON and the exact configured Origin. Other cookie-authenticated
mutations require both that Origin and the session's `X-CSRF-Token`. The workbench
keeps the CSRF token in memory; it does not put credentials in localStorage or
sessionStorage. Mixed session and bearer credentials, duplicate authentication
headers/cookies, and invalid bearer tokens are rejected without a fallback identity.
Responses use `Cache-Control: no-store`, a same-origin Content Security Policy,
`nosniff`, frame denial, and a no-referrer policy. HTTPS responses also send HSTS.

Login attempts are atomically limited before password hashing: ten per normalized
account per five-minute window and sixty per observed peer per five-minute window.
A successful login resets the account window; the peer window is not reset.
Unknown accounts use a dummy password hash and receive the same failure message.
The process limits concurrent password hash computations. Deployments still need
normal HTTP request-size, connection, proxy, and availability controls.

## Worker authority and revocation

A secure worker requires an explicit `--workspace`. It may not substitute an arbitrary
queue or evidence root. It rejects an imported legacy task lacking trustworthy
submission provenance and checks the submitting user still has `agent.submit` before
execution, at lease heartbeat intervals, and before accepting a result.

Each attempt receives a short-lived capability bound to that user and workspace.
Its TTL is the attempt timeout plus sixty seconds, capped at one hour. The parent
revokes it when the attempt ends. Membership changes revoke existing capabilities;
regranting a role does not revive an old token. Each capability lookup also checks
the current account state and membership. The application permits these capabilities
only on reviewed business GET/HEAD routes and the workspace-binding handshake, never
on task APIs, proposal/approval mutations, membership management, or audit APIs.

The capability crosses a private stdin pipe in a host-controlled envelope, separately
from `task_json`. It does not appear in command arguments, model messages, result
records, or event artifacts. The browser injects it only after checking the request's
exact origin, endpoint, query, and method. It replaces page-supplied authentication
headers, uses no browser-wide credentials, and never follows redirects.

Revocation denies subsequent HTTP reads immediately on their next authorization
check. The supervisor rechecks at heartbeat intervals and begins stopping an attempt
when it detects revocation, using the configured shutdown grace before escalation.
Database operations also take time; the interval is not an absolute stop-time bound.
A successful result is checked again before being accepted.
Already authorized requests or data already sent to an explicitly enabled model
provider cannot be recalled. A killed parent may leave a capability until its bounded
TTL expires, while the existing child-parent watchdog handles process cleanup.

## Start a secure development workspace

Install dependencies and Chromium using the README, then use the same environment
in the API, administration, and worker terminals. This loopback-only example is an
explicit HTTP development configuration:

```bash
export BROWSEROPS_AUTH_MODE=secure
export BROWSEROPS_DATA_DIR="$PWD/.data/browserops"
export BROWSEROPS_PUBLIC_ORIGIN=http://127.0.0.1:3100
export BROWSEROPS_ALLOW_INSECURE_HTTP=1
```

Provision an account and a workspace. The password prompt does not echo input and
requires confirmation; no default password is shipped:

```bash
uv run python -m browserops_demo.auth_cli user-create admin --display-name "Workspace Admin"
uv run python -m browserops_demo.auth_cli workspace-create operations --name "Operations" --owner admin
uv run python -m browserops_demo
```

Open `http://127.0.0.1:3100`, sign in with that account, and select Operations. In a
second terminal with the same environment:

```bash
uv run python -m browserops_agent worker --workspace operations --loop --worker-id worker-a
```

Use `--once` to process at most one task, or add `--run-id RUN-ID` to select a queued
run. Multiple workers may share the same workspace's local SQLite file. Run a
separate configured worker for each workspace. The provider remains `fixture` unless
the API and worker both enable the compatible provider explicitly.

For HTTPS, configure `BROWSEROPS_PUBLIC_ORIGIN` to the exact external HTTPS origin,
remove the insecure HTTP opt-in, and serve the application through appropriately
configured TLS termination. The default origin is `https://localhost:3100`; the
application does not generate a certificate or start a TLS proxy. A remote HTTP
origin is rejected even when the development opt-in is set. If an internal worker
origin differs, set `BROWSEROPS_AGENT_ORIGIN` explicitly; it must be HTTPS or an
explicitly permitted loopback HTTP origin and must pass the database-binding check.

Add a member or change a role through the host CLI:

```bash
uv run python -m browserops_demo.auth_cli user-create analyst
uv run python -m browserops_demo.auth_cli member-set operations analyst viewer
uv run python -m browserops_demo.auth_cli member-set operations analyst operator
uv run python -m browserops_demo.auth_cli member-remove operations analyst
uv run python -m browserops_demo.auth_cli password-reset analyst
uv run python -m browserops_demo.auth_cli user-disable analyst
```

`--data-dir PATH` is a global CLI option placed before the subcommand. Controlled
noninteractive provisioning may use `user-create` or `password-reset` with
`--password-stdin`; never place real passwords in command arguments, tracked files,
or CI output. Workspace admins may inspect and manage existing members through the
workbench access view and the member API. Account creation remains host-only.

## Upgrade existing Round 5 data

1. Stop old API and worker processes. Old code does not enforce these identities.
2. Retain a backup of the old SQLite database and its evidence. Use SQLite's backup
   mechanism or stop all writers before a filesystem copy; do not copy an active WAL
   database without its committed state.
3. Set the secure environment above and create the intended administrator.
4. Copy the legacy database into a newly provisioned workspace:

```bash
uv run python -m browserops_demo.auth_cli workspace-create operations --name "Operations" --owner admin --import-database .data/browserops-demo.sqlite3
```

5. Add only intended memberships, start the secure API and workspace worker, and
   verify login and representative business records.

The import uses SQLite backup and leaves the source unchanged. It refuses an existing
destination or a source bound to another workspace, and assigns the copy a fresh
database-instance binding. Queue schema v3 adds nullable `submitted_by` and
`workspace_id` columns without guessing legacy identities. Existing business and
terminal run records remain available to authorized members. Legacy queued work must
be cancelled/resubmitted under an authenticated identity; a secure worker fails
unattributed work with `authorization_revoked`. Round 4's interrupted running records
retain the earlier conservative `legacy_worker_interrupted` migration behavior.

Demo evaluation is still available without accounts:

```bash
uv run python -m browserops_agent demo --output artifacts/isolated-demo
```

That command owns an isolated synthetic server and explicitly opts it into demo
mode. To run the historical anonymous workbench manually, set
`BROWSEROPS_AUTH_MODE=demo` for both server and worker and keep it on loopback. Demo
mode uses `BROWSEROPS_DEMO_DB_PATH`; secure mode uses the workspace registry. An
invalid login in secure mode never switches to demo mode.

## Verification and remaining work

Acceptance tests cover session expiry/revocation, credential ambiguity, Origin and
CSRF checks, role permissions, same-ID/different-data workspace separation, forged
actor fields, idempotency isolation, worker binding, capability restrictions,
revocation during execution, safe imports, and the real Chromium workbench. Legacy
tests explicitly select demo mode; secure tests never inherit a global demo override.
Cloud CI preserves JUnit reports, synthetic screenshots, and fixture evaluation
evidence. Judge a result using its actual commit SHA and completed Actions run.

The next security milestones remain OIDC/SSO and MFA, production account recovery,
independent browser/network isolation, immutable approval payload and authority
binding for an agent write path, durable write reconciliation, production evidence
retention/export, deployment packaging, and operational monitoring. Local password
authentication and workspace RBAC do not by themselves establish those guarantees.
