# Paired evaluation of Chinese customer requests

For current candidate filtering and selector decoding see [Round 18](ROUND18.md).

The command below compares three ways to answer the same request in the same
synthetic CRM. Each arm gets its own database seeded with the same rows.
Only the original words and public field definitions enter intent parsing.
A and B take the fixed sequence of reads. B and C share one frozen prediction
file. C sees the typed filters and observation counts and chooses the next
tool and when to finish. All arms use the same scoped read checks, Playwright
tools, result assembly from observation rows and independent outcome grader.

| Arm | Intent | Execution | Model inputs |
|---|---|---|---|
| A | Narrow, evaluation-only Chinese rules | Fixed | None |
| B | Local model plus validation | Fixed | User instruction and contract |
| C | Reuse B | Model selects constrained reads | B inputs plus goal, tool parameters, read status and counts |

The selector can still choose a wrong scope or finish too soon. Inconsistent
filters are blocked before a read. The host never silently replaces a selected
tool call. Numeric day bounds can be normalized at the intent boundary. See
`day_adjustment` for proposed and applied values and `guard_reason` for
replaced actions. A literal customer ID must come from the user. A proposal
grants no permission, and the authenticated UI still requires confirmation.
The rule parser is a benchmark baseline, unsuitable for handling real traffic.

## Run in a source checkout

Use the [local setup](ROUND14-15.md) with Ollama, Chromium, Python 3.12 and the
locked dependencies. Only a loopback model with zero configured prices is
accepted. Use a fresh output directory for each experiment.

```bash
uv run --no-sync python -m evals.intent_zh.compare --split development --output artifacts/r16-dev
uv run --no-sync python -m evals.intent_zh.compare --split held_out --output artifacts/r16-regression
```

The two published sets are regression material. The second split keeps its
historical name. Per input the harness reserves a maximum of one intent call
and four selector calls. The fixed planner consumes no model tokens. Both
planner types have the same four-step budget. One missing model usage record
stops that stage. Use the recorded usage ledgers for actual request counts.
The fixed controller's internal decisions do not count as model requests.

For a separately frozen 30-request challenge, supply `--split held_out --plan DIR`.
Provide requests.zh.jsonl and grader-key.zh.jsonl in the same schema as the
published data. Include plan.json with dataset crm-support-v2, requests_sha256
and labels_sha256 (file bytes), and five unique repeat_ids. The challenge
requires four examples per goal, five clarifications, three refusals and two
unsupported requests. The default run covers all 30. Launch `--repeat 1` and
`--repeat 2` in fresh directories to parse the five chosen inputs again.
Labels are checked by the host, never provided to a parser or tool controller.

Use `summary.json` and the three arm reports. Compare end_to_end_verified
against expected_queries. Execution success alone can credit a wrong intent.
Classify non-queries separately and review their messages against the rubric.
The browser harness checks synthetic records, not production permissions.
The workbench test below additionally exercises the real isolated worker.

## Confirm a request in the secure UI

```bash
uv run --no-sync pytest -q tests/test_intent_end_to_end.py
```

By default this replays five captured local Qwen3 responses, including a
clarification and a refused write. No model runs in CI. The isolated case
requires the Linux kernel profile from the main CI workflow. It checks the
two priority interpretations (8 and 4 rows), a 14-day follow-up (32 rows),
verified evidence, unchanged business data and workspace boundaries. To make
fresh local inference requests explicitly set BROWSEROPS_TEST_LOCAL_OLLAMA=1
with the local model settings. Running with `-m "not isolation"` checks only
the UI through enqueue, with no worker execution.
