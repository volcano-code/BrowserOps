# BrowserOps architecture

## Two execution paths

![BrowserOps system overview](system-overview.svg)

The CRM worker below runs confirmed business queries. An opt-in, source-only
[WebMall workbench](../evals/miniwob/workbench39.py) uses a separate queue
database and a local process for four test shops. It does not inherit the CRM
worker's network isolation guarantees. The [market queue](../packages/browserops_demo/market_queue.py)
shares the durable queue implementation. The [episode runner](../packages/browserops_agent/execution.py)
binds a decision to its model input and a checkpoint to the execution configuration.
Reading can resume from matching evidence. An unresolved submission requires
review. The browser receipt establishes delivery, while the [independent evaluator](../evals/miniwob/audit43.py)
scores labelled experiments. The default shopping policy remains R39. R43 is
selectable and R43.1 is restricted to the follow-up study.

## CRM product boundary

BrowserOps targets a CRM and support workflow: inspect customer context, prepare a
follow-up proposal, obtain approval, execute the authorized operation, verify the
saved result, and retain evidence. The current agent implements only the **read-only
portion**. Authenticated users can exercise the application's separate approval/write APIs;
the agent has no tools for them.

## Chinese request to verified result

The [workbench example](ROUND24.md) distinguishes customer priority from ticket
priority. In a secure session, an optional parser sees only the instruction and
one optional clarification. The host validates every field, checks customer ID
provenance and reconciles explicit day, customer and ticket constraints. The
operator previews the applied goal. A scoped confirmation token refers to the
server-held task. The client cannot supply replacement filters on confirmation.

![Confirmed web reads, isolation and verification](workbench-architecture.svg)

The server records the read path on the queue row. The typed form uses the
existing API registry. Confirmed Chinese requests use the HTML renderer scoped
to the active workspace. The worker selects a fixed sequence of authorized tools
and visits only the two tables and their stylesheet. A configured model may map
unfamiliar labels to visible candidates. The agent never chooses a navigation URL.
The host broker checks the current route policy before making each request.
The application rechecks attempt authority inside each business read.

The host grader compares every source and final record with the database.
A second SQL query checks the confirmed goal. A page index binds result rows to
screenshots. After queue completion the evidence vault seals the runtime journal,
screenshots, choice records when present and isolation report. An authorized
download builds the replay from that sealed ZIP and the installed HTML template.
Neither the current CRM contents nor the raw attempt folder supply replay data.

During evaluation, a second check compares these results with the reference
intent. That distinction catches a correct answer to the wrong query. The
reference labels are available only in the offline experiment.

## Current implementation and remaining work

| Capability | Current implementation | Remaining work |
|---|---|---|
| Application | Session-authenticated workbench, workspace-specific SQLite CRM/ticket data, task controls and result timeline | External connectors, federated SSO/MFA |
| Task contract | Opt-in Chinese preview, single clarification and validated typed goals | Broader intent extraction with explicit acceptance contracts |
| Planning | One structured model decision per loop iteration; deterministic fixture provider or explicit compatible endpoint | Broader task families and provider comparisons |
| Browser execution | Rootless Chromium namespaces for secure workers, host read broker, guarded Playwright tools | Deployment resource quotas, broader sandbox threat validation |
| Approval | Immutable customer snapshot and payload, revocable authority, separate human-approved execution, atomic local receipt and readback | Approved agent write tools after isolation gates; remote connector reconciliation |
| Completion | Complete observed records, plus optional independent same-database grading | Connector-specific verifiers for remote systems |
| Evidence | Per-attempt journals/reports/screenshots, immutable workspace ZIP storage, role-based downloads, retention, transactional audit export and offline deployment backup | Replicated object storage, signatures, scheduled off-host backup and source-directory retention |
| Operations | Installed systemd API/worker profile, supervisor presence, scoped readiness/metrics and quiescent backup/restore | External deployment/TLS acceptance, alert delivery, aggregate resource capacity and multi-host availability |
| Runtime | Agent limits plus a leased local queue, supervised child attempts, fenced completion, cancellation, bounded read-only recovery | Distributed scheduling, remote write-outcome reconciliation, deployment process isolation |
| Evaluation | Local model comparisons, public read-only suite and integration tests | External evaluation and broader unseen tasks |

