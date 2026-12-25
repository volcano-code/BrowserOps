# BrowserOps · R44 结项范围

2026 年 12 月 25 日

这个版本收拢 R25 至 R43.1 的源码、合成开发用例、测试和实验结论。项目按单机研究与工程演示验收。没有上线真实业务，没有发布安装包版本。入口为[两分钟演示](DEMO.md)、[系统结构](ARCHITECTURE.md)和[实验记录](EXPERIMENTS.md)。

## 交付边界

| 场景 | 能检查什么 | 仍需哪些条件 |
|---|---|---|
| 固定 CRM 查询 | Chromium 翻页、来源定位、SQL 结果比对 | Python 3.12、Playwright、Linux |
| 登录工作台 | 中文确认、隔离读取、持久队列、权限、回放 | [Linux 隔离环境和模型配置](ROUND24.md) |
| 四店购物 | 参考商品、候选复核、本地提交、恢复与回执 | [WebMall](../scripts/webmall32/README.md)、本地 Ollama、32B 与 BGE-M3 |
| 模型评测 | 基线、消融、标注判分和回放一致性 | 需要对应目录、版本和锁定题目，详见各轮说明 |

R43 在 48 道主实验和 12 道追加题上记录 115 次有效本地 32B 决策，276 条执行轨迹分别经过浏览器复跑。配对实验共享相同的上游模型证据。R43.1 在追加组中挽回一件正确商品，同时多交三件误配，仍只用于研究。独立评测题、逐项答案及完整历史运行记录保留在本地。公开仓库可运行合成样例和自动化测试，不能仅凭代码精确复现所有历史分数。

## 验收命令

按 [环境要求](ROUND8.md#host-setup-and-preflight) 配置后运行。CI 将隔离预检、浏览器集成、工作台脚本语法、OpsBench 日志回放、运行时基准、安装及恢复分别验证。实际结论以相应提交的 [GitHub Actions](https://github.com/volcano-code/BrowserOps/actions) 为准。

```bash
uv sync --locked --dev
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync python scripts/check_browser_isolation.py
BROWSEROPS_REQUIRE_ISOLATION=1 uv run --no-sync pytest -q tests scripts/webmall32/test_local.py
uv run --no-sync ruff check .
uv run --no-sync pyright
node --check packages/browserops_demo/static/app.js
node --check packages/browserops_demo/static/market.js
```

没有外部样例时，相关测试会明确跳过。按 [TodoMVC](ROUND29.md) 和 [WebMall](ROUND31.md) 的版本要求准备本地目录，设置 `BROWSEROPS_TODO_ROOT` 和 `BROWSEROPS_WEBMALL_ROOT` 后重跑。同一轮 CI 不下载大模型或调用付费接口。手工运行的评测与 CI 结果分开保留。

## 维护与回退

- 默认启动原有 CRM。需要四店实验时单独启动源码入口，默认仍为 R39，R43 可手动选择。
- 若要停用购物实验，先核对提交状态并停止实验进程，再切回普通工作台。不要删除队列文件来重试提交。
- 现有工作区升级前按[单机部署说明](../deploy/README.md)备份并验证恢复。代码回滚与数据库恢复需要匹配版本。
- 未验证生产负载、开放互联网泛化或自动下单。后续研究建议使用新目录，重点检查多商品误删和错误放行。
