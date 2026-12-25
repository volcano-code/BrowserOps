# Round 25 · 公开网页任务上的双模型基线

[MiniWoB++](https://miniwob.farama.org/) 在微型网页里生成任务并给出奖励。本轮使用 [BrowserGym 移植版](https://pypi.org/project/browsergym-miniwob/0.14.3/) 和它指定的 [7fd85d7](https://github.com/Farama-Foundation/miniwob-plusplus/tree/7fd85d71a4b60325c6585396ec4f48377d049838)。评测对象是复用 BrowserOps 模型网关与执行日志的新文本策略。适配器仅随源码提供。它与 R24 登录工作台分开运行，未增加工作台操作权限。

## 2026-12-21 本地对照

两份完整日志的协议摘要、100 个任务及种子、英文目标与首次输入页面逐对相同。去重后有 69 条目标文字和 93 组不同的「目标 + 初始页面文本」。两组一共执行了 200 个实例，调用本地模型 627 次，派发浏览器动作 594 次。

| 本机模型 | 满分 | BrowserGym 判正 | 模型调用 | 派发动作 | 输入 / 输出 Token | 耗时中位数 / P95 |
|---|---:|---:|---:|---:|---:|---:|
| Qwen3 8B Q4_K_M | **51/100** | 54/100 | 245 | 230 | 81,881 / 3,685 | 3.92 / 8.53 秒 |
| Llama 3 8B Q4_0 | **24/100** | 24/100 | 382 | 364 | 125,298 / 5,759 | 7.19 / 11.56 秒 |

| 满分数 | 定位 | 输入 | 阅读与推理 | 多步交互 |
|---|---:|---:|---:|---:|
| Qwen3 | 22/25 | 8/25 | 7/25 | 14/25 |
| Llama 3 | 13/25 | 8/25 | 0/25 | 3/25 |

22 组共同满分，29 组只有 Qwen3 满分，2 组只有 Llama 3 满分，47 组均未满分。Qwen3 多出的三次二值判正来自 find-greatest 的两次 0.1 和 click-checkboxes 的一次 1/3 分。两款模型都只在最基础的 enter-text 与 enter-text-2 上拿到输入组的分数。

**无模型复核**。对两组共 200 条轨迹重开 Chromium，在相同种子下用已验证的动作重新执行。200/200 条的目标、各步页面文本、动作错误标记、终止状态、二值判分与原始奖励与记录一致。这包含失败轨迹。重放次数不计入新任务或新推理。

### 失败分析

- **页面字段与值混淆**。read-table，种子 2511，目标为 Language 的值。Qwen3 把字段名 Language 填入并提交。Llama 3 首次填对 Arabic，又在 Arabic 和 English 间来回改写，最终耗尽预算。
- **重复与缺少进度判断**。Qwen3 有 12 次重复停止和 3 次耗尽预算，Llama 3 分别为 18 和 43 次。预算内增加动作后状态校验、检测交替循环，比单纯增加步数更值得优先验证。
- **动作覆盖与环境限制**。form-sequence 需要调节滑块，当前策略缺少相应动作。search-engine 中，Qwen3 在种子 2511、2512、2513、2515 终止且原始奖励缺失。单独重放这四条轨迹时，移植版均以 invalid url, terminating task 结束，保留其零分。两个模板均未从主结果中删除。
- **后续验证**。保留本轮协议和日志作为回归基线。新策略可用这批轨迹做诊断，另留未调试过的外部模板与种子评估迁移，分开报告。若增加键盘与滑块动作，应和原动作集单独对照。

版本记录为 Python 3.12.15、BrowserGym 0.14.3、Gymnasium 1.4.0、任务 Chromium 159.0.8154.6、Ollama 0.13.4。模型摘要前缀分别为 500a1f067a9f、365c0bd3c000。两组先后执行，共享机器有其他负载，Llama 3 运行时有部分 Qwen3 浏览器重放并行。耗时仅作诊断。完整配置和协议摘要在每份日志首行。

## 设计

- 固定 [20 个模板](../evals/miniwob/run.py) × 5 个种子（2511–2515），包含控件定位、输入、阅读与推理、多步交互四组，每组 25 个实例。每个模型每个实例只跑一次。两道冒烟题与正式模板分离。前期试跑用于修复输入回读、去除本地链接地址、改进通用提示和补记原始奖励，使用不同种子。正式评测包含已调试过的模板，不能排除模型预训练接触过公开题。
- 模型每步读取英文目标、最多 3,200 个字符的无障碍树和本轮动作历史。去除标题、URL 属性和空布局行。无障碍树可能包含视觉上折叠的文本。模型不接收任务 ID、种子、验证器状态、答案或分数。两个模型共享同一份 [提示与动作契约](../evals/miniwob/policy.py)，每个实例最多 6 次调用，温度 0，上下文 4,096，每步最多生成 96 个 Token。
- 每次只允许一个 click、focus、fill 或 select_option。目标 ID 必须来自当前观察。第二次格式错误、连续第三次重复同一已执行且无动作异常的命令、无可操作目标或达到预算时停下。浏览器只操作本地固定网页，任务上下文设置 offline，slow_mo 设为 0，保留 0.5 秒观察等待。没有拖拽或坐标动作，含滑块的 form-sequence 也保留在分母中。
- **主指标为满分率**，要求正常终止、未截断、BrowserGym 判正且原始奖励等于 1。另报 [BrowserGym 二值判分](https://github.com/ServiceNow/BrowserGym/blob/0a785fbed075224ae81ca9c1fe924f66050696fe/browsergym/miniwob/src/browsergym/miniwob/base.py#L161-L177)。移植版把正数奖励都映射为 1，[多选题](https://github.com/Farama-Foundation/miniwob-plusplus/blob/7fd85d71a4b60325c6585396ec4f48377d049838/miniwob/html/miniwob/click-checkboxes.html#L49-L58)能给部分分，[比较数字](https://github.com/Farama-Foundation/miniwob-plusplus/blob/7fd85d71a4b60325c6585396ec4f48377d049838/miniwob/html/miniwob/find-greatest.html#L76-L79)选错也可能给 0.1。未结束、无原始满分、无效动作或网关失败都不算满分。
- 同一模板内的种子相互关联。部分实例可能呈现相同的文字和目标。结果仅反映固定子集、动作和预算。它不能用于声明全量榜单名次、任意网站成功率或 R24 中文 CRM 工作台的完成率。

## 从源码复现

Linux、Python 3.12、uv、已运行的本机 Ollama 和已下载的模型。主项目使用 Playwright 1.65.2，BrowserGym 0.14.3 需要 1.44.0。将两套 Python 依赖和浏览器缓存隔开。以下命令从仓库根目录执行，写入新的工作目录。

```bash
uv sync --locked --dev
work=$(mktemp -d)
echo "$work"
git init -q "$work/miniwob"
git -C "$work/miniwob" fetch --depth=1 https://github.com/Farama-Foundation/miniwob-plusplus.git 7fd85d71a4b60325c6585396ec4f48377d049838
git -C "$work/miniwob" checkout --detach FETCH_HEAD

uv venv --python 3.12.15 "$work/env"
py="$work/env/bin/python"
uv pip sync --python "$py" evals/miniwob/requirements.txt
PLAYWRIGHT_BROWSERS_PATH="$work/current" .venv/bin/python -m playwright install --only-shell chromium
export BROWSEROPS_CHROMIUM_EXECUTABLE="$(find "$work/current" -type f -name chrome-headless-shell -print -quit)"
test -x "$BROWSEROPS_CHROMIUM_EXECUTABLE"
export PLAYWRIGHT_BROWSERS_PATH="$work/legacy"
"$py" -m playwright install chromium
export PYTHONPATH="$PWD/packages:$PWD"
ollama list
"$py" -m evals.miniwob.run --root "$work/miniwob" --model qwen3:8b-q4_K_M --smoke --output "$work/smoke"
```

BrowserGym 内部聊天窗口仍在独立缓存中使用旧版浏览器。正式任务使用主项目 Chromium，可执行文件由环境变量指定。旧版浏览器在本机有填写后文本为空的现象，启动检查会先向独立输入框写入并回读文本。缺失模型、页面目录摘要不匹配或回读失败时应先检查配置。不要把失败的预检当成模型答错。测试后请关闭此终端或恢复环境变量，再运行主项目测试。

```bash
"$py" -m evals.miniwob.run --root "$work/miniwob" --model qwen3:8b-q4_K_M --output "$work/qwen"
"$py" -m evals.miniwob.run --root "$work/miniwob" --model llama3:8b --output "$work/llama"
"$py" -m evals.miniwob.report "$work/qwen" "$work/llama" --output "$work/summary.json"
for arm in qwen llama; do
  "$py" -m evals.miniwob.replay "$work/$arm" --root "$work/miniwob" --output "$work/$arm-replay.json"
done
```

- 新日志保存每一步的页面文本、回复、命令、异常标记和 Token 数。只用于公开合成任务。日志哈希链检查完整性，不提供外部签名。
- 离线统计仅需主项目 Python 环境和两份日志。评分器检查哈希链、协议摘要、题目顺序、逐题目标与初始输入页面、重复及缺漏。steps 是模型请求数，executed_actions 是实际派发的命令数。耗时从环境重置前计至最后一步返回，包含模型排队和页面等待，不含进程池启动和环境关闭。默认 4 个进程，延迟受同机负载影响。
- 回放无需模型，按相同种子重开页面，从原始模型回复重新验证并构建动作，再由环境判分。matching_verdicts 比较目标、终止标记和两种奖励，exact_matches 额外比较记录的页面文本与动作错误。回放检验执行可重复性，不能代表模型重新推理时的稳定性。
