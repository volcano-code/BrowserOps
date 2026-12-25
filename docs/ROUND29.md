# Round 29 · 浏览器视觉定位、复杂交互与长程泛化

2026-12-22 · 本机 Chromium 与 Ollama · BrowserOps 2.0 实验分支

**最可靠的改进是已见页面上的视觉定位，以及有明确顺序的清单操作。** 在 11 个首次纳入的 MiniWoB++ 模板上，R28 和 R29 都只完成了 4/22。新策略调用更多、动作更多，仍未解决陌生页面上的通用交互问题。当前实现保留在评测入口，未放开登录工作台的执行权限。

## 先读结果

满分要求正常终止、未截断、二值奖励和原始奖励均为 1。样本是任务与种子的组合。三组分别计分，所有策略每题上限均为 14 个决策位置，复用计划、被拦截和跳过的提议也消耗位置。首测使用 Qwen3 8B Q4_K_M，按需调用 Qwen2.5-VL 3B。

| 首测样本 | R28 最终版 | R29 首版 | 消融对照 | 配对结果 |
|---|---:|---:|---:|---|
| 历史视觉诊断，5 模板 × 3 种子 | 5/15 | **12/15** | R29 关闭视觉 0/15 | 新增 8，丢失 1，共同满分 4 |
| 首次纳入，11 模板 × 2 种子 | 4/22 | **4/22** | 未做 | 两组满分题完全相同 |
| 外部 TodoMVC 改编，8 条流程 | 0/8 | **1/8** | R29 只加工具与相关提示 0/8 | 新增批量勾选 1 条 |

[题单和组别](../evals/miniwob/panels29.py) 在正式推理前以 `1d6cdaf` 固定，首测执行代码为 `af266d7`。基线直接执行 R28 最终控制器，包含上一轮的数量触发修补。在相同环境重新跑基线。工具对照保留短期动作历史、状态反馈、同款动作和模型提示，关闭阶段规划与跨布局证据记忆。视觉消融一起移除了截图提示、像素测量和图内区域定位，因此无法单独估计视觉模型、裁剪或规则各自的贡献。

### 视觉能力提升在哪里

| 已见模板 | R28 | R29 | 证据 |
|---|---:|---:|---|
| click-color | 2/3 | 3/3 | 按可见控件内的颜色采样筛选候选 |
| click-shades | 0/3 | 2/3 | 在同色系候选中跟踪尚未选择的项 |
| click-shape | 0/3 | 2/3 | 在图形控件内部选择可见区域 |
| count-sides | 3/3 | 2/3 | 种子 2803 发生回退 |
| visual-addition | 0/3 | 3/3 | 基于等尺寸实色方块提取数量，回读输入后提交 |

[视觉模块](../evals/miniwob/vision29.py) 裁剪真实页面，最多放大 2.5 倍，标注可见控件，将模型答案同唯一可见标签对齐。一次任务最多发出两次视觉请求。保留原始截图、处理图、视觉回复和最终线索。颜色、计数包含确定性图像规则。12/15 衡量任务满分率，不能解释成通用坐标命中率或纯视觉模型准确率。

[动作协议](../evals/miniwob/actions29.py) 支持按键、双击、悬停、拖放、定点滚动与图形局部点击。模型只能选择当前允许的控件、按键或区域，宿主从当前帧重新计算位置。[控制器](../evals/miniwob/planner29.py) 每次最多计划三步，布局变化或目标失效后重规划。支持一个动作与实际完成对应任务是两个不同的验收条件。

### 陌生页面有什么问题

