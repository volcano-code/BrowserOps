# R20 · 让模型根据网页反馈选择下一步

沿用 [R19 网页工作台](ROUND19.md)、本地 Ollama 接口与独立数据库评分器。新增页面级 ReAct 循环。所有运行从已确认的结构化目标开始，使用本地合成数据，模型看不到数据库、参考答案、行明细或截图。此处评测网页执行，中文理解仍由其他实验单独评测。

## 本地运行

从源码目录使用 Python 3.12 和 uv。先执行 R19 的安装步骤，确认 `ollama list` 显示所需本地标签。每次使用空目录。没有安装模型时仍可运行前两条。

```bash
uv run --no-sync python -m browserops_agent.webdemo --layout mixed --output artifacts/fixed
uv run --no-sync python -m browserops_agent.webdemo --layout mixed --recover --output artifacts/rules
uv run --no-sync python -m browserops_agent.webdemo --layout mixed --react \
  --ollama qwen3:8b-q4_K_M --output artifacts/agent
uv run --no-sync pytest -q tests/test_webreact.py tests/test_webdesk.py
```

首条命令遇到条件重置时预期退出码为 1。打开第三条生成的 `replay.html`，选择左侧的恢复或拦截事件，再按客户编号定位原图。结果以 `report.json` 的联合核验为准。

| 策略 | 业务决策 | 页面决策 |
|---|---|---|
| 默认 | 固定选择器 | 固定读取，遇到异常停止 |
| `--recover` | 默认固定 | 已知情况使用规则，恢复筛选、有限重载、有大页时切换 |
| 仅 `--ollama` | 模型 | 沿用 R19 的程序控制 |
| `--ollama ... --react` | 模型 | 模型逐步选择读取、切换页大小、查看详情、翻页、恢复筛选、重载、结束或停止 |

## 决策与纠错

1. 业务层从已授权的子任务中选择读取顺序。浏览器提交确认过的条件，检查表格、筛选框和分页。仅在页面提供相应操作时加入候选。
2. 每次调用只生成一个动作。执行器检查动作是否在当前候选中、是否违反读取完整性。比如工单详情尚未读取时提议翻页，程序会拒绝执行，将失败原因带入下一步，并移除该动作。一次重选后仍无有效动作就停止。
3. 发现筛选重置时先冻结累计数据，模型可选择重查本页或停止。程序只能重新提交原条件。加载中断时模型可选择重载或停止。每次任务两种恢复各至多一次。修复后重新读取控件、页码、总数和数据日期。缺页不能用已读行推测补齐。
4. 完整结果保存在执行器。程序核对记录唯一性、读取范围、来源行、最终结果和业务快照。即使模型希望结束，缺少证据也不交付名单。

页面提示包括目标、已完成表、已读页数和行数、当前条件、可见控件、缺失字段、剩余决策次数、反馈及最近动作。默认保留两步，可用 `--history 0` 至 `--history 40` 调整。超出 12,000 字符时先移除最早的历史，必要状态不允许截断。页面层最多 40 次模型请求，每次输出上限 48 tokens，累计用量超过 65,000 后停止。总任务仍受 240 秒时限约束。业务工具调用另计。

`events.jsonl` 和 `run.json` 记录上层业务选择及结果。页面观察和决策单独写入 `react/events.jsonl`，其中的 request 保存结构化输入，decision 保存所选动作和检查结果。两个层级的用量在 `report.json` 合计。回放展示的页面决策次数不含业务层。

## 复现实验

```bash
uv run --no-sync python -m evals.web_react --ollama qwen3:8b-q4_K_M --output artifacts/qwen
uv run --no-sync python -m evals.web_react --ollama llama3:8b --output artifacts/llama
uv run --no-sync python -m evals.web_context --ollama qwen3:8b-q4_K_M \
  --source artifacts/qwen/mixed/react --output artifacts/context-qwen
```

每批运行 8 个场景 × 3 种策略，再追加一次 mixed 长历史运行。正常、可调整页大小、组合故障、缺页共用回访目标，另有筛选重置、加载中断、空结果、换列概览。7 个场景可以完成，1 个缺页场景须停止。只有缺页原因明确且没有名单才计为正确停止。超时和其他错误另计。固定与规则在两批中重复执行，不能把重复次数当成独立样本。

比较上下文时分开看两种记录。mixed/long 让模型重新驱动浏览器，可能走不同路径。web_context 固定短历史运行的观察、反馈和已发生的动作，核对原始输入后，以长历史重新调用同一模型。它不执行新动作，仅比较相同观察序列上的页面输入 Token。不能从这个数字推断任务准确率、实际费用或速度。

## 适用范围

这是一套专用网页控制器。程序保留字段映射、表单参数、允许的动作、停止条件和结果计算。模型可以调整读取顺序和操作，但不会生成任意网址或操作代码。历史窗口、候选设计和失败场景都来自开发集，未做陌生站点泛化测试。用于固定页面的业务流程应优先比较规则方案。
