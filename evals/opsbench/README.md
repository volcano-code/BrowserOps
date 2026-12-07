# OpsBench

OpsBench contains three versioned public fixture suites. The fixed dataset date
is **2026-11-30**, independent of the machine clock.

| File | Scope | Dataset |
|---|---|---|
| `tasks.v0.json` | Eight original API/business workflows, including approval and idempotency; not executed by the read-only agent | Original demo |
| `tasks.readonly.v1.json` | Twelve original read-only cases: customer lookup, segments and tickets | `crm-baseline-v1`, 100 customers and 60 tickets |
| `tasks.readonly.v2.json` | Thirty read-only cases across five goal families, including customer/support joins and follow-up candidates | `crm-support-v2`, 100 customers and 70 tickets |

The current v2 suite has 5 development and 25 public held-out cases. Each case
names an acceptance contract published in `acceptance.v1.json`. IDs and canonical
descriptor hashes bind the rule version; expected rows are not part of task
instructions. The independent grader derives them from the actual database.

## Run and replay

```bash
uv sync --locked --dev
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync python -m browserops_agent eval --provider fixture \
  --suite evals/opsbench/tasks.readonly.v2.json --repetitions 3 --order-seed 11 \
  --output artifacts/opsbench
uv run --no-sync python -m browserops_agent replay \
  artifacts/opsbench/repeat-001/R3-SEGMENT-HIGH14/events.jsonl
```

Omitting `--suite` selects v2; omitting `--repetitions` performs one run per case.
Use a fresh output directory. The CLI starts a private synthetic demo process,
applies the selected data profile before serving requests, and supplies its exact
SQLite file to the independent grader. Every case/repetition receives a fresh
browser session and its own evidence directory. The shuffled schedule is
reproducible from the seed, suite and Python environment. The explicit saved
schedule is authoritative for reproducing an artifact.

The support profile atomically adds ten linked tickets after checking the exact
pristine baseline. It creates positive multi-ticket and high-priority-open
scenarios while preserving original customer and ticket records. It is not
applied to ordinary workspaces. Evaluation also validates the actual initial
snapshot against the named profile; a wrong dataset fails before browser calls.

To reproduce the original data profile, explicitly select
`--suite evals/opsbench/tasks.readonly.v1.json` with a new output directory.

## Acceptance

1. The typed goal and execution limits must be satisfied.
2. Successful observations cover the entire requested scope, including empty
   results. Joined goals require both customer and ticket reads.
3. Answer rows are complete, unchanged observed records. Joined completion checks
   also compute the exact requested relationship and reject narrow, inconsistent
   or duplicate observations.
4. A separate read-only SQLite grader independently computes the expected result.
   Missing, extra, modified and duplicate rows fail exact comparison.
5. All four business table hashes match the fixed suite baseline before and after
   every case, and at suite end. Setup, teardown and evidence failures cannot be
   treated as verified executions.

The grader does not expose expected records or database snapshots to the model,
and does not reuse application filtering or the fixture's join implementation.
Snapshot equality detects captured state changes, not a transient write that is
later reverted. Browser policy separately blocks unsupported requests.

## Reports and interpretation

- `manifest.json`: suite hash, dataset fingerprint/date, acceptance hashes,
  provider, limits, repetitions, seed, saved schedule and available code revision.
- `suite.json`: the exact validated task definitions and public split/tag metadata.
- `run-records.jsonl`: one record for every planned task/repetition pair, including
  failures, interrupted runs and not-yet-executed placeholders in partial reports.
- `report.json` / `report-summary.txt`: overall, per-family, per-split and per-task
  counts, descriptive timings, status/error counts, usage and answer consistency.
- `repeat-NNN/TASK-ID/`: runtime journal/result, browser evidence, screenshots and
  the evaluator's `evaluation-record.json`.

All scheduled runs remain in success-rate denominators. Known failed-run timings
remain in timing distributions, and unavailable values are counted separately.
Unknown tokens and unknown cost stay null. Agent timing, case lifecycle
and evaluation-loop duration have separate meanings stated in `timing_scope`;
the loop excludes CLI dataset/server setup. None is secure queue
throughput. Percentiles use nearest rank. Repeated fixed fixtures are dependent
observations, so these reports make no binomial confidence or unseen-model
generalization claim.

The default **fixture provider is not an LLM**. It plans from a typed goal and
copies/joins observed records without database or expected-answer access. Its
success validates the execution and checking pipeline, not natural-language
reasoning, live-model reliability or prompt-injection resilience. The public
held-out split is not a blinded benchmark. `--provider compatible` requires
explicit provider configuration; each repetition may incur model charges.

Cloud CI runs v2 three times (90 attempts), replays every journal and uploads
available evidence for seven days, excluding the private demo-server directory.
The repeated evaluation uses broker-controlled direct browser sessions; separate
secure-workbench tests and the runtime benchmark exercise kernel-isolated workers.
See [Round 11](../../docs/ROUND11.md) for precise business semantics and limitations.

## Original workflow validation

```bash
uv run --no-sync python evals/opsbench/validate_tasks.py
uv run --no-sync pytest tests/test_opsbench.py -q
```

External CRM writes, live-model comparisons, unseen benchmarks and production
capacity remain separate milestones.