[MiniWoB++ 任务目录](https://miniwob.farama.org/environments/list/) 中选用 11 个新模板，种子 2901、2902。新题相对本项目既往模板划分，无法确认模型预训练是否接触过公开页面。正式运行前用其他种子验证过初始化。

| 类别 | 任务 | R28 与 R29 各自满分 |
|---|---|---:|
| 几何与定位 | circle-center、grid-coordinate、drag-box | 0/6 |
| 复杂交互 | use-spinner、sign-agreement、scroll-text、enter-date | 2/8 |
| 组合流程 | order-food、buy-ticket、email-inbox-reply、book-flight-nodelay | 2/8 |

两组仅在 use-spinner 和 buy-ticket 上满分。旧策略两次圆心任务拿到部分分，按严格标准均未完成。R29 在圆心任务中反复点击变化中的区域，拖拽虽已实际发出两次，仍没有完成任务。新题主模型调用 59 → 84，视觉调用 17 → 22，实际动作 52 → 89。视觉请求共 3 次失败，两次超出输出预算，一次返回无效。两组各有一次主模型输出超限，都保留为失败。

sign-agreement 的种子 2902，R29 读到页面后没有生成可执行动作，首个决策位置以前就退出。原日志保留目标和初始像素，缺首步文本。[独立重置](../evals/miniwob/reset29.py) 使用同版本浏览器与种子，确认截图、目标和基线页面文本一致，重新计算得到空动作集。审计显式标记这条重置，不向原日志补写内容。剔除这一对的敏感性检查仍为两组各 4/21。

## 外部长程与修复后测

[微软 Playwright Python 的 TodoMVC 端到端测试](https://github.com/microsoft/playwright-python/tree/8c29501ba6a16364189f8e0148eeef1e7aa443d8/examples/todomvc/mvctests) 提供场景和断言依据。[适配器](../evals/miniwob/todo29.py) 固定 5 份[演示站](https://demo.playwright.dev/todomvc/)资源及 5 份上游文件的 SHA-256。浏览器离线运行原站资源，宿主核对渲染内容、路由、勾选、编辑状态、持久化结果和关键步骤顺序。上游 8 个原始测试另行通过，只用于环境校验。

项目将测试转换成英文指令，并要求模型执行原本由测试夹具创建的 3 条待办事项。每条参考路径 7–10 个实际动作，其中 6 个录入动作相同。8 条改编流程来自同一个单页应用，不能当成 8 个独立网站、公开排行榜成绩或跨文档记忆证据。

R28 缺少回车提交能力。只增加工具的对照也未完成流程。R29 首版常将同名复选框与普通标签混淆，或将后续的编辑值提前填入添加框。针对这批已知问题，[顺序控制器](../evals/miniwob/sequence29.py) 将明确的英文批量录入和后续子句分开，避免把未来编辑内容传进当前子任务。每个动作来自模型回复，按角色过滤后检查录入值、勾选状态、新标签、编辑焦点与选中链接。完成与否由独立宿主决定。这条路径依赖明确的引号和顺序提示，不覆盖任意自然语言任务。

| 后测与复测 | R29 首版 | 顺序修复 | 解释 |
|---|---:|---:|---|
| Qwen3 8B，原 8 条改编 | 1/8 | **7/8** | 复用首测的 8 条对照，已用于调试 |
| Qwen3 8B，4 条新组合 | 0/4 | **3/4** | 新任务由独立编写者先行固定 |
| Qwen3 4B，原 8 条改编 | 0/8 | **7/8** | 临时追加的模型复测 |
| Qwen3 4B，相同 4 条组合 | 0/4 | **2/4** | 同题复测，不增加独立样本数 |

[新组合](../evals/miniwob/transfer29.py) 以 `6b47652` 固定，[后测协议](../evals/miniwob/followup29.py) 与修复代码分别为 `a2dd82a`、`0152341`。更换条目、数量、目标位置、操作顺序和检查点，参考路径分别为 8、12、9、12 步。4 个反例即使最终状态相同，也因过程错误被拒。新组合沿用同站点和指令开头，属于项目自编留出。8B 新流程完成了批量标记再清理、编辑后再筛选、跨视图返回后取消勾选，实际动作数分别为 12、9、13。4B 完成前两条。后测同时改变了上下文、步进和目标限制，不能把增益归给单一模块。

### 导航误选的独立检查

8B 原流程 todo-all 在要求切换到 Completed 时重复点击 Active。新组合 transfer-a 将 Visit Completed 错配成 Clear completed，清除了离线合成条目。transfer-d 曾误点 Active，随后恢复。三条轨迹都保留在后测里。

[导航范围检查](../evals/miniwob/view29.py) 将明确的视图切换限定到唯一同名链接，显式点击按钮仍可保留。扫描 8B 顺序策略 12 条记录，发现 3 次不符。用同款模型在原始决策页上各重新请求一次，3 次均返回目标链接。随后在独立浏览器中重放原动作前缀并执行新提议，3 次都切换到正确视图，持久化条目未变。这是局部修复验证。尚未将该限制接入完整循环并在新的整题上验收，未追加任何任务满分。

## 可复核范围

- 首测 113 条，8B 补测 16 条，4B 复测 24 条。共 153 条完整运行、49 个不同的任务与种子组合。独立重放的页面、动作结果和判分均一致。共派发 705 个浏览器动作，主模型请求 656 次、视觉请求 80 次。另行 3 次单步诊断及其前缀回放不计入总数。
- 主实验核对 113 个初始截图、76 个视觉输入和 43 个变换前截图的摘要。回放复用了已记录的模型提议，仅验证动作执行与判分可复现。模型重新采样可能给出不同结果。
- 正式跑分前有两次启动中止，未产生完整题目。一次双进程试跑遇到 3 次超时，整组作废。正式组均以单个工作进程从头运行，部分组时间重叠。模型权重、环境和代码摘要保存在每组日志中，未比较耗时。没有把预热、环境检查或作废记录计入结果。
- 本地 Ruff、Pyright 和 456 项相关回归测试通过。两个离线看板完成配对、筛选、放大、逐步查看和移动端宽度检查。未做登录工作台的新策略上线验收。

## 从源码复现

按照 [R25 环境步骤](ROUND25.md#从源码复现) 准备独立浏览器环境、固定版本 MiniWoB++、`work`、`py` 和 `PYTHONPATH`。在仓库根目录运行。要求 Ollama 中已安装 `qwen3:8b-q4_K_M`、`qwen2.5vl:3b`，可选复测使用 `qwen3:4b`。同一服务默认在本机 11434。若视觉权重在独立本机服务，另设 `BROWSEROPS_VISION_PORT`。实际运行使用了两个私有本机视觉服务，结束后已关闭。下载上游文件时需要网络，浏览器执行不依赖线上账号。

```bash
set -eu
dest=$(mktemp -d)
export BROWSEROPS_TODO_ROOT="$work/todomvc"
"$py" -m evals.miniwob.todo29 "$BROWSEROPS_TODO_ROOT"
run_arm() {
  local dir="$1" panel="$2" strategy="$3" model="$4"
  "$py" -m evals.miniwob.run29 --root "$work/miniwob" --output "$dir" \
    --panel "$panel" --strategy "$strategy" --model "$model" --workers 1
  "$py" -m evals.miniwob.replay29 "$dir" --root "$work/miniwob" \
    --output "$dir/replay.json" --workers 3
}
for panel in visual29 fresh29 external29; do
  case "$panel" in
    visual29) arms="long28 grounded29 novision29" ;;
    fresh29) arms="long28 grounded29" ;;
    external29) arms="long28 tools29 grounded29" ;;
  esac
  for arm in $arms; do
    run_arm "$dest/$panel/$arm" "$panel" "$arm" qwen3:8b-q4_K_M
  done
done
"$py" -m evals.miniwob.reset29 "$dest" --root "$work/miniwob"
"$py" -m evals.miniwob.audit29 "$dest" --output "$dest/audit.json" --csv "$dest/逐题配对.csv"
echo "$dest"
```

下列命令在同一 Shell 中追加后测，每次使用新的输出目录。默认在每组后测结束后自动回放。

```bash
for prefix in followup replication; do
  model=qwen3:8b-q4_K_M
  if test "$prefix" = replication; then
    model=qwen3:4b
    run_arm "$dest/replication/external29/grounded29" external29 grounded29 "$model"
  fi
  for spec in external29/sequence29 transfer29/grounded29 transfer29/sequence29; do
    "$py" -m evals.miniwob.followup29 --panel "${spec%/*}" --strategy "${spec#*/}" \
      --output "$dest/$prefix/$spec" --model "$model"
  done
done
"$py" -m evals.miniwob.view29 "$dest" --output "$dest/view29.json"
```

下一次验收应先补全拖放落点与滚动后的状态核验，将视图链接和改变数据的按钮分开，再用新的独立站点检验跨站迁移。当前证据支持继续在实验环境改进，不足以将新策略直接设为通用执行默认值。
