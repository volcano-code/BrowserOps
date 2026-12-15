# BrowserOps R19 · 从网页读取回访名单

本轮在本地合成 CRM 上比较两条读取路径。R18 的接口工具适用于可直接读取结构化数据的系统。R19 提供独立的网页实验入口，实际提交表单、打开本页工单详情、翻页并读取当前表格。两条路径共用任务类型、选择器、运行时和数据库评分器。

## 快速运行

在安装 Python 3.12、uv 的 Linux 环境，从源码根目录执行。每次选择空输出目录。

```bash
uv sync --locked --dev
uv run --no-sync playwright install chromium
uv run --no-sync python -m browserops_agent.webdemo --output artifacts/web-01
uv run --no-sync python -m browserops_agent.webdemo --layout shifted --output artifacts/web-02
uv run --no-sync python -m browserops_agent.webdemo --layout transient --recover --output artifacts/web-03
uv run --no-sync pytest -q tests/test_webdesk.py
```

双击输出中的 `replay.html`，可以离线切换页面、查看重载前的中断画面或按客户与工单编号定位原始截图。默认任务先筛选已满 14 天未联系的客户，再核对仍有高优先级未结工单的人。默认数据集有 100 名客户、70 张工单，数据截至 2026-11-30。筛选后应完整读到 80 名客户和 47 张未结工单，最后 4 人入选，对应 5 张工单。客户 0005 有两张符合条件的工单。

| 选项 | 含义 |
|---|---|
| `--task` | followup 回访、customers 客户筛选、tickets 工单、lookup 客户、overview 概览、empty 查无此人 |
| `--dataset crm-baseline-v1` | 切换到 60 张工单的原始合成数据。相同回访目标的正确结果为空 |
| `--layout shifted` | 调整表头顺序和翻页链接文案 |
| `--layout transient` | 客户列表第 2 页首次加载中断。默认停止，启用 `--recover` 可以点击一次页面提供的重载链接 |
| `--layout gap` | 客户列表第 2 页缺少下一页。即使开启恢复也必须停止 |
| `--ollama qwen3:8b-q4_K_M` | 通过本机 Ollama 选择业务工具。需要已运行的本地服务和已安装的模型，默认使用固定选择器 |

受控中断用例预期返回退出码 1。正常运行返回 0。

```bash
uv run --no-sync python -m browserops_agent.webdemo --layout gap --recover --output artifacts/missing
uv run --no-sync python -m browserops_agent.webdemo --layout transient --output artifacts/interrupted
uv run --no-sync python -m browserops_agent.webdemo --layout transient --recover \
  --ollama qwen3:8b-q4_K_M --output artifacts/local-model
```

## 读到的数据如何核验

1. `browserops_demo.webdesk` 在回环地址启动单独的服务，按表单条件从新建的合成数据库生成分页 HTML。工单摘要与日期在打开详情后才进入页面。
2. `browserops_agent.webreader` 用 Playwright 按角色、可访问名称和列标题定位。只读当前显示的记录。它核对每页条件、总数、页码、数据日期和记录唯一性，最多访问每表 50 页。读不到完整范围就停止。
3. `ReadOnlyAgent` 从已读取记录生成答案。原有评分器核对最终行和执行前后业务快照。实验入口再从事件日志把每次读取与独立数据库快照比对，包括最后未入选的记录。以 `report.json` 中的联合状态为准。
4. `events.jsonl` 保存运行时事件，`browser-evidence.json` 保存页码、字段、编号和截图对应关系。失败时仍保留诊断材料，最终名单为空；通过核验的空结果以 verified 区分。运行目录中的 fixture 只用于本地复查。

## 能力边界

- 使用已确认的结构化目标，中文描述供展示。模型只能从已授权的读取或结束动作中选择。默认选择器不调用模型；`run.json` 的 model_calls 是运行时决策次数，真实模型调用另见 `report.json` 的 inference_calls。
- 控件定位、换页和中断重载均为程序逻辑。表头与翻页文案来自已知词表，当前实验不能证明任意网站自主规划。验证布局变化时应固定同一选择器。
- 该入口只对新建的本地合成工作区开放，无外部 URL 参数，不接入登录态或生产 Worker。R18 的服务入口和执行策略保持原有行为。页面实验不覆盖第三方站点、动态脚本或多租户部署。
