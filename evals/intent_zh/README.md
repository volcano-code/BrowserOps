# BrowserOps 中文意图开发集

20 题覆盖 14 道查询、3 道澄清、2 道拒绝与 1 道超范围。部分目标与公开回归集重合，这些结果适用于开发调试。题目和独立标签分别保存在 `requests.zh.jsonl` 与 `grader-key.zh.jsonl`，两份文件按 ID 关联，行序不同。数据使用 `crm-support-v2`，包含 100 位合成客户、70 张工单，业务日期为 2026-11-30。

另有一套 20 题保存在 `held_out/`，与开发集的题号及 14 个参考查询目标均不重合。使用 `--split held_out` 选择，两套数据分别冻结预测和评分。详见[本地模型复现实验](../../docs/ROUND14-15.md)。题目现已公开，后续据此调整提示词时应使用另外的新题评估。

## 评测接口

在项目根目录使用 Python 3.12 和项目锁定依赖。预先安装 Chromium。模型端调用 `load_requests()` 后，只把每条 instruction 字符串和公开规则交给解析器。题号仅供外部关联。解析器不能访问标签、答案、命中列表或执行日志。冻结全部预测后，可以另起进程运行下面的代码，也可用 runner 在同一进程重新读取已冻结文件并评分。

```python
import asyncio
import json
from pathlib import Path

from evals.intent_zh.scoring import score_predictions

predictions = json.loads(Path("predictions.json").read_text(encoding="utf-8"))
report = asyncio.run(score_predictions(predictions, Path("artifacts/zh-intent")))
print(report["summary"])
```

`predictions` 是以 ID 为键的字典。每项包含 action、goal、message、missing_fields。execute 使用已校验的候选目标，其他动作的目标为空。解析失败填写 error 动作。缺失和无效预测均留在分母，未知 ID 或已存在的输出目录会中止评分。请保留原始预测，检查输出中的模型文字后再对外展示。

## 如何读结果

- 动作分类以全部 20 题为分母。目标正确数和端到端查询通过数分别以 14 道预期查询为分母。6 道预期非查询单列分类结果，文字是否合适仍需人工按 rubric_zh 复核。
- 预测为 execute 时，固定 fixture 只接收预测条件，在全新本地合成库通过浏览器读取数据。只有这一阶段的决策使用 fixture。解析过程、用量与费用由外部调用者记录。预测非执行动作不会分配业务工具。
- 对执行成功的查询，评测端用参考目标和执行前快照复算完整数据行、重复项、日期与状态一致性，并检查归档观察是否覆盖参考目标。目标错误即使结果同为空，也不得通过。预期非查询却发生工具调用计入 unexpected_tool_use。
- `report.json` 保存逐题结果。存在执行任务时，`execution/` 下保留独立运行报告和每题轨迹。生成的 demo 目录包含本次私有合成数据库，无须对外发布。请使用专用进程执行评分，避免并发修改进程环境。
