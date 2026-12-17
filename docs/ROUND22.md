# R22 · 改名控件的语义定位与多模态对照

在合成 CRM 中，工单表可能把“客户编号”换成“客户代码”，把详情入口改成“展开此页明细”。R20 的模型只能从执行器已识别的动作中规划。入口没被识别时，多规划一步也不能把它找回来。R22 提供独立的混合执行模式，保留 R20 的逐页 ReAct 供对照。

## 运行演示

按 [R19 环境说明](ROUND19.md) 准备 Python 3.12、Chromium 和本地 Ollama。使用全新的输出目录。第一条命令演示已知名称失效，预期返回非零。第二条启用语义定位。

```bash
uv run --no-sync python -m browserops_agent.webdemo --layout semantic --recover --output artifacts/rule-demo
uv run --no-sync python -m browserops_agent.webdemo --layout semantic --hybrid --ollama qwen3:8b-q4_K_M --output artifacts/hybrid-demo
```

打开第二个目录的 `replay.html`。客户编号和工单编号可定位到原始截图。语义定位区显示模型实际选中的控件，复用次数单列。页面和数据均为合成，回放离线运行。模型不可用时运行可能失败。无模型环境可以用以下测试检查执行器和模拟返回值。

```bash
uv run --no-sync pytest -q tests/test_grounding.py tests/test_scope22.py
```

## 模型与程序各自负责什么

- 混合模式采用固定业务工具顺序和规则恢复。可识别的控件走原有路径。表头、详情或下一页无法按名称定位时，Playwright 提取当前表头或页脚候选的可见文本和无障碍快照首行。模型不接收数据库、完整行、评分信息或链接地址。
- 每次最多 10 个候选项，模型只返回候选字母或 X。宿主验证响应、表头映射一一对应、链接同源同路径、翻页进度、筛选范围和结果完整性。若重名无法区分、列映射冲突或模型放弃，则停止。缓存按当前表、目的和有序候选绑定，仅在本次任务内有效。每题最多 10 次定位请求。
- 这是本机合成网页演示和评测路径。现有工作台的隔离执行器和已审批操作没有改用这个网页执行器。浏览器仍需已知表格、页脚和页面结构。任意站点、图标导航、动态脚本页面和真实外部 CRM 未验证。
- 中文请求仍先转为待确认的目标。程序对部分无指代对象的单客户请求追问编号，区别客户等级与只统计高优先级工单的条件，并拦截已识别的精确或上限数量要求。规则只覆盖已实现的表达，仍需核对确认页。

## 复核成绩

在完整源码根目录执行。DATA 指向本地实验包内的 evidence。命令仅重建合成数据库并复算已有记录，不调用模型和浏览器。

```bash
uv run --no-sync python -m evals.webbench.check_transfer "$DATA" artifacts/r22-recheck
```

检查 `summary.json`、`web.csv` 和 `language.csv`。程序校验题集摘要、逐题顺序、运行和定位事件链、候选选项、裁图存在性、模型用量及完整 SQL 参考行。图片字节完整性另用交付包的 SHA256SUMS 校验。解析错误计入分母。语言组同时展示模型原始提议与程序校正后的结果。网页组以确认后的结构化目标开始，两组独立计分。

## 重新运行真实模型

以下命令从源码运行。评测题与逐题轨迹仅保存在本地交付包。新一轮使用不同的空目录。Ollama 使用本机回环接口，模型为 qwen3:8b-q4_K_M 与 llama3:8b。

```bash
root=artifacts/repeat22
mkdir -p "$root"
cp "$DATA/fresh.json" "$DATA/heldout.json" "$root/"
for m in qwen llama; do
  uv run --no-sync python -m evals.webbench.intent "$root/heldout.json" "$root/parse-$m" "$m"
  uv run --no-sync python -m evals.webbench.transfer "$root/heldout.json" "$root/old-$m" "$m" --regression
done
uv run --no-sync python -m evals.webbench.scope "$DATA/language/inputs.json" "$root/language"
for m in rules qwen llama; do
  uv run --no-sync python -m evals.webbench.transfer "$root/fresh.json" "$root/new-$m" "$m"
done
```

视觉对照单独使用本地 Qwen2.5-VL-7B-Instruct。VL_PY 指向已有的独立 Python 环境，WEIGHTS 为本机 safetensors 权重目录。参考环境为 PyTorch 2.9.1、torchvision 0.24.1、transformers 4.57.1、accelerate 1.11、Pillow 11.3。CPU 使用 bfloat16。工作进程只读本地权重，关闭远程模型代码。应用 wheel 无需安装视觉环境。

```bash
for mode in text vision joint; do
  uv run --no-sync python -m evals.webbench.transfer "$root/fresh.json" "$root/new-$mode" "$mode" \
    --worker-python "$VL_PY" --weights "$WEIGHTS" --device cpu
done
uv run --no-sync python -m evals.webbench.check_transfer "$root" "$root/analysis"
```

同一视觉模型分别接收候选文字、候选控件裁图、两者组合。三组都接收文字目标和候选编号，候选由同一页面程序选取。单次前向计算只比较候选和 X 的单字母分数。归一化分数前两名之差小于 0.10 时选择 X。这个差值未经概率校准。仅裁图组依然依赖 DOM 提供候选范围，不能据此声称整页视觉自主导航。不同模型的 Token 计数和执行时延不能直接换算为相同成本。

## 如何解读

R21 变体用于回归。R22 的新题刻意覆盖改名、重排和重名，使用新客户编号并复用合成业务关系。可完成查询与必须停止的歧义场景分列。每组每题只做一次首测，小样本结果不宜外推。后续调参需把已解释过的失败题留作回归，另取未使用过的布局与任务评估。
