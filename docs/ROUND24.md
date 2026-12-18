# BrowserOps R24 · 登录工作台与网页回放

## 使用哪条路径

| 入口 | 业务数据来源 | 模型参与 | 证据 |
|---|---|---|---|
| 工作台中文确认，固定流程 | 工作区客户与工单 HTML 表格 | 意图解析、可选的一次补答 | 工作区 ZIP，核验通过后可下载 HTML 回放 |
| 工作台中文确认，模型定位 | 同一工作区的改名布局 | 解析及陌生控件选择 | 另存定位事件与使用量 |
| 工作台普通表单 | 工作区结构化 API | 固定或配置的模型策略 | 原有工作区 ZIP |
| 本地 webflow | 新建的临时合成 CRM | 本地 Ollama 解析及按需定位 | 本地 HTML 回放与日志 |

登录工作台的两条执行路径均使用隔离 Chromium 与宿主只读代理。网页路径的业务工具顺序由程序确定。模型定位模式提供改名布局，供验证候选匹配。逐页 ReAct 和多模态对照仍是独立实验。默认工作区包含 100 位合成客户和 60 张工单。[演示数据](ROUND19.md)与[端到端评测数据](ROUND23.md)各自独立。

![工作台数据流与校验边界](workbench-architecture.svg)

## 从源码启动

以下步骤适用于受支持的 Linux 单机开发环境。先按 [R8](ROUND8.md#host-setup-and-preflight) 完成隔离依赖与系统配置。使用 Python 3.12、uv、已运行的本机 Ollama 和已安装的示例模型。请仅输入合成数据。

```bash
uv sync --locked --dev
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync python scripts/check_browser_isolation.py
```

API 和 Worker 两个终端均在仓库根目录设置以下变量。只在回环开发时使用这里的 HTTP 选项。需要使用模型定位才开启最后一个开关。

```bash
export BROWSEROPS_AUTH_MODE=secure
export BROWSEROPS_DATA_DIR="$PWD/.data/browserops"
export BROWSEROPS_PUBLIC_ORIGIN=http://127.0.0.1:3100
export BROWSEROPS_ALLOW_INSECURE_HTTP=1
export BROWSEROPS_INTENT_ENABLED=1
unset BROWSEROPS_MODEL_API_KEY
export BROWSEROPS_MODEL_PROTOCOL=ollama
export BROWSEROPS_MODEL_BASE_URL=http://127.0.0.1:11434
export BROWSEROPS_MODEL_NAME='qwen3:8b-q4_K_M'
export BROWSEROPS_MODEL_RESPONSE_FORMAT=json_object
export BROWSEROPS_AGENT_ALLOW_COMPATIBLE=1
```

首次使用时在 API 终端创建账号与工作区。密码由命令行交互读取。已有工作区可以直接启动，按实际名称修改 Worker 参数。

```bash
uv run --no-sync python -m browserops_demo.auth_cli user-create admin --display-name "Workspace Admin"
uv run --no-sync python -m browserops_demo.auth_cli workspace-create operations --name "Operations" --owner admin
uv run --no-sync python -m browserops_demo
```

在 Worker 终端启动常驻进程。

```bash
uv run --no-sync python -m browserops_agent worker --workspace operations --loop --worker-id worker-a
```

1. 打开 [本机工作台](http://127.0.0.1:3100)，登录并进入 Agent tasks。
2. 输入“请打开 CUST-0005 的客户档案”。预览时检查对象和编号。也可以输入“请查他的未结工单”，被追问后补充编号，并检查状态是否仍为未结。模型可能误解输入。条件不对时点“重新输入”。
3. 确认后在任务详情中核对执行状态、记录数量和来源次数。任务成功且归档就绪时，拥有证据读取权限的用户可以下载网页回放。打开本地 HTML，选择编号定位原页。ZIP 用于保留归档和独立校验。
4. 关闭预览、拒绝、未解决的歧义和解析失败不会自动提交。安全 Worker 无法启动隔离环境时会报错。内核预检不含浏览器实际启动，应另外跑验收测试。

## 执行与升级

服务端决定队列字段 `read_path`。请求不能在确认时替换工作区、目标或执行路径。队列版本升至 4，既有记录默认为 `api`。重用同一个幂等键不能更换路径。升级前应停止旧进程，按[部署说明](../deploy/README.md)离线备份。恢复旧版数据后，应用首次打开工作区时迁移。旧程序不应打开升级后的库。

页面服务在有效租约和工作区权限下渲染当前数据。浏览器只允许读取指定布局的客户表、工单表及样式表。凭据由宿主代理持有。截图只记录合成业务页。结果由运行时评分器、逐次工具观察核对、只读 SQL 全字段比对和快照一致性检查共同把关。若独立检查异常，Worker 不提交成功结果。

回放入口沿用证据下载权限、有效期和审计。服务器核对已封存归档后，用安装包内的可信模板嵌入历史截图与结果。浏览器再核对下载内容摘要。回放不会访问实时 CRM。已下载文件仍需妥善保管，归档过期不会删除用户的本地副本。旧 API 任务没有网页回放。

## 验收

```bash
uv run --no-sync pytest -q tests/test_workbench_pages.py tests/test_intent_end_to_end.py
uv run --no-sync pytest -q tests/test_agent_leases.py tests/test_service_read_authority.py tests/test_evidence_archive.py
uv run --no-sync ruff check .
uv run --no-sync pyright
node --check packages/browserops_demo/static/app.js
```

安全测试通过真实 Linux 隔离环境、真实浏览器、临时账号与工作区运行。CI 用录制的意图提议和本机协议桩，不提供模型质量分数。真实模型实验见 [R23](ROUND23.md)。项目范围限于单机合成 CRM 的五类只读目标。审批写入由独立人工流程处理。没有连接生产客户数据或承诺任意网站成功率。
