# BrowserOps

**能回查每条结果的 Web Agent** · 中文 CRM 查询与四店商品检索

[![Cloud CI](https://github.com/volcano-code/BrowserOps/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/volcano-code/BrowserOps/actions/workflows/ci.yml)
[现场演示](docs/DEMO.md) · [系统架构](docs/ARCHITECTURE.md) · [实验记录](docs/EXPERIMENTS.md) · [安装与运维](docs/OPERATIONS.md) · [验收范围](docs/ROUND44.md)

> 查找至少 14 天未联系、仍有高优先级未结工单的客户。

“高优先级”修饰客户还是工单？同一批合成数据里，按客户等级筛选得到 8 人，按工单等级筛选得到 4 人，只有 3 人重合。工作台先展示解析出的条件，用户确认后才读取网页。任务结束后，点击客户或工单编号就能回到相应的历史截图。

![合成 CRM 回放，依次定位客户和关联工单](docs/crm-replay.gif)

## 三条命令体验回放

在 Linux 上准备 Python 3.12 和 [uv](https://docs.astral.sh/uv/)。从仓库根目录运行以下命令。首次安装浏览器的系统依赖可能需要管理员权限。

```bash
uv sync --locked --dev
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync python -m browserops_agent.webdemo --output artifacts/first-read
```

用浏览器打开 `artifacts/first-read/replay.html`，选择 `CUST-0005` 和两条关联工单。下一次运行请换一个新目录。这个例子用固定条件驱动真实 Chromium，读取临时合成 CRM 的 13 个页面，检查 4 条结果，无需模型密钥。

希望从自然语言开始？本机 Ollama 已准备好 Qwen3 时，运行下面的命令，核对条件后输入“确认”。

```bash
uv run --no-sync python -m browserops_agent.webflow \
  '请列出至少 14 天未联系且仍有未结工单的客户，只计算高优先级工单。' \
  --layout semantic --ollama qwen3:8b-q4_K_M --output artifacts/first-query
```

## 两条执行路径

![从任务提交、浏览器执行到独立核验的双路径架构](docs/system-overview.svg)

|  | [中文 CRM 工作台](docs/ROUND24.md) | [四店采购实验](docs/ROUND39.md) |
|---|---|---|
| 输入 | 中文查询、补答、用户确认 | 英文需求，可附本地参考商品链接 |
| 执行 | 只读代理、隔离 Chromium、按需定位改名控件 | 本地 32B 规划与复核，跨店检索、向量重排和型号比对 |
| 恢复 | SQLite 租约、任务取消、过期重试与结果写入校验 | 独立队列与决策检查点，提交结果不明时暂停 |
| 验证 | 来源截图、全字段 SQL 比对、快照一致性 | 工作台回读测试表单，带答案的评测另算整题正确性 |

CRM 范围限定为五类只读目标。业务写入需要独立的人工审批。四店实验需从源码启动，只访问本机测试店铺，不下单。它不具备 CRM Worker 的同等隔离保证。逐页 ReAct 与多模态定位保留为单独实验。

## 评测结果怎么看

| 场景 | 测量结果 | 适用范围 |
|---|---|---|
| [中文请求到网页交付](docs/ROUND23.md) | Qwen3 8B 首次完成 22/24 道可执行查询 | 合成 CRM，确认由脚本模拟 |
| [原版 WebMall 与 WDC](docs/ROUND40.md) | 22 题中基线通过 15 题，扩展候选组通过 18 题 | 10 道四店题与 12 道同款题 |
| [跨目录同款识别](docs/ROUND43.md) | R42 → R43 通过 25/48 → 27/48，误交 25 → 19 件 | Abt–Buy 映射到四家本地模拟店，五组配对 |

R43 精确率从 63.2% 提高到 68.9%，召回率从 71.7% 降至 70.0%。固定均衡策略通过 30/48 题。样本不足以证明动态策略稳定领先，因此 R43 保留为可选实验。CI 验证软件行为与恢复流程，不提供真实模型质量分数。

## 阅读源码

- [任务队列](packages/browserops_demo/agent_queue.py) · [决策检查点](packages/browserops_agent/execution.py) · [购物执行入口](evals/miniwob/shop39.py)
- [实体对齐](packages/browserops_agent/entity42.py) · [任务级策略](packages/browserops_agent/strategy43.py) · [配对审计](evals/miniwob/audit43.py)
- [单机部署与恢复](deploy/README.md) · [权限与工作区](docs/ROUND6.md) · [隔离环境](docs/ROUND8.md) · [CI 指南](docs/CLOUD_DEVELOPMENT.md)

核心技术包括 Python 3.12、FastAPI、Pydantic、SQLite、Playwright、Chromium、Ollama、BGE-M3 和 Docker。浏览器执行使用 Playwright。[Browser Use](THIRD_PARTY_NOTICES.md) 保留为对照适配器。项目面向合成业务与受控实验，尚未验证生产负载或任意网站上的可靠性。
