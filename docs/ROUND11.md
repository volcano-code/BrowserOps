# Round 11 — business joins and repeatable acceptance

Round 11 expands the read-only agent from three single-domain goal families to
five business goals. It adds a public dataset with meaningful support escalations,
explicit acceptance versions, and repeated evaluation with complete accounting.
The existing authenticated queue, lease-bound read capability, browser isolation
and human-approved write path retain their boundaries.

## Business tasks

### Customer and support overview

```json
{
  "task_id": "SUPPORT-OVERVIEW-005",
  "instruction": "Return the complete customer record and all open and closed support tickets for CUST-0005.",
  "goal": {"kind": "customer_support_overview", "customer_id": "CUST-0005"}
}
```

The answer contains the complete customer record plus all linked tickets,
regardless of ticket status. An existing customer without tickets still produces
the customer row. A missing customer produces an empty answer. `as_of` is `null`.
Successful covering customer and all-status ticket reads are required in all
three cases. Reading only open tickets cannot justify a complete overview.

### Customers needing follow-up

```json
{
  "task_id": "FOLLOWUP-CANDIDATES-001",
  "instruction": "Find high-priority customers last contacted at least 14 days ago with at least two unresolved support tickets.",
  "goal": {
    "kind": "customer_followup_candidates",
    "priority": "high",
    "inactive_days": 14,
    "min_open_tickets": 2,
    "high_priority_only": false
  }
}
```

The answer contains each matching customer exactly once, with its complete
original row. Customer priority is optional. Inactivity uses the fixed dataset
date and includes the exact day boundary. The minimum ticket count is inclusive;
only open tickets count, and `high_priority_only=true` additionally requires
ticket priority `high`. `inactive_days` defaults to 14 and accepts 0–365;
`min_open_tickets` defaults to 1 and accepts 1–60. The answer must state the
observed dataset date. No proposal, approval or follow-up is created.

Both goals are available through task JSON, authenticated queue submission and
the workbench. The overview displays customer and support records separately so
ticket fields are not lost under customer columns. Date-based results display
their dataset date. Role checks apply to the new form controls and server APIs.

## Read and verification boundary

The new goals reuse `crm.get_customer`, `crm.find_customers` and
`support.find_tickets`. No HTTP route, write method, arbitrary selector or model
tool has been added. A fixture run makes two business reads, takes a screenshot
and finishes: four planning-protocol calls and three tool actions. The fixture
derives joins only from observed rows. It has no database handle or expected
answer data.

Joined completion requires both observation domains, including for empty answers.
It validates row schemas, actual dates, query coverage, duplicate/conflicting
observations, complete join membership and the declared date. A missing
observation, narrower query, wrong ticket status, forged customer, missing row or
duplicate result fails completion. These checks also apply when the optional
database grader is unavailable; such a successful result remains unverified.

The independent grader computes the result separately from raw SQLite tables in
the pre-run snapshot. It does not reuse the fixture's or completion check's join
implementation. It compares exact complete rows without order significance and
checks all columns in customers, tickets, approvals and followups for final-state
changes. An observation-level omission can therefore still fail database grading.
Snapshot equality cannot detect a transient change that is reverted before the
next capture, and the trusted host/grader is outside Chromium's isolation boundary.

## Published acceptance contracts

`evals/opsbench/acceptance.v1.json` publishes five descriptors. Each has a stable
identifier such as `browserops.customer_followup_candidates.v1` and a canonical
SHA-256 digest. The descriptor states row types, selection semantics, required
read scopes, date rules and the unchanged-state rule; it contains no expected
fixture answers. `packages/browserops_agent/acceptance.py` provides the matching
runtime catalog. A regression test compares the published catalog with it.

Suite schema 2 requires explicit `suite_id`, `dataset_id` and a matching
`acceptance_contract` on every case. Unknown versions, mismatched contracts,
duplicate task IDs, unexpected properties and unsupported data profiles fail
validation before model/server startup. Task payloads retain the original strict
`task_id`, `instruction`, `goal` structure. Runs record the contract ID/hash in
their start event; grader results record the contract ID. Contract hashes bind
the stated rules, while the recorded code revision and tests bind implementation.
Semantic changes require a new reviewed contract version rather than relabelling
old results. This does not migrate or pin previously queued tasks to old binaries.

## Public dataset and case coverage

The ordinary demo remains 100 customers and 60 tickets. Its original ticket data
has at most one ticket per customer and no high-priority open tickets, so it
cannot exercise every new condition positively.