## Round 3 execution boundary

```mermaid
flowchart TD
    Task["Validated task and goal"] --> Runtime["Bounded agent runtime"]
    Runtime <--> Gateway["Fixture or model gateway"]
    Runtime --> Registry["Read-only tool registry"]
    Registry --> Browser["Guarded Playwright session"]
    Browser --> App["Synthetic CRM application"]
    App --> DB["SQLite business state"]
    Runtime --> Grader["Independent read-only grader"]
    Grader --> DB
    Runtime --> Journal["Run journal and artifacts"]
```

`browserops_agent.contracts` defines strict, extra-field-rejecting task, action, row,
and answer models. Current task goals cover customer lookup, segmentation, ticket lookup,
customer support overviews and follow-up candidate selection. The instruction supplies context; the typed goal supplies the
acceptance criteria. Neither grants new execution permissions.

`browserops_agent.context` assembles a bounded request containing the task, decision
schema, and recent complete observations. Page content, record fields, and tool
results are explicitly labeled untrusted data. An observation that cannot fit is
not silently truncated into an apparently complete business answer.

`browserops_agent.runtime` asks the configured gateway for one decision, validates
the returned JSON locally, and dispatches only a registered tool. Malformed output,
unknown operations, repeated identical actions, exhausted limits, and failed
verification terminate the run with an explicit status. A model's finish request
is not by itself successful completion.

The model-facing tools are `crm.get_customer`, `crm.find_customers`,
`support.find_tickets`, `browser.observe`, and `browser.screenshot`. The registry
constructs the URL and parameters in trusted code. Domain reads navigate the
browser to reviewed JSON endpoints and validate complete records. The model does
not supply arbitrary URLs, CSS selectors, executable code, or HTTP methods.

## Workbench queue and worker supervision

`browserops_demo.agent_queue.AgentQueueStore` shares the demo store's SQLite
connection and lock. Every queue mutation uses an explicit write transaction;
transition events commit with the corresponding state change. The API accepts
strict typed tasks, lists runs, exposes public lifecycle events, and requests
cancellation. The browser workbench polls the active view, renders complete saved
results, and shows the distinction between cancellation requested and cancelled.
Worker IDs, ownership tokens, idempotency keys, and local artifact paths are omitted
from public run responses. Session and current workspace role checks precede access;
each selected workspace supplies its own queue connection.

`browserops_agent.worker` claims an attempt with a worker identity, fresh random
lease token, increasing attempt number, and database-clock expiry. Heartbeats,
artifact registration, and completion require that same live ownership. An expired
token cannot be renewed, even before another worker reclaims the task. Cancellation
that commits before completion suppresses the successful answer. Terminal results
are not overwritten by late cancellation or stale workers.

```mermaid
flowchart TD
    UI["Task workbench"] --> API["Task and cancellation API"]
    API --> Queue["SQLite queue and events"]
    Supervisor["Worker supervisor"] --> Queue
    Supervisor --> Attempt["Per-attempt process"]
    Attempt --> Runtime["Read-only agent and browser"]
    Attempt --> Evidence["Attempt evidence"]
    Evidence --> Supervisor
```

The parent process renews leases independently of model and browser execution in
the child. It monitors cancellation, shutdown, and the attempt deadline. On Linux,
each child starts a new process session; shutdown allows cooperative cleanup before
forcibly stopping the attempt's process group. The Python/Node attempt remains
trusted; Round 8 separately isolates its Chromium subtree and binds that subtree's
lifetime to its parent. A child watches for supervisor loss and cancels its own task; if cleanup
exceeds its grace period it stops its own POSIX process group. A suspended machine
or blocked event loop still needs independent deployment-level lifetime controls.

