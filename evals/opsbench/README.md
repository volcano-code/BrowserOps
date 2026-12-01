# OpsBench

OpsBench contains two distinct contracts. `tasks.v0.json` preserves the eight
original API/business workflow cases, including approval and idempotency. The
read-only agent does not execute those write workflows.

`tasks.readonly.v1.json` is an executable suite with three development cases and
nine held-out parameter cases: individual customer lookup, missing customer,
priority/inactivity filters, an exact date boundary, empty result sets, all
customers, customer tickets, closed tickets and all tickets. The fixed data date
is **2026-11-30**, independent of the machine clock.

## Run the suite

```bash
uv sync --locked --dev
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync python -m browserops_agent eval --provider fixture --output artifacts/opsbench
uv run --no-sync python -m browserops_agent replay artifacts/opsbench/R3-SEGMENT-HIGH14/events.jsonl
```

Use a new output directory for each invocation. The CLI starts its own isolated
synthetic demo process, binds a local socket, and supplies the exact same SQLite
file to the independent grader. Each task gets a fresh browser context and its
own journal. CI uploads the summary, per-run results, browser evidence and
screenshots, excluding the SQLite files.

## What a passing run means

1. The agent completed a typed read-only task within the configured budgets.
2. A successful observed query covers the requested goal, including empty results.
3. Every answer row appears unmodified in the relevant browser observations.
4. A separate read-only SQLite snapshot grader independently computes the full
   expected set. Missing, extra, altered and duplicate rows fail.
5. Business table hashes are identical before and after completion.

The grader never passes expected answers or database snapshots into the model
context. It does not reuse the application's filtering implementation. Snapshot
equality proves final-state consistency; it cannot detect a transient change that
was later reverted. The browser policy independently blocks unsupported requests.

## Interpreting the report

`report.json` records per-case status, split, verified fraction, latency, model
call count, token usage, configured-price cost estimate and artifact trace hashes.
Unknown provider usage and unknown cost remain null.

The default **fixture provider is not an LLM**. It chooses a query from the typed
goal and copies its answer from observed rows; it has no expected-record table
or database access. Its success rate measures the execution/verification harness,
not language understanding, planning quality or real model reliability. A local
fake HTTP model test also exercises the compatible gateway transport. Both remain
deterministic tests.

The development/held-out split separates regression scenarios, but the fixtures
are public and are not a blinded benchmark. The typed goal provides query intent;
free-form instruction interpretation is not assessed by the fixture provider.
Use `--provider compatible` with explicit environment configuration for a live
model run, and report that provider, model, limits and results separately.

## Original fixture validation

```bash
uv run --no-sync python evals/opsbench/validate_tasks.py
uv run --no-sync pytest tests/test_opsbench.py -q
```

Write-agent success rates, production websites, operating-system isolation, model
comparisons and multi-tenant authorization remain outside this suite.
