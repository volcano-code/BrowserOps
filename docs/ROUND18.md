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
`--selector-format json_object` for plain JSON decoding with each legal response shown
as a complete example. This changes both prompt layout and decoding. This option affects the selector only. The typed-goal evaluation CLI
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

## 本地实验记录 · 2026 年 12 月 14 日

主测提交为 `05f71b0`。三款本地模型共用 30 条新编中文请求、同一合成数据快照和评分器。每款模型独立解析一次，B 使用固定读取，C 使用逐步约束解码。10 条非查询包括追问、拒绝及超范围。误读表示本应不查时执行了业务读取。

| 本地模型 | 原始目标匹配 | B 查询通过 | C 查询通过 | 非查询动作正确 | 误读题数 | C 总模型请求 |
|---|---:|---:|---:|---:|---:|---:|
| Qwen3 8B | 19/20 | 20/20 | 20/20 | 10/10 | 0 | 78 |
| DeepSeek-R1 32B | 20/20 | 20/20 | 20/20 | 7/10 | 3 | 86 |
| Llama 3 8B | 16/20 | 17/20 | 17/20 | 5/10 | 1 | 80 |

B 每款模型使用 30 次请求，C 另需 48、56、50 次决策。表中各自计入一次解析。Llama 主测的选择阶段曾被中断，使用原先冻结的解析结果重跑整个选择阶段。表格只统计完整批次。工作台保留人工确认，评测在独立合成库中自动执行提议，以发现非预期读取。

单独给定相同的 20 个已验证目标，三款模型在约束解码下均通过 20/20。其中特别需要区分，12 个单数据源任务只有一个可用读取动作，另外 8 个任务可以选择先读哪张表。只有当读取齐全时才提供结束动作。因此这一结果只反映约束执行与核验。普通 JSON 对照中出现大量格式错误，后续版本在该模式下提供完整输出示例。两种模式的结果须分开报告。

优先采用 Qwen3 解析和固定执行。实验覆盖自编小样本，真实推理仅在本机执行，没有生产客户或付费模型。公开回归材料和本地测试题分开保管。位于仓库中的回归命令可用于核验流程，不能复现私有题集上的具体分数。
