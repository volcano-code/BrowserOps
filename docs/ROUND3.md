# Round 3: bounded read-only agent

Round 3 connects a model decision interface to a constrained browser workflow and
independent completion checks. The deliverable is a runnable single-agent loop with
reproducible evidence. The default provider is deterministic; live-model quality is
an explicitly separate evaluation.

## Supported work

| Goal kind | Goal fields | Required answer |
|---|---|---|
| `customer_lookup` | `customer_id` | The complete customer row |
| `customer_segment` | `priority`: low/medium/high or null; `inactive_days`: 0–365 or null | Every matching complete customer row and the returned `as_of` date |
| `ticket_lookup` | `customer_id`: ID or null; `status`: open/closed or null | Every matching complete ticket row |

Customer IDs have the form `CUST-0005`. Inactivity uses the synthetic dataset clock
**2026-11-30**, not the host's current date. The filter includes customers whose last
contact is on or before that date minus the requested number of days.

A task combines natural-language context with a strict goal. The goal is the
acceptance contract; this release does not extract arbitrary business goals from
prose alone. A segment task looks like:

```json
{
  "task_id": "HIGH-PRIORITY-14-DAYS",
  "instruction": "Find all high-priority customers with no contact for at least 14 days. Return their complete records and the dataset date.",
  "goal": {
    "kind": "customer_segment",
    "priority": "high",
    "inactive_days": 14
  }
}
```

Save this as `task.json`. Unknown properties, unsupported goals, malformed customer
IDs, and invalid filter values are rejected. Task files contain goals, not expected
answer rows or database access instructions.

## Run commands

Install the locked dependencies and Chromium before using browser-backed commands:

```bash
uv sync --locked --dev
uv run playwright install --with-deps chromium
```

### Isolated demo

```bash
uv run python -m browserops_agent demo --output artifacts/round3-demo
uv run python -m browserops_agent demo --task task.json --output artifacts/custom-task
```

The default task is the high-priority/14-day segment. `demo` owns a fresh synthetic
database and local server, runs the agent, and passes that exact database to the
independent grader. The fixture provider is the default. The helper is designed for
the Linux/cloud development environment; its process isolation is not a hardened
security sandbox.

Output directories must be fresh. Use a new name for each invocation or omit
`--output` to use a unique default directory. The commands print their result and
artifact location; inspect the actual status rather than assuming success.

### Existing demo server

Start the workspace in a separate terminal:

```bash
uv run python -m browserops_demo
```

Then run a task against it:

```bash
uv run python -m browserops_agent run --task task.json --origin http://127.0.0.1:3100 --database .data/browserops-demo.sqlite3 --output artifacts/existing-demo --provider fixture
```

`--origin` is an HTTP(S) origin without a path, credentials, query, or fragment. It
must serve the reviewed demo route and data contracts. This option does not turn
the registry into a general website operator.

`--database` must point to the same SQLite file served by the target. The isolated
`demo` command establishes that relationship automatically; `run` relies on the
operator's configuration. Omit `--database` when no matching database verifier is
available. Valid grounded completion then has status `completed_unverified`.

### Executable evaluation

```bash
uv run python -m browserops_agent eval --suite evals/opsbench/tasks.readonly.v1.json --output artifacts/opsbench --provider fixture
```

The read-only suite exercises supported goals through the browser and independent
grader. Its 12 cases are labeled as three development and nine held-out cases.
Evaluation writes `report.json`, `report-summary.txt`, and a separate artifact
directory for each task. The earlier `tasks.v0.json` remains the broader demo business-contract seed
set, including approval and write scenarios that this read-only agent cannot run.

Always retain the suite, code revision, provider identity, run outcomes, and
artifacts together. A public fixture partition is useful for engineering discipline
but is not proof of unseen-model generalization. The deterministic provider's result
must not be presented as an LLM success rate.

### Replay recorded evidence

```bash
uv run python -m browserops_agent replay artifacts/round3-demo/events.jsonl
```

