# BrowserOps architecture

## Product boundary

BrowserOps targets a CRM and support workflow: inspect customer context, prepare a
follow-up proposal, obtain approval, execute the authorized operation, verify the
saved result, and retain evidence. The current agent implements only the **read-only
portion**. Demo users can exercise the application's separate approval/write APIs;
the agent has no tools for them.

## Current implementation and remaining work

| Capability | Current implementation | Remaining work |
|---|---|---|
| Application | FastAPI workspace and deterministic SQLite CRM/ticket data | External connectors and multi-user workbench |
| Task contract | Natural-language instruction plus validated lookup/filter goal | Broader intent extraction with explicit acceptance contracts |
| Planning | One structured model decision per loop iteration; deterministic fixture provider or explicit compatible endpoint | Live model quality, robustness, and cost evaluation |
| Browser execution | Guarded Playwright reads, fresh BrowserContext, fixed tool routing | Isolated worker and network egress enforcement |
| Approval | Demo proposal, decision, idempotency, and follow-up verification | Authenticated RBAC and immutable approval binding |
| Completion | Complete observed records, plus optional independent same-database grading | Connector-specific verifiers for remote systems |
| Evidence | Local ordered hash journal, summaries, browser evidence, screenshots | Durable object storage, signatures, retention, access controls |
| Runtime | Step/time/context/output limits and reported-token stopping threshold | Durable checkpoints and recovery when justified by workloads |
| Evaluation | Executable read-only suite and adversarial integration tests | Independent live-model comparisons and broader unseen tasks |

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
and answer models. Supported task goals are customer lookup, customer segmentation,
and ticket lookup. The instruction supplies context; the typed goal supplies the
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

## Model transport

The fixture provider chooses an action from the typed goal, requests a screenshot,
and copies a browser observation into its answer. It has no database handle or
precomputed expected answer. It measures the harness and verification path, not
natural-language understanding or real model behavior.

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

The grader must read the database actually served to the browser. `demo` owns both
the server and its database; `run --database` relies on the operator to supply the
matching database. Final-state equality does not detect a transient write that was
subsequently reverted. Concurrent application writes also invalidate the isolated
demo assumption.

Each run stores a summary, ordered event journal, browser evidence, blocked requests,
and any requested screenshots. The journal links canonical payload hashes and a
terminal hash in the run summary. Replay checks recorded integrity without executing
tools. Hashes expose accidental changes and broken ordering; an attacker able to
rewrite all artifacts can recompute them. No signature, external timestamp, or
immutable storage guarantee is claimed.

## Cloud engineering and later stages

GitHub branches and pull requests remain the source of truth. CI installs Chromium,
runs unit/API/browser tests and the fixture-based evaluation, and performs static
checks. CodeQL scans first-party code. No real model credentials are required by
the default validation path.

FastAPI, Pydantic, SQLite, Playwright, and the bounded single-agent runtime implement
the current slice. Browser Use 1.0.4 remains a comparison adapter. Production identity,
tenant isolation, approved writes, durable execution, external connectors, and
deployment remain separate milestones. Optional frameworks are considered only when
these workloads and measurements establish a need.