Before each claim, expired leases are recovered. Only validated, supported
read-only tasks with remaining attempt budget return to `queued`; cancelled tasks
and exhausted attempts terminate. Recorded runtime failures do not automatically
retry. New attempts receive separate directories, and only a current owner can
commit the terminal queue result. Reads and provider charges can still repeat;
fencing is a result-ownership guarantee, not exactly-once execution.

Queue schema v3 is migrated transactionally; Round 6 adds trusted submission
identity and workspace columns without inventing identities for legacy records. Round 4/schema v1 queued and terminal records are
preserved; its running records become `failed / legacy_worker_interrupted`. Round 5/
schema v2 runs retain their existing lease state; the upgrade only adds nullable
submission provenance. Secure workers reject unattributed runs when they are claimed.
Operators must stop old workers before migration: Round 4 lacks lease checks, while
Round 5 lacks the identity and workspace checks introduced here. SQLite remains a local file shared by processes on one host, not a queue
for multiple machines through network storage. See [Round 5](ROUND5.md) for the
configuration, upgrade sequence, states, and API contract.

## Identity and workspace boundary (Round 6)

`SecurityConfig` defaults to secure mode. The control SQLite catalog stores users,
scrypt password hashes, hashed opaque sessions and worker capabilities, current
memberships, and security metadata. Exact Origin plus session CSRF checks protect
cookie-authenticated mutations. Session data does not authorize a workspace by
itself: the server rereads current account status and membership on every request.
The normal browser UI keeps credentials out of web storage and invalidates prior
workspace requests and visible data when switching or signing out.

`WorkspaceRegistry` supplies one context containing the selected workspace's business
store/queue, grader database, evidence root, and persisted random database-instance
binding. HTTP clients provide only a workspace ID. The registry rejects unknown,
unprovisioned, incorrectly bound, or escaping paths. Imports copy legacy databases
and preserve their originals. Secure workers reject legacy queued tasks whose
submission identity is missing.

```mermaid
flowchart TD
    User["Authenticated session"] --> Policy["Current workspace role"]
    Policy --> Context["Trusted workspace context"]
    Context --> Data["Workspace business data and queue"]
    Context --> Worker["Workspace worker"]
    Worker --> Check["Authenticated data binding check"]
    Check --> Browser["Read-only browser capability"]
    Worker --> Grader["Same-database grader"]
    Grader --> Data
```

The worker capability is separate from task/model content, restricted to reviewed
reads, bound to one workspace and current submitter authority, and revoked after an
attempt. The trusted host broker adds it after independent request-policy validation
with redirects disabled; Chromium never receives the credential header.
The supervisor rechecks submitter authority at heartbeats and before accepting a
result. A host administrator and the agent/driver processes remain trusted. Round 8
isolates Chromium's filesystem and network separately. See [Round 6](ROUND6.md) for cookies, lifetimes, role
permissions, revocation timing, administration, and migration.

## Approved local operations (Round 7)

`ApprovedOperationService` receives an already resolved trusted workspace context.
It holds an identity `BEGIN IMMEDIATE` transaction while entering a workspace write
transaction, always in identity → workspace order. It never resolves a registry
context while holding the identity lock. Final request validation runs immediately
after the workspace lock is acquired, including replay and verification paths.
These short local transactions contain no browser, provider, or external HTTP calls.

The service compares immutable user and membership authority versions at positive
approval and first execution. Membership version tombstones survive removal, so
regranting access cannot revive an earlier approval. Account disablement or password
reset also invalidates old authority. The control transaction serializes these
checks against authority changes; it is not a distributed transaction across files.

`ApprovedOperationStore` owns `approval_operations` and `operation_events` in the
workspace database. A canonical payload binds the operation, workspace database
instance, creator and authority, complete customer snapshot, follow-up content,
idempotency key, and expiry. SQL triggers prevent changes to bound payload fields,
approval attribution, committed receipts, and invalid state transitions.

Approval moves an operation from `pending_approval` to `ready` without inserting
business data. Explicit execution rechecks the digest, live snapshot, authority,
and expiry, then commits the follow-up, approval reference, operation receipt, and
event in one workspace transaction. The original operation ID is the stable write
identity. A committed replay cannot enter the insert path again.