Replay validates the journal's ordering, hash links, terminal event, and linkage to
the run summary. It does not rerun browser actions, call the model, re-query current
business state, or independently establish the authenticity of all recorded data.

## Optional model provider

`--provider compatible` uses the HTTP gateway. It is selected explicitly; fixture
runs never fall back to it. Configure the endpoint and model you intend to use:

| Variable | Meaning / default |
|---|---|
| `BROWSEROPS_MODEL_BASE_URL` | Required API prefix, such as `https://provider.example/v1`; `/chat/completions` is appended |
| `BROWSEROPS_MODEL_NAME` | Required configured model identifier |
| `BROWSEROPS_MODEL_API_KEY` | Optional bearer credential when the endpoint requires authentication |
| `BROWSEROPS_MODEL_RESPONSE_FORMAT` | `json_object` by default; optional `json_schema` |
| `BROWSEROPS_MODEL_TOKEN_PARAMETER` | `max_completion_tokens` by default; optional `max_tokens` |
| `BROWSEROPS_MODEL_TIMEOUT_SECONDS` | Total HTTP-call deadline, default 30 seconds |
| `BROWSEROPS_MODEL_MAX_OUTPUT_TOKENS` | Maximum requested per-call output allowance, default 8192 |
| `BROWSEROPS_MODEL_MAX_REQUEST_BYTES` | Serialized request limit, default 262144 bytes |
| `BROWSEROPS_MODEL_MAX_RESPONSE_BYTES` | Response limit, default 262144 bytes |
| `BROWSEROPS_MODEL_INPUT_PRICE_PER_MILLION` | Optional configured input price in USD per million tokens |
| `BROWSEROPS_MODEL_OUTPUT_PRICE_PER_MILLION` | Optional configured output price in USD per million tokens |

The CLI reads environment variables. To use a private `.env` in Bash, first copy and
populate the example, then export its values into the process environment:

```bash
cp .env.example .env
# Edit .env with your intended endpoint, model, and private credential if required.
set -a
. ./.env
set +a
uv run python -m browserops_agent demo --provider compatible --output artifacts/live-model-demo
```

The final command makes real model requests and can incur provider charges. Only
send data appropriate for that endpoint. The examples use the synthetic demo.
Never commit a populated `.env` or put credentials in task instructions.

The gateway requires HTTPS except for an explicit localhost/loopback endpoint. It
does not follow redirects, inherit proxy configuration, automatically retry, or
choose another provider. Stable error codes replace raw provider error bodies.
Refusals, truncated completions, malformed envelopes, and invalid usage fail
explicitly. Caller cancellation propagates while the HTTP resources close.

JSON object mode instructs the provider to return JSON while the runtime validates
the complete decision schema locally. Optional JSON schema mode translates common
tagged-union syntax; it still requires compatible provider/model schema support.
There is no automatic fallback request. See the [official Chat Completions
reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)
for response formats and output-token parameters.

## Decisions and tools

Each model response contains exactly one structured action. For example:

```json
{
  "action": {
    "name": "crm.find_customers",
    "priority": "high",
    "inactive_days": 14
  }
}
```

| Tool | Purpose |
|---|---|
| `crm.get_customer` | Read one customer through its fixed demo route |
| `crm.find_customers` | Read complete customer rows with validated filters |
| `support.find_tickets` | Read complete ticket rows with validated customer/status filters |
| `browser.observe` | Read bounded current-page text and metadata |
| `browser.screenshot` | Save the current page screenshot and its hash |
| `finish` | Submit structured answer rows for provenance and optional independent grading |

Domain tools navigate to reviewed JSON endpoints inside Playwright. They do not
call the database directly or accept a model-provided URL. A result that is
truncated, malformed, or inconsistent with its record count is rejected. Page
text, record names, and ticket titles remain untrusted observations, not new
instructions. The model has no click, form-submit, arbitrary selector, JavaScript,
shell, approval, or write tool.

The fixture provider makes decisions from the typed goal, reads the browser result,
requests a screenshot, and copies complete observed records. It contains no
precomputed row answers and has no grader database handle. Its zero model-token
usage reflects the absence of an LLM call, not free inference on a real provider.

