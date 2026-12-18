# 找房条件解析的评测集

**首次接触的数据与已知题目的回归分开报告。** 所有输入都模拟杭州找房需求。独立编写与标注复核由不同的 AI 智能体完成，未招募真实租客。结果只能描述这些语句和给定上下文，不能推断真实用户的成功率。实际得分、错误案例与各次调用记录见[解析与 Agent 评测](agent-evaluation.md)。

## 题库沿革

| 题库 | 条数 | 使用方式 |
| --- | ---: | --- |
| [开发集与初始保留集](../evals/parsing.py) | 40 + 20 | 早期调试与首次保留集测量，编号 P、H |
| [independent](../evals/independent.json) | 30 | 按协议独立编写，普通表达、灵活转述、带前文的增删各 10 条 |
| [unseen](../evals/unseen.json) | 36 | 同一编写者参考第一套题和评测脚本中的字段与合并规则，16 条单轮、20 条带前文 |
| [validation](../evals/validation.json) | 50 | 另一编写者提供的 25 条单轮和 25 条带前文请求，首次测量对应 15 字段版本 |
| [audit](../evals/audit.json) | 60 | 扩展前的 15 字段新样本，保留[首次结果](../reports/release/parsing-audit-first.json) |
| [extended](../evals/extended.json) | 60 | 引入室厅、面积、朝向、阳台及两个租金开界标志后首次测量。原题和首测均保留 |
| [release_holdout](../evals/release_holdout.json) | 100 | 解析器 `b3172b0b` 在 50 条全新条件和 50 条增量请求上的首测 |
| [prospective](../evals/prospective.json) | 120 | 解析器 `15c77959` 冻结后独立编写，60 条全新条件和 60 条增量请求。与前 396 条题干逐字比较，无完全重复 |

前六行合计 296 条，均已用于开发和诊断。后两批各自只报告冻结后的首次结果。前后批的题型、难度和版本不同，不直接用分数差表示一次改动带来的提升。

## 如何判定一条请求正确

[评分程序](../evals/parsing.py)先把 `expected` 变更合入 `previous`，再由 [Filters](../backend/parse.py) 补齐默认字段。同样处理实际输出，逐项比较最终状态。未变字段被重写、错误清空、少提一个硬条件或多加一个软条件都算整条错误。两种增量写法若最终状态相同则得分相同。

- 15 个基础字段包括区县、租赁方式、租金上限和下限、可养猫与独卫的软硬条件、安静偏好与必选标志、通勤终点、时限、方式、时点和排序。
- 23 字段版本另加两个租金边界开闭标志、卧室数、厅数、最小和最大面积、朝向和阳台。卧室数和厅数可以分别更新。以元给条件，检索在分上执行严格边界。
- 本地、模型和组合三列复用一次提取过程。模型列指经 Pydantic 验证、尚未进行本地纠偏的回复。若本地先发起追问，未产生的回答也判失败。若模型无效，模型列失败，组合按实际回退结果计分。模型列分母含未发请求的题目，另报实际请求数。
- 所有题目都期待明确筛选条件。此处的追问均算错。另行执行的 A05 等场景专门断言必要的追问能否发生。带前文的题目直接提供上一轮状态，不测试几十轮连续误差累积。

## 冻结与复核

1. 扩展集 [原始首测](../reports/release/parsing-extended-first.json)保留 60 条原始标签。另一位审查者确认 X52、X55 的原标签包含题干未提及的内容。[校订记录](../evals/extended-corrections.json)只替换这两条预期增量。程序对同一批输出另算原始与校订得分，题干、前文、顺序均不变。X54 对“看一居室就够了”是否意味着同时清空两厅存在解释差异，原标注不变，交付版保留没有明确更改的厅数。
2. 100 条组的[版本记录](../reports/release/holdout-freeze.json)早于模型请求。第二位独立审查者只读取题库，确认 L084 未明确要求取消厅数。首次调用前只移除这一个预期变更，保留所有原句和前文。[复核记录](../reports/release/holdout-review.json)含原始文件、修订文件和实际计分数据的 SHA-256。
3. 完成跨条件保护和预约边界修复后，先记录[首测时的代码、提示词和工作负载摘要](../reports/verified/freeze.json)，再生成 120 条新题。另一位审查者只查看该文件。N060 和 N118 用“套”作量词，不能唯一确定整租，仍按没有明确更改租法计分。全部 120 条原样保留，见[首测前复核](../reports/verified/prospective-review.json)。

`datasetSha256` 按题干、前文与预期增量序列经 JSON 规范化后计算。`parserSha256` 覆盖解析和约束模块的文件字节。`promptSha256` 覆盖提示文本。完整应用指纹另计。首测后变更工作流和前端，解析器与提示词保持不变，见[还原核对](../reports/verified/workflow-verification.json)和[错误分解](../reports/diagnostics.json)。重新执行会受到模型服务和环境影响。代码库公开后任何重跑均应标记为回归。

## 复现

在项目根目录准备 Python 环境。第一条只核对已知题。其余命令包含真实计费请求，使用根目录 `.env` 和同一个 `runtime/api-usage.sqlite3`，输出到新的实验目录。日常开发仅需离线方式。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evals.parsing_suite --output-dir runtime/known-offline
.\.venv\Scripts\python.exe -X utf8 -m evals.parsing_suite --live --output-dir runtime/known-cloud
.\.venv\Scripts\python.exe -X utf8 -m evals.parsing --live --split prospective --output runtime/prospective-repeat.json
```
