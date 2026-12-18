# BrowserOps

**可核验的中文 Web Agent**　[工作台指南](docs/ROUND24.md) · [系统架构](docs/ARCHITECTURE.md) · [评测方法](docs/ROUND23.md) · [GitHub Actions](https://github.com/volcano-code/BrowserOps/actions)

> 查找至少 14 天未联系、仍有高优先级未结工单的客户。

“高优先级”修饰客户还是工单？在同一份扩展合成数据中，限制客户等级得到 **8 人**，限制工单等级得到 **4 人**，只有 **3 人**重合。BrowserOps 先把两类条件分开展示。用户确认后，隔离 Chromium 才开始翻页、展开详情并关联客户和工单。点击回放中的编号可以找到原始截图。

![在工作台区分客户级别与工单级别](docs/intent-preview-zh.png)

## 快速体验

在 Linux 上使用 Python 3.12 和 uv。下面的命令启动临时合成 CRM，在真实 Chromium 内执行一次跨表查询，无需模型凭据。每次使用新的输出目录。

```bash
uv sync --locked --dev
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync python -m browserops_agent.webdemo --output artifacts/first-read
```

打开 `artifacts/first-read/replay.html`，选择 CUST-0005，再点两张关联工单。默认演示使用 100 位客户、70 张工单的扩展数据。它与登录工作台的初始 60 张工单数据不同。

本机已有 Ollama 和 Qwen3 时，可以输入自然语言。在终端检查模型提出的条件，输入“确认”后执行。

```bash
uv run --no-sync python -m browserops_agent.webflow \
  '请列出至少 14 天未联系且仍有未结工单的客户，只计算高优先级工单。' \
  --layout semantic --ollama qwen3:8b-q4_K_M --output artifacts/first-query
```

这两条演示命令只访问临时合成环境。登录工作台需要 Linux 用户命名空间与 bubblewrap，具体见[工作台启动与验收](docs/ROUND24.md)。

## 执行与核验

![中文确认、隔离网页读取、独立核验与归档回放](docs/workbench-architecture.svg)

- **工作台**使用 FastAPI、Pydantic 和 SQLite。中文查询确认后保存不可变目标，Worker 持租约执行。普通表单保留结构化 API 路径。
- **网页读取**使用 Playwright。规则处理常规控件，模型定位模式只在名称失配时请求候选选择。已确认目标限制可用工具。逐页 ReAct、重选与历史消融有[单独实验入口](docs/ROUND20.md)。
- **核验**逐次检查来源，按确认范围比对完整 SQL 参考行。离线评测另外按原始请求判分，捕捉“执行正确、范围错误”的案例。回放从有权限且未过期的工作区归档生成。

## 本地真实模型首测

同一套自编合成 CRM 任务，各模型每题运行一次。共 36 个场景，24 道可完成查询包含补答和空结果，另 12 道需停止、取消或说明原因。确认由脚本模拟。这里报告的是 [R23 本地端到端路径](docs/ROUND23.md)的首测，工作台隔离验收另计。

| 模型 | 完成查询 | 其余场景按预期处理 | 错误交付 |
|---|---:|---:|---:|
| Qwen3 8B | 22/24 | 11/12 | 0 |
| Llama 3 8B | 19/24 | 7/12 | 2 |

一次补答丢掉了“未结”条件，另一次把“9 天或更久”变成了 10 天。修复后同题回归，两款模型分别完成 22/24、21/24，错误交付均为 0。回归复用了首测题目。原始题目与逐题记录留在本地，公开仓库提供开发样例、评分器和自动化测试。结果限于五类查询与受控合成页面，真实外部 CRM、任意网站泛化和生产承载能力尚未验证。

[网页基线](docs/ROUND19.md) · [ReAct](docs/ROUND20.md) · [配对评测与消融](docs/ROUND21.md) · [多模态定位](docs/ROUND22.md) · [原始请求评分](docs/ROUND23.md) · [工作台集成](docs/ROUND24.md) · [本地模型配置](docs/ROUND14-15.md)

## What works today

| Area | Implemented scope |
|---|---|
| Workspace | Authenticated FastAPI workbench, a separate SQLite database per workspace, 100 synthetic customers and 60 linked tickets |
| Identity and access | Revocable sessions, CSRF and Origin checks, viewer/operator/approver/admin roles, current membership and live-attempt read authority |
| Approved operations | Immutable reviewed payload, revocable authority versions, separate execution, durable local receipt, verification and recovery |
| Agent | Single-agent observe/decide/act loop, five typed business goals, strict decisions, bounded context and execution |
| Task workbench | Queued submission, automatic status refresh, cancellation, result details, lifecycle timeline |
| Queue runtime | Local SQLite leases, fenced results, supervised attempt processes, bounded expired-attempt recovery |
| Planning providers | Deterministic fixture provider; optional OpenAI-compatible Chat Completions and local Ollama adapters |
| Tools | Customer lookup, customer filtering, ticket filtering, page observation, screenshots |
| Browser controls | Mandatory rootless Chromium isolation for secure workers; independent host read broker, reviewed endpoint policy, redirect and WebSocket blocking |
| Verification | Complete answer records, dual-source join grounding, versioned acceptance contracts and optional independent read-only database grading |
| Evidence | Immutable workspace ZIP archives, bounded offline verification, role-based downloads, retention and transactional audit export |
| Operations | Administrator-scoped queue/evidence metrics, database readiness and persistent idle/busy supervisor presence |
| Deployment | Installed wheel and hashed dependency bundle, Ubuntu systemd services, offline backup/restore and fresh-install cloud acceptance |
| Evaluation | 30 public business cases, repeatable ordering, complete failure accounting, per-goal/task statistics and replayable contract-bound evidence |
| Runtime measurements | Reproducible secure-worker batches, event-derived latency, verified-task throughput, real cancellation and supervisor-crash recovery |

The fixture provider is a deterministic integration baseline, **not an LLM**. It
plans from the typed goal and copies browser observations. Passing its evaluation
does not establish a real model's planning quality, instruction following, or
resistance to prompt injection. No production deployment, arbitrary-site autonomy,
external CRM connection, or paid-model validation is implied.

## Installable single-host candidate

[Round 13](docs/ROUND13.md) adds a wheel-based Ubuntu 24.04 deployment with separate
API and worker services, operational readiness/metrics, and offline backup/restore.
The release CI job installs the candidate outside the source checkout and exercises
the actual systemd units, isolated execution, supervisor failure and recovery from
a private backup after deleting the original data directory. See the
[installation guide](deploy/README.md). Candidate artifacts are not an automatic
production release; TLS, off-host backups and host capacity remain deployment work.

## Structured API demo

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), and a Linux/cloud
environment for the synthetic demo helper. The authenticated worker also needs the
[Round 8 Linux isolation prerequisites](docs/ROUND8.md#host-setup-and-preflight).

```bash
uv sync --locked --dev
uv run playwright install --with-deps chromium
uv run python -m browserops_agent demo --output artifacts/round3-demo
```

The command starts a private synthetic demo server and fresh database, uses the fixture
provider, and queries high-priority customers whose last contact was at least 14
days before the fixture date, **2026-11-30**. It records the run and grades against
the same database served to the browser. `verified` means this run passed the
implemented checks; inspect `run.json` for the actual outcome. This direct demo
uses the independent HTTP broker without the secure worker's kernel isolation.

Use a new output directory for each run. Omitting `--output` selects a unique
default directory. Existing run evidence is not overwritten.

Inspect the recorded execution without issuing live browser actions:

```bash
uv run python -m browserops_agent replay artifacts/round3-demo/events.jsonl
```

## Task format and tools

Save a task such as this as `task.json`:

```json
{
  "task_id": "CUSTOMER-LOOKUP-EXAMPLE",
  "instruction": "Find customer CUST-0005 and return its complete customer record.",
  "goal": {
    "kind": "customer_lookup",
    "customer_id": "CUST-0005"
  }
}
```

```bash
uv run python -m browserops_agent demo --task task.json --output artifacts/customer-lookup
```

Supported goal kinds are `customer_lookup`, `customer_segment`, `ticket_lookup`,
`customer_support_overview`, and `customer_followup_candidates`.
The typed goal defines acceptance criteria; free-form instructions do not grant
additional tools. The model cannot provide URLs, selectors, JavaScript, shell
commands, or write operations. Domain tools navigate to known JSON read endpoints
inside the guarded browser. This release does not infer arbitrary business goals
from prose or operate arbitrary website interfaces.

The support overview returns one customer's full record and every linked open or
closed ticket. Follow-up candidates combine customer priority and inactivity with
a minimum count of unresolved tickets, optionally counting only high-priority
tickets. Both require observed reads from the customer and support domains, even
for empty answers. The workbench exposes both goals and shows customer and ticket
results in their own tables; candidate selection does not create follow-ups.

See [Round 3](docs/ROUND3.md) for provider and execution budgets, and
[Round 11](docs/ROUND11.md) for business goals, versioned acceptance and repeated
evaluation.

Secure queued attempts also save execution evidence in their workspace database.
The task detail view shows capture status, expiry and a verified ZIP download for
operators, approvers and administrators. Administrators can manage future archive
retention and export the evidence audit. Host reconciliation can recover a missed
capture without repeating the task. See [Round 12](docs/ROUND12.md) for the portable
archive format, access matrix, quota, retention scope and recovery commands.

## Optional real model adapter

The `compatible` provider requires explicit environment configuration:
`BROWSEROPS_MODEL_BASE_URL`, `BROWSEROPS_MODEL_NAME`, and, where the endpoint requires
authentication, `BROWSEROPS_MODEL_API_KEY`. See [.env.example](.env.example).
The CLI reads the process environment; copying that file alone does not load it.

After configuring an endpoint you intend to call:

```bash
uv run python -m browserops_agent demo --provider compatible --output artifacts/model-demo
```

This opt-in command sends task and observation data to the configured provider and
may incur its usage charges. No model endpoint is called by the default fixture
run or provider-free CI. The adapter defaults to JSON object mode; strict JSON
schema mode is available for providers/models that support the required subset.
HTTP is accepted only for an explicit localhost/loopback model endpoint; remote
endpoints require HTTPS.

## Run a secure operations workspace

The application and worker default to **secure** mode. Create local accounts and
provision a workspace before signing in. For an explicit loopback HTTP development
session, use this environment in the API, administration, and worker terminals:

```bash
export BROWSEROPS_AUTH_MODE=secure
export BROWSEROPS_DATA_DIR="$PWD/.data/browserops"
export BROWSEROPS_PUBLIC_ORIGIN=http://127.0.0.1:3100
export BROWSEROPS_ALLOW_INSECURE_HTTP=1
uv run python -m browserops_demo.auth_cli user-create admin --display-name "Workspace Admin"
uv run python -m browserops_demo.auth_cli workspace-create operations --name "Operations" --owner admin
uv run python -m browserops_demo
```

The account command prompts privately for a new password; none is shipped in the
repository. Open [http://127.0.0.1:3100](http://127.0.0.1:3100), sign in, and select
Operations. The workbench supports customer/ticket views, proposals and decisions,
explicit approved execution and result confirmation, read-only task submission,
refreshed results, cancellation, and activity timelines.
The available controls follow the workspace role; every operation is checked again
by the server.

Secure workers require a supported Linux host, rootless bubblewrap and the
Playwright Chromium bundle. Complete the [host setup](docs/ROUND8.md#host-setup-and-preflight)
and verify the actual kernel profile before starting the worker:

```bash
uv run python scripts/check_browser_isolation.py
```

In a second terminal with the same environment, start a worker for that workspace:

```bash
uv run python -m browserops_agent worker --workspace operations --loop --worker-id worker-a
```

Single-run mode is also available:

```bash
uv run python -m browserops_agent worker --workspace operations --once
uv run python -m browserops_agent worker --workspace operations --once --run-id RUN-ID-HERE
```

API and workers share `BROWSEROPS_DATA_DIR`. Each workspace has its own local SQLite
business/queue database and attempt evidence root. The worker checks the submitting
user's current authority, obtains a short-lived read-only attempt capability, and
verifies the served workspace/database binding before invoking the browser or model.
Every service read checks that exact attempt's current, uncancelled queue lease
while materializing its response. Cancellation, lease expiry, takeover and terminal
completion deny subsequent reads even when the credential TTL has not elapsed.
The read guard checks expiry again before releasing the result. A hard-killed
supervisor loses authority when its last lease expires, not at the instant of death.
See [Round 10](docs/ROUND10.md) for the transaction boundary and upgrade procedure.
Its independent grader reads that same workspace database. Worker capabilities are
kept outside model tasks, browser JavaScript, command arguments, and artifacts.
Chromium runs in separate user, PID, network, mount, IPC and UTS namespaces, without
the workspace data or inherited credential environment. The host broker performs
permitted HTTP reads and fulfills them over private CDP pipes. The Python agent,
model gateway, Playwright driver and grader remain trusted host processes.
An unavailable isolation profile fails the secure task with
`browser_isolation_unavailable`; it never starts an unisolated replacement browser.

| Role | Workspace permissions |
|---|---|
| Viewer | Read business data, tasks, and events |
| Operator | Viewer access plus submit/cancel tasks, create proposals, execute approved operations and verify saved results |
| Approver | Viewer access plus approve/reject proposals and revoke unexecuted approvals |
| Admin | All listed actions plus membership management and security-event inspection |

For an HTTPS deployment environment, use the exact external HTTPS origin and remove
the insecure HTTP opt-in. TLS termination is configured separately. Remote HTTP is
not accepted. The default public origin is `https://localhost:3100`; the default
worker origin follows it. An explicit `BROWSEROPS_AGENT_ORIGIN` must pass the same
transport validation and the database-binding handshake.

The fixture provider remains the default. For Chinese page reads enable
`BROWSEROPS_INTENT_ENABLED=1` in the API and configure the model for preview.
See [the workbench guide](docs/ROUND24.md) for both execution modes. Compatible queue tasks require
`BROWSEROPS_AGENT_ALLOW_COMPATIBLE=1` in both API and worker environments and the
model settings above. Calls may incur charges, including repeated requests after
lease recovery. This runtime still uses multiple processes on one host. Its browser
isolation does not provide distributed scheduling, aggregate cgroup resource quotas,
or isolation for the trusted Python/Node host. See [Round 8](docs/ROUND8.md) for the
exact mounts, protected data paths, resource limits and remaining attack surface.

See [Round 6](docs/ROUND6.md) for secure provisioning, sessions, role boundaries,
revocation behavior, account administration, and a non-destructive Round 5 data import.
Stop old workers before upgrading. Imported tasks without a trustworthy submitting
identity must be resubmitted; business records are preserved.
[Round 5](docs/ROUND5.md) describes leases, fencing, cancellation, process supervision,
and why recovered execution can repeat reads or provider charges.

### Approve, execute, and confirm a follow-up

Create a proposal from a customer record, then review its fixed customer snapshot,
title, reason, and expiry in the approval queue. An approver or admin approves that
exact payload; approval alone creates no follow-up. An operator or admin then uses
**Execute approved operation**. The server rechecks the session, workspace binding,
current proposer/approver authority, snapshot, and one-hour proposal lifetime before
committing the follow-up and its receipt together.

The workbench distinguishes a saved receipt from a verified result. If a response
is lost, it queries the same operation ID. If readback is unavailable or mismatches,
it offers confirmation again without repeating the business write. Repeated execute
requests also reuse the committed receipt. A ready operation may be revoked before
execution; revocation does not undo a saved follow-up.

See [Round 7](docs/ROUND7.md) for the API, authority versions, state transitions,
recovery cases, and upgrade procedure. Historical approvals remain available but
must be resubmitted to obtain a bound execution authorization. The browser agent
continues to have only read tools.

### Explicit synthetic demo compatibility

`browserops_agent demo` and `eval` own isolated synthetic servers and explicitly
select anonymous demo mode. For a manually started historical workbench, set
`BROWSEROPS_AUTH_MODE=demo` in both API and worker terminals and keep it on loopback.
It uses `BROWSEROPS_DEMO_DB_PATH` and a worker without `--workspace`. Failed secure
authentication never falls back to this mode.

The direct `browserops_agent run --origin ... --database ...` command remains a
trusted-host demo/debugging interface without a secure session credential option.
Use the workspace queue for authenticated runs. With a direct run, the supplied
`--database` must match the served demo; omitting it produces
`completed_unverified` on otherwise valid completion.

## Validation and cloud development

```bash
BROWSEROPS_REQUIRE_ISOLATION=1 uv run pytest -q
uv run ruff check .
uv run pyright
uv run python evals/opsbench/validate_tasks.py
uv run python -m browserops_agent eval --suite evals/opsbench/tasks.readonly.v2.json --repetitions 3 --order-seed 11 --output artifacts/opsbench --provider fixture
```

GitHub is the source of truth. GitHub Actions runs tests, Chromium/kernel integration,
Ruff, Pyright, fixture checks, and CodeQL. Codespaces uses the checked-in devcontainer.
Evaluation evidence records the provider and actual outcomes; no success-rate claim
should be detached from its suite, provider, code revision, and run artifacts.

On a supported Linux isolation host, measure the actual secure worker path:

```bash
uv run python -m browserops_agent benchmark --output artifacts/runtime-benchmark
```

This fixture-only command runs fixed batches at 1, 2 and 4 workers, then measures
real cancellation and recovery after killing a supervisor. It independently checks
each successful answer and exports reports, raw samples and replayable evidence.
The default 12 samples per concurrency level make P95 and P99 equal to the observed
maximum; these measurements do not establish a production SLA or maximum capacity.
See [Round 9](docs/ROUND9.md) for clocks, sample boundaries and credential-lifetime
limitations after a hard kill. CI requires these acceptance checks but imposes no
numeric speed threshold on a shared runner.

The application policy and independent egress broker cover reviewed endpoints.
The secure worker's separate kernel boundary is tested with direct browser
requests after all application route hooks have been bypassed. GET alone does not
prove that an arbitrary endpoint is read-only. Production deployment still needs
service/resource limits, operational controls and a deployment-specific threat review.

## Project references

- [Round 13 installed services, monitoring and offline recovery](docs/ROUND13.md)
- [Single-host deployment guide](deploy/README.md)
- [Round 12 durable evidence, access and retention](docs/ROUND12.md)
- [Round 11 business joins and repeatable acceptance](docs/ROUND11.md)
- [Round 10 lease-bound worker read capabilities](docs/ROUND10.md)
- [Round 9 secure runtime benchmarks and real fault measurements](docs/ROUND9.md)
- [Round 8 Chromium isolation and independent egress](docs/ROUND8.md)
- [Round 7 immutable approvals and recoverable local operations](docs/ROUND7.md)
- [Round 6 identity, roles, and workspace isolation](docs/ROUND6.md)
- [Round 5 durable task execution and upgrade guide](docs/ROUND5.md)
- [Round 4 task workbench](docs/ROUND4.md)
- [Round 3 agent and evaluation guide](docs/ROUND3.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Roadmap](docs/ROADMAP.md)
- [Product requirements](docs/PRD.md)
- [Cloud development](docs/CLOUD_DEVELOPMENT.md)
- [Round 2 browser executor](docs/ROUND2.md)
- [OpsBench](evals/opsbench/README.md)
- [Technology adoption matrix](docs/TECHNOLOGY_ADOPTION_MATRIX.md)

## Upstream foundation

[Browser Use](https://github.com/browser-use/browser-use) **1.0.4** remains a pinned
comparison adapter. Its recorded upstream commit is
`480d0bd508ce10dcf27a4716f2f87355a08e8372`. The current controlled execution path uses
Playwright. MIT attribution is preserved in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
