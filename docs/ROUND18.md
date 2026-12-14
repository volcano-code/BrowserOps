# Constrained read selection and local model comparison

The earlier selector could copy ticket priority into a customer filter, or widen
the ticket status after both tables had been read. The runtime rejected these
actions before dispatch. The new selector constructs the exact remaining read
objects from the validated goal. Completed reads disappear even when they returned
no rows or the visible observation history is truncated. The finish action becomes
available once the required reads have completed.

Both the prompt and the per-step JSON Schema come from this list. The application
still parses every reply, checks scope and rejects repeated reads. The model must
emit a decision on every step. No answer rows or expected labels enter its prompt.
The fixed policy consumes the first option with zero inference calls. The model
policy can choose the order on a two-source task. Single-source reads and the
terminal step have one legal choice each. This measures constrained execution.
It gives limited information about open-ended planning.

## Reproduce on public regression material

Follow the [local setup](ROUND14-15.md) for Python 3.12, Ollama and Chromium.
Use only installed local tags. Inspect the digests, use a fresh output location,
and run each model separately. The same prompts, limits and synthetic database
apply to each run. The example uses a 16K server context and disables thinking.
A model's native context limit may be smaller. Keep individual prompts short.

```bash
ollama list
export BROWSEROPS_MODEL_RESPONSE_FORMAT=json_object
for model in 'qwen3:8b-q4_K_M' 'llama3:8b' 'deepseek-r1:32b'; do
  BROWSEROPS_MODEL_NAME="$model" uv run --no-sync python -m evals.intent_zh.compare \
    --split held_out --selector-format json_schema \
    --output "artifacts/comparison-${model%%:*}" || break
done
```

The comparison CLI defaults to schema decoding for arm C. Set
`--selector-format json_object` for the same candidate prompt without constrained
decoding. This option affects the selector only. The typed-goal evaluation CLI
continues to honor its configured response format. The workbench and production
worker defaults remain unchanged.

For a separately frozen challenge, follow the [30-request plan format](ROUND16.md).
The 20 public regression cases above differ from a local 30-request challenge.
Use manifest.json for the actual checkout, input hashes, model and output formats.
Compare end_to_end_verified, nonquery_action_correct and unexpected_tool_use.
Arm C reuses B's parser outputs. Report selector failures separately from upstream
intent failures. For a selector-only control, replay identical validated goals for
each model. Report the number of distinct tasks and repetitions separately.
Use the usage ledgers for costs and include invalid and blocked attempts.
