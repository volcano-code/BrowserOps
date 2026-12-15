# R21 · 独立网页评测与消融

本轮将评测放在 `evals/webbench`，保持 R20 的执行器、业务工具、提示和选择器不变。独立性指题集划分和评分实现。测试在自建、只读的合成 CRM 中运行，不能代表第三方盲测。题目只覆盖现有五种查询能力。版本化的正式题目和原始记录随本地实验包保存。

## 执行步骤

使用 Python 3.12，在源码目录按 [R19](ROUND19.md) 安装依赖及 Chromium。以下开发集运行不需要模型或私有文件，输出路径须不存在。

```bash
uv run --no-sync python -m evals.webbench.run evals/webbench/dev.json artifacts/dev-bench fixed
uv run --no-sync pytest -q tests/test_webbench.py
```

正式评测从本地交付包复制 heldout.json 到新的实验目录。两种模型通过现有本地 Ollama 接口推理，不调用远程模型。命令从源码根目录执行。

```bash
root=artifacts/experiment
mkdir -p "$root"
cp "$DATA/heldout.json" "$root/heldout.json"
for m in qwen llama; do
  uv run --no-sync python -m evals.webbench.intent "$root/heldout.json" "$root/parse-$m" "$m"
done
for arm in fixed rules qwen llama no_history no_retry; do
  uv run --no-sync python -m evals.webbench.run "$root/heldout.json" "$root/$arm" "$arm"
done
uv run --no-sync python -m evals.webbench.score "$root" "$root/analysis"
```

仅复核已记录的结果时，令 DATA 指向交付包内的 evidence 目录，并执行以下命令。复核不发起模型请求，也不启动浏览器。

```bash
uv run --no-sync python -m evals.webbench.score "$DATA" artifacts/rescore
```

## 实验单位与分母

- 12 个开发目标与 24 个保留目标分离。开发与测试使用两套客户编号。题集按标准化目标去重。每个保留目标各运行一个原始页面和一个变体，6 个变体分组各 4 题。两种布局共享同一份合成数据快照。
- 页面变体涉及行列重排、表头改名、详情入口改名、提交后首次加载中断、首次提交时条件漂移、下一页入口缺失。首次加载与条件异常沿用已支持的恢复控件，触发时机变化。表头与详情入口使用原执行器词表之外的名称。页面变化由测试服务生成，模型不接收变体编号、答案或评分信息。
- 比较页面变化时，排除 4 个变体无法完成的缺页对，比较另外 20 对。对所有可完成运行的总计使用 24 个原页加 20 个变体，分母 44。缺页必须识别实际缺失的入口并停止，不得交付部分结果。超时、提前结束和执行错误不计为正确停止。
- 原页面执行组接收已经确认的目标。语言组独立测试 24 条查询和 6 条应停止或澄清的请求，只生成提议。语义准确率按全部字段精确匹配，原始提议、程序校正后目标、非查询动作分开给出。两轨交集是诊断指标，不能充当从自然语言开始的连续执行成功率。
- fixed 和 rules 分别使用固定流程、固定加规则恢复。qwen 与 llama 使用页面级 ReAct。no_history 在 Qwen3 上仅移除最近动作，保留目标、当前观察、累计覆盖和纠错提示。no_retry 只关闭无效动作被拒后的第二次选择，仍检查参数、页面完整性与证据。Llama 3 没有参与消融。
- 同一个策略组复用浏览器进程，每次新建独立浏览上下文。运行器按固定种子调度，新建空白工作区，保留失败，不对失败题补跑替换。每个模型和场景只有一次首测，结果受硬件并发、推理服务和实现版本影响。

## 评分与审计

历史运行时继续核对逐表读取和最终结果。实验的独立评分器直接以 SQL 查询另行计算匹配行，比较完整字段与重复次数。离线复核程序重建合成数据库，核对题集哈希、计划与实际顺序、事件哈希链、模型用量及结果。完整交付包另含文件级校验清单。

`analysis/metrics.json` 保存配对汇总，`runs.csv` 列出网页明细，`language.csv` 列出原始和校正后的语义。图表里的运行时间不含启动合成服务和创建浏览器上下文的耗时。不能把不同分词器的 Token 数直接换算为费用。本次已公开解读的失败样例今后只用于回归，下一次泛化评估应重新冻结题目与变体。
