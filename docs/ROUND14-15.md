# Local model evaluation and Chinese intent preview

These experiments use a local Ollama server and synthetic customer data. The API
preview is opt-in. A normal checkout still runs the deterministic provider.
Keep credentials and real customer text out of these experiments.

## Reproduce from the source checkout

Use Python 3.12, the locked dev dependencies, Playwright Chromium and an
already installed local Qwen3 model. Run the exports in a dedicated shell.
Confirm the exact model digest before comparing runs. Do not use a cloud tag.
The local price of zero describes API billing only. It leaves compute unpriced.

```bash
uv sync --locked --dev
uv run --no-sync playwright install chromium
# Source in a dedicated subshell. Use a local, installed Ollama model only.
unset BROWSEROPS_MODEL_API_KEY DEEPSEEK_API_KEY OPENAI_API_KEY
export BROWSEROPS_MODEL_NAME='qwen3:8b-q4_K_M'
export BROWSEROPS_MODEL_BASE_URL='http://127.0.0.1:11434'
export BROWSEROPS_MODEL_PROTOCOL=ollama
export BROWSEROPS_MODEL_CONTEXT_TOKENS=16384
export BROWSEROPS_MODEL_OUTPUT_PRICE_PER_MILLION=0
export BROWSEROPS_MODEL_INPUT_PRICE_PER_MILLION=0
export BROWSEROPS_MODEL_RESPONSE_FORMAT=json_object
export BROWSEROPS_MODEL_TIMEOUT_SECONDS=150
export BROWSEROPS_MODEL_MAX_OUTPUT_TOKENS=4096
BROWSEROPS_MODEL_MAX_OUTPUT_TOKENS=512 uv run --no-sync python -m browserops_agent eval \
    --decision-mode select --provider compatible --suite evals/opsbench/tasks.readonly.v2.json \
    --repetitions 1 --order-seed 11 --max-steps 4 --timeout-seconds 180 \
    --batch-budget 120 552960 1 4096 --output artifacts/review-30
```

Inspect the report even on exit 1. The public-suite gate requires every case
to pass. The selector sees a typed goal, the instruction and the actions,
counts, dates and completion status of prior reads. It must select the reads
and explicitly finish. Local code assembles rows only from observations that
cover the goal. The grader independently checks the synthetic business state.
Default direct mode asks the model for the answer rows too. These protocols
measure different tasks. The CLI selector does not change the secure worker.

Each run requires a fresh output directory. The four budget values cap calls,
tokens and estimated micro-USD, then reserve input tokens per call. Use an
independent provider-side spending limit for any separately authorized paid run.
Unknown usage stops a budgeted batch. Raw invalid model output is discarded.

```bash
for split in development held_out; do
    uv run --no-sync python -m evals.intent_zh.runner --provider compatible \
        --split "$split" --batch-budget 20 184320 1 8192 --output "artifacts/zh-$split" || break
    BROWSEROPS_MODEL_MAX_OUTPUT_TOKENS=512 uv run --no-sync python -m evals.intent_zh.pair \
        --split "$split" --source "artifacts/zh-$split" --output "artifacts/paired-$split" \
        --batch-budget 80 368640 1 4096 || break
done
```

The parser receives a single request with field definitions. Grading begins
after predictions are saved. The second command checks the prediction digest,
split, request hash, schedule and usage before reusing them. No second parser
call is made. Both paths use Playwright. The fixed path uses the fixture planner.
The paired path calls local Ollama again for each next action. These CLIs
report quality in summary.json and can exit successfully with incorrect answers.

## Single-pass results on 2026-12-12

| Synthetic data | Model actions | System actions | Exact goals | Verified fixed | Verified selector | Unexpected reads |
|---|---:|---:|---:|---:|---:|---:|
| Chinese development | 18/20 | 19/20 | 14/14 | 14/14 | 10/14 | 0/6 |
| Chinese held out | 19/20 | 19/20 | 12/14 | 12/14 | 12/14 | 0/6 |

The public typed suite scored 28/30 including 5/5 development and 23/25 public
held-out cases. The model sometimes transferred ticket priority to the customer
filter and tried to finish without enough data. The held-out Chinese run lost
a strict whole-week cutoff and confused no filter with a zero-day filter.
An identical result set did not override an incorrect goal. The two Chinese
sets use separate IDs and distinct reference goals. Both are now in the source
tree. Keep future blind evaluations separate. No production reliability is inferred.

## Workbench

On a secure, single-process API with the local settings above, opt in with
`BROWSEROPS_INTENT_ENABLED=1`. Authenticated submitters can preview a typed
goal, clarify once and explicitly confirm. Preview and clarification each
request inference. Preview state is scoped to the session, workspace and
permission version, expires after five minutes and is lost on process restart.
An unbound customer ID requests clarification. For multiple candidates, reply
with exactly one of the listed IDs. Confirmation enqueues through the existing
authority checks. The default execution provider remains fixture. Permitting
compatible worker inference is a separate opt-in. Agent tools stay read-only.
The CLI batch budget does not cap concurrent web requests. Use the local model
for this preview and keep the feature disabled for external traffic.
