# BrowserOps

**面向客服工作台的中文只读 Agent**　Python 3.12 · FastAPI · Pydantic · Playwright · SQLite · Ollama

一句“高优先级”会改变最终的回访名单。在同一份合成 CRM 中，固定“至少 14 天未联系、还有未结工单”，要求**客户**优先级高得到 8 人，要求**工单**优先级高得到 4 人。两份名单只有 3 人重合。BrowserOps 在执行前分别展示这两个条件，用户确认后才会入队。

![在工作台核对客户级别、联系时间和工单筛选条件](docs/intent-preview-zh.png)

**端到端体验**　[从中文请求开始](docs/ROUND23.md)，确认范围后让 Chromium 读取客户和工单网页，独立 SQL 核验完整结果，再从每一行回到原始截图。可使用本机 Qwen3 或 Llama 3。

**网页演示**　把“客户编号”换成“客户代码”后，Agent 从当前表头中重新定位字段。遇到重复表头会停止。可离线回放每条结果的来源截图和模型选择。[运行演示与检查失败案例](docs/ROUND22.md)

[R22 语义定位与视觉对照](docs/ROUND22.md) · [R21 配对评测与消融](docs/ROUND21.md) · [R20 页面级 ReAct 与纠错对照](docs/ROUND20.md) · [R19 网页实操与离线回放](docs/ROUND19.md) · [多模型对照与工具约束](docs/ROUND18.md) · [中文演示与评测](docs/ROUND17.md) · [业务与运行时架构](docs/ARCHITECTURE.md) · [本地模型配置](docs/ROUND14-15.md) · [三方案复现](docs/ROUND16.md)

```mermaid
flowchart LR
    U["中文请求"] --> M["模型提议与字段校验"]
    M -->|信息不足| Q["一次补答"]
    Q --> M
    M -->|写入或超范围| S["停止并说明"]
    M -->|只读目标| P["用户核对条件"]
    P -->|确认| W["工作区队列"]
    W --> B["隔离 Chromium 与只读代理"]
    B --> V["结果与证据"]
    D[("合成业务库")] --> G["独立核验"]
    G --> V
```

BrowserOps is a single-host application for controlled, verifiable customer workflows.
It supports five typed queries over a synthetic CRM. An optional model translates
Chinese instructions into explicit filters. The operator can inspect the scope
before submitting the task. A separate grader compares full records with the
database snapshot. The evaluator also checks the original task intent.

The authenticated application supports separate human approval and execution of
follow-up proposals. Those write APIs are outside the read-only agent's tool set.
The default setup needs no model credentials. See the local demo below or the
[three-way study](docs/ROUND17.md) for task-level evidence and limitations.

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

## Quick start: an independently checked run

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

The fixture provider remains the default. Compatible queue tasks require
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