## Budgets and result interpretation

Default runtime limits are eight model decisions, 90 seconds for the agent loop,
96000 context characters, six recent observations, 8192 requested output tokens
per call, and a 50000 reported-token stopping threshold. Startup and teardown are
outside the agent-loop deadline; the browser and HTTP adapter have their own
timeouts. Repeating the same action three times terminates a stalled run.

The `demo`, `run`, and `eval` commands accept `--max-steps` and
`--timeout-seconds`. Other runtime limits are available through the Python
`RunLimits` contract. Keep the gateway's maximum output allowance at least as large
as the runtime's requested per-call allowance; a mismatch fails before the request.

Context limits preserve complete observations or fail; they do not silently remove
records from a business answer. The output-token parameter bounds the requested
completion allowance. Reported input/output usage is checked after each response,
so a response can cross the cumulative threshold. Missing provider usage cannot
support a hard token-spend claim. Step/time/byte limits still apply.

| Status | Meaning |
|---|---|
| `verified` | Grounded completion and independent database checks passed |
| `completed_unverified` | Grounded completion without a configured independent database verifier |
| `verification_failed` | Independent answer/date/state checks failed |
| `invalid_completion` | Finish did not satisfy observed-data completion requirements |
| `invalid_response` | Invalid model decision or tool payload |
| `policy_blocked` | Browser or read policy denied the operation |
| `provider_error` | Configured model transport failed; inspect the stable `error_code` |
| `tool_error` | Domain lookup did not return a valid complete observation |
| `step_limit`, `time_limit`, `context_limit`, `token_limit` | A configured execution limit stopped the run |
| `stalled`, `cancelled`, `execution_error` | Repetition, caller cancellation, or another execution failure |

Unknown token totals and cost remain null. Estimated `cost_usd` requires complete
usage and both explicitly configured prices; it is not a provider invoice and does
not automatically include cached-token discounts or pricing tiers.

For `demo` and `run`, process exit code 0 means verified completion, 3 means
`completed_unverified`, and 1 means a completed run failed or hit a limit. Startup,
configuration, or artifact-validation errors return 2. Evaluation returns 0 only
when every case is verified; replay returning 0 means recorded integrity passed,
not that a new business operation was executed.

## Independent grading and artifacts

The grader reads the same demo database through a read-only SQLite connection. It
captures all four business tables before execution, derives the expected result
without calling the demo's filtering code, compares full records and the fixture
date, and compares the final database snapshot. Missing, extra, duplicate, or
altered answer records fail grading.

Each run records:

| Artifact | Contents |
|---|---|
| `run.json` | Actual status, counters, timing, usage/cost, answer, grade, terminal journal hash |
| `events.jsonl` | Ordered task, decision, observation, usage, verification, and terminal events |
| `browser-evidence.json` | Browser action evidence and returned-data/screenshot hashes |
| `blocked-requests.json` | Requests rejected by the browser policy |
| Screenshots, when requested | Current-page image evidence with recorded hashes |

Artifacts may contain full task and customer/ticket observations. The shipped demo
data is synthetic; these files are not a redacted production audit export. Hash
links support integrity inspection but are not cryptographic signatures or
immutable remote storage.

## Validation scope and next gates

Unit and adapter tests cover invalid input, provider failures, response limits,
timeouts, cancellation, and grounded completion. Real Chromium tests exercise the
demo and browser policy. The evaluation uses the fixture provider by default and
requires no model key. Consult the actual test and CI artifacts for current results;
this guide intentionally contains no fixed pass count or unrun success claim.

Remaining gates include live-model quality and prompt-injection evaluation,
production identity/RBAC, isolated browser workers, external connectors and their
verifiers, approved-write policy, durable evidence, and operational recovery. The
current final-state database comparison cannot detect a transient write that was
reverted. Reviewed application routing is not an OS/network sandbox, and this
release does not authorize arbitrary websites or production credentials.