Verification opens a fresh read-only connection to the same persistent database
and compares the saved row to both the immutable receipt and approved content.
The verification state/event is persisted separately from the business commit.
Readback failure leaves the committed receipt available; a later verify only checks
existing data. An unavailable readback is not successful verification, and a result
mismatch never silently overwrites or recreates a follow-up. The UI recovers a lost
acknowledgement by querying the original operation ID.

The browser tool registry and worker capabilities remain read-only. Hashes and SQL
triggers protect the application protocol, not against an administrator who can
replace code or databases. External APIs require separate idempotency, verification,
and unknown-outcome contracts. See [Round 7](ROUND7.md) for the state/API contract,
role matrix, migrations, and failure cases.

## Model transport

The fixture provider chooses an action from the typed goal, requests a screenshot,
and copies a browser observation into its answer. It has no database handle or
precomputed expected answer. It measures the harness and verification path, not
natural-language understanding or real model behavior.

Queue submissions and worker execution with the compatible provider require the
explicit `BROWSEROPS_AGENT_ALLOW_COMPATIBLE=1` gate in both processes. Direct CLI
runs retain their explicit provider selection. This gate does not replace user
authorization, which is enforced separately in the workspace API and worker.

The optional compatible gateway uses Chat Completions over HTTPX. Endpoint and model
selection are explicit configuration; there is no default paid endpoint or automatic
provider fallback. Remote endpoints require HTTPS. The client does not follow
redirects, use environment proxies, or retry automatically. It applies a total
deadline, transport timeouts, input/output byte limits, and a per-call output-token
parameter. Provider failures are recorded as stable codes without raw bodies or keys.