The evaluation-only `crm-support-v2` profile preserves all original records and
adds 10 deterministic linked tickets. Its 70 tickets contain 47 open, 23 closed,
and 6 that are both high-priority and open. Preparation requires a fresh, exact
baseline database with no business operations or queue activity, and inserts the
additional tickets in one transaction. It rejects modified data or repeated
application. It runs before the private demo server starts. Evaluation then
independently checks the actual initial snapshot against the selected profile.

`tasks.readonly.v2.json` contains 30 public cases:

| Goal family | Cases | Representative boundary |
|---|---:|---|
| Customer lookup | 3 | Existing and nonexistent customer |
| Customer segment | 5 | Inclusive inactivity, empty result, all customers |
| Ticket lookup | 4 | Customer, status, empty result, all tickets |
| Customer/support overview | 6 | Mixed status, multiple tickets, no tickets, missing customer |
| Follow-up candidates | 12 | Ticket thresholds, high/open selection, date boundaries, deduplication |

The original twelve task definitions are preserved in the v2 suite, but execute
against the explicitly different support profile. To reproduce their original
dataset, select `tasks.readonly.v1.json`; schema 1 remains supported with the
original three goal families and `crm-baseline-v1`.

There are 5 development and 25 public held-out cases. "Held-out" names a public
regression split, not unseen model evaluation data. The independent unit tests
also use a separate six-customer/nine-ticket fixture, so edge-case checks are not
limited to the published profile.

## Repeated evaluation

```bash
uv sync --locked --dev
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync python -m browserops_agent eval \
  --provider fixture --suite evals/opsbench/tasks.readonly.v2.json \
  --repetitions 3 --order-seed 11 --output artifacts/opsbench
```

The CLI defaults to v2 with one repetition. Repetitions accept 1–10, with at most
1,000 scheduled runs. The seed determines a shuffled order independently for each
repeat. Every task/repetition pair gets a separate fresh browser session and
`repeat-001/TASK-ID` evidence directory. Existing evaluation artifacts are refused.
Configured model requests may recur for every repetition; CI uses only fixture.

The evaluation manifest records the canonical suite hash, data fingerprint/date,
contract hashes, exact schedule, execution limits, provider, seed, repetitions and
available Git checkout identity. `suite.json` preserves the full task definitions.
Every scheduled pair appears in `run-records.jsonl` and `report.json`, including
setup failures, execution failures, interruption and not-yet-run placeholders.
Partial reports are checkpointed throughout execution. A teardown or evidence
failure cannot retain a verified evaluation status merely because the agent
returned a successful result.

The actual business hash is checked against the initial baseline before each
case and after normal execution and browser teardown, then at suite end. Failed
setup, teardown or snapshot capture cannot produce a verified evaluation record;
their missing measurements remain explicit. A persistent mutation cannot become
the next case's accepted baseline. Reports provide total and verified counts, status/error
counts, unknown usage/cost preservation, per-goal/split/task statistics and
per-task answer consistency across repetitions. Missing measurements have their
own count. Failed attempts with known timings remain in timing populations.

Agent runtime, case lifecycle and evaluation-loop duration are
separate measurements. Lifecycle includes snapshot reads, browser startup,
execution, teardown and the post-run snapshot, but stops before serializing the
evaluation record. The evaluation-loop clock includes previous checkpoints and
stops when the current report is constructed; it excludes CLI dataset/server
setup and the final report write after that timestamp. See `timing_scope` in each
report. Percentiles use nearest rank; the median is separately reported.
These are descriptive observations, not queue throughput or secure-worker
latencies. Repeating the same deterministic public tasks does not yield
independent trials, confidence bounds on model reliability or production tail
guarantees.

## Cloud gates and evidence

Cloud CI runs the new 30-case suite three times (90 runs) and replays each journal.
It also exercises both new goals through authenticated workbench submission,
mandatory isolated Chromium workers, independent grading and rendered results.
The separate fresh-runner runtime job retains the existing 1/2/4-worker profile,
36 measured tasks, 7 warmups and real cancellation/SIGKILL probes. New goal
evaluation does not replace the previous lease and kernel-boundary gates.

The two artifact names are `browserops-round11-evidence` and
`browserops-round11-runtime`, retained for seven days. The evaluation artifact
excludes the private demo-server directory, including its database and logs.
Consult the PR and Actions jobs for the actual latest commit's outcomes. This
document describes implemented acceptance; it does not assert that an unexamined
workflow run passed.

This stage provides business task depth and reproducible engineering evidence.
Live-model comparisons, genuinely unseen tasks, production deployment, external
CRM writes, durable evidence hosting and service-level objectives remain separate
milestones.