JSON object mode is the compatibility default. Opt-in JSON schema mode translates
tagged-union schema syntax for common provider subsets; local validation remains
authoritative. Model/provider compatibility and real model quality require separate
evaluation. See the [Chat Completions reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)
and [HTTPX configuration documentation](https://www.python-httpx.org/environment_variables/).

Missing usage stays unknown. Cost is an estimate only when both token counts and
explicit input/output prices are available. The reported-token threshold is checked
after a response and can be crossed by that response; it is not a billing guarantee.

## Browser policy

The browser session validates the origin and an immutable application-specific
policy before allowing a request. The demo policy includes reviewed paths, known
query parameters and values, and GET/HEAD only. It rejects URL credentials,
noncanonical paths, unsupported query parameters, duplicate parameters, and
unapproved origins. UI selection is limited to named controls and reviewed values.

Request routing fetches one response with redirects disabled and blocks redirect
responses. WebSockets are blocked and service workers are disabled. This matters
because [Playwright route continuation follows redirects differently from a fresh
intercepted request](https://playwright.dev/python/docs/api/class-route), and its
[WebSocket routing](https://playwright.dev/python/docs/api/class-browsercontext#browser-context-route-web-socket)
has a separate API.

These controls apply to a trusted demo's reviewed endpoints. They do not establish
that arbitrary GET endpoints have no side effects, isolate the browser process,
prevent all host-level egress, or provide a production sandbox. External untrusted
workloads need an isolated worker and independent network policy.

## Completion, verification, and evidence

The runtime checks that a finish answer is backed by complete relevant domain
observations. Unknown, altered, omitted, or unrelated records cannot become a valid
completion merely because the model claims success. Without a database verifier,
the resulting status remains `completed_unverified`.

`DemoReadOnlyGrader` independently opens SQLite in read-only mode. It captures raw
customer, ticket, approval, and follow-up rows in a consistent transaction, derives
the expected answer itself, and compares complete records and the dataset clock.
It also compares before/after hashes of all four tables. The grader does not reuse
the application's filtering implementation or expose expected answers to the model.

The grader must read the database actually served to the browser. Secure queued
runs derive it from the trusted workspace context and verify an authenticated
workspace/database binding before execution. `demo` owns both the server and its
database; direct `run --database` relies on the operator to supply the matching database. Final-state equality does not detect a transient write that was
subsequently reverted. Concurrent application writes also invalidate the isolated
demo assumption.

Each run stores a summary, ordered event journal, browser evidence, blocked requests,
and any requested screenshots. The journal links canonical payload hashes and a
terminal hash in the run summary. Replay checks recorded integrity without executing
tools. Hashes expose accidental changes and broken ordering; an attacker able to
rewrite all artifacts can recompute them. No signature or external timestamp is
claimed.

For secure queued runs, Round 12 seals the current terminal attempt into a bounded
portable ZIP after child shutdown. Archive bytes, manifest, digest and capture
receipt commit together in the workspace SQLite database. Ready archives are
immutable through the supported API and database triggers; current-session role
checks and an atomic access receipt gate each download. A separate capture status
allows host reconciliation without changing a verified business result or
rerunning the browser. Expired archives are denied immediately and an explicit
administrator prune clears their BLOB while retaining metadata and audit history.
These controls do not prevent a host administrator from replacing database files
or schema. Original capture directories and external copies have separate
retention. See [Round 12](ROUND12.md) for exact integrity and durability boundaries.

## Installed services and operations

Round 13 installs the runtime wheel outside the checkout and supervises API and
worker processes through the shipped systemd units. A dedicated service account
owns private state; code and browser files are read-only to it. Namespace preflight
and actual browser execution remain separate gates.

Worker presence uses a separate workspace table and heartbeat from task leases.
Administrator snapshots combine that presence with rolled-back database write
probes and queue/evidence aggregates. Presence never grants capabilities or proves
browser/model availability. Metrics have fixed labels and no task or user content.

Each identity-store lifetime holds a shared host lock. Offline backup takes the
exclusive lock before copying identity and workspace databases. Restore publishes
only to a fresh destination, preserves durable business/evidence state, and clears
sessions, worker capabilities and presence. Original capture files are outside the
backup scope. See [Round 13](ROUND13.md) for the supported boundaries.

## Cloud engineering and later stages

GitHub branches and pull requests remain the source of truth. CI installs Chromium,
runs unit/API/browser tests and the fixture-based evaluation, and performs static
checks. CodeQL scans first-party code. No real model credentials are required by
the default validation path.

FastAPI, Pydantic, SQLite, Playwright, and the bounded single-agent runtime implement
the current slice. Browser Use 1.0.4 remains a comparison adapter. Federated production identity,
independent host/network isolation, approved agent writes and external recovery rules,
external connectors, and production deployment remain separate milestones. The current durable queue
covers only supported read-only tasks on one host. Optional frameworks are considered only when
these workloads and measurements establish a need.

## Chromium kernel boundary and independent egress (Round 8)

Secure queue attempts always construct `ControlledBrowserSession` with the
bubblewrap profile. Preparation probes real kernel namespace/privilege invariants
and rejects protected workspace, control, evidence or working paths that overlap
read-only runtime mounts. Chromium receives no host credential environment or
unrelated inherited descriptors. Private CDP pipes connect it to the trusted driver.
The Python runtime and database grader continue on the host.

The browser has a private network namespace with no host bridge. The session's
route callback sends URL/method only to `ReadOnlyEgressBroker`, which independently
checks both original and serialized targets, injects fixed per-origin credentials,
and enforces response, concurrency and total-time limits. It cannot follow
redirects, retain cookies or use ambient proxy/authentication settings. The driver
fulfills the bounded response over CDP. A denied/failed request has no direct
network fallback.

Kernel acceptance creates contexts with no application route hooks and checks
network/file denial against working, unisolated Chromium controls. Separate probes
check namespaces, environment, inherited descriptors and parent-death cleanup.
Authenticated queue acceptance still verifies the returned records against the
actual host workspace database. The CI gate treats unavailable isolation as failure.

Read [Round 8](ROUND8.md) for the exact mount profile, protected-path rules,
per-process/UID resource limits, host prerequisites, evidence contracts and remaining
CDP/kernel/deployment risks. Direct synthetic demos remain explicitly unisolated;
the authenticated queue has no opt-out.
