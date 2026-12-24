# Langfuse 实验、业务追踪与脱敏验证

## 用 SDK 复核检索排名

[本地报告](../reports/langfuse.json)记录了 Langfuse 4.18.0 的一次 `run_experiment` 运行。40 个最终集查询分别回放三组排名，共 120 个任务、120 条独立追踪、480 个 span。SDK 通过本地接收器送达 324 个评分，按追踪编号、指标名和数值逐项核对，全部匹配。独立复算与原报告的逐项差异为 0。

| 方案 | Recall@10 | NDCG@5 | Hit@3 | 正确空答 |
| --- | ---: | ---: | ---: | ---: |
| A 向量 | 0.3009 | 0.4580 | 88.24% | 6/6 |
| B 混合召回 | 0.4285 | 0.6705 | 100% | 6/6 |
| C 混合召回加重排 | 0.5146 | 0.8590 | 100% | 6/6 |

[实验脚本](../evals/langfuse_eval.py)按查询编号和文本对齐[原始排名](../reports/retrieval-final.json)与[规则标注](../evals/retrieval/queries.jsonl)，只将 `trace.vectorIds`、`trace.fusedIds`、`trace.rankedIds` 分别送入任务。重复或越出标注集合的编号会导致复核失败。评估器独立计算新值，收到全部评分后才取原分数比较。

34 个有相关单元的查询按查询等权平均。等级大于 0 即相关，Recall 计算前十找回的相关单元占全部相关单元的比例，Hit 判断前三是否有相关单元。NDCG 取前五，按从 1 开始的名次计算 `(2^等级 − 1) / log₂(名次 + 1)` 并求和，再除以全部标注按等级降序后的理想值。其余 6 个查询单独判断列表是否为空。因此每组产生 34 × 3 + 6 个评分。

**改善与退化**　以 C 相对 B 的 NDCG@5 变化选取两个极值。Q44 希望分间远离马路且有隔音玻璃和地暖，B 前五没有 2 级单元，C 把 2 级的 E140 排到第一，提升 0.7051。Q34 偏好朝花园且明亮的整套房，B 的前两名均为 2 级，C 将它们移到第二和第五，下降 0.2045。两组的 Hit@3 相同，单看命中率会漏掉这次退化。报告的 `largestGain`、`largestDrop` 保存了前三种方案各自的前五编号和等级，`rows` 保存每条追踪的分数。

## 本机复现

在项目根目录安装好开发依赖后运行。Windows 下 asyncio 需要允许本机回环套接字初始化。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m evals.langfuse_eval
.\.venv\Scripts\python.exe -X utf8 -B -m pytest -q -p no:cacheprovider tests/test_langfuse_eval.py
```

第一条命令覆盖 `reports/langfuse.json`。每次运行生成新的追踪编号，核对来源请用 `sourceRunId` 和两份输入文件的 SHA-256。SDK 使用进程内随机值初始化，OpenTelemetry 将 span 交给内存导出器，HTTPX MockTransport 只接收 SDK 的评分批次。脚本无需 .env，不连接 Langfuse 云端，也不重跑向量、重排或模型请求。结果验证本地 SDK 追踪和评分链路及排名算术，不能证明云端已入库、标注经人工复核或当前线上效果。

## 在 HTTP 传输层检查追踪与脱敏

另一次[本机传输验证](../reports/langfuse-transport.json)走了实际的 [TraceSink](../backend/telemetry.py)、Langfuse SDK 和本机 HTTP 接收器。测试使用合成的找房、规则和预约冲突事件。接收端收到 1 批 OTLP 追踪、1 批评分，总计 3 条轨迹、9 个 span、3 条评分。两条对话的 `run_completed` 为 1，预约冲突 HTTP 409 的 `booking_http_ok` 为 0。子节点、运行编号与评分关联均吻合。接收端检查了人工放置的敏感标记，命中为 0。此结果只覆盖测试放入的字段和编码。

[传输测试](../tests/test_langfuse_transport.py)只监听随机回环端口。另一次 [A25](../reports/acceptance.md) 在脱敏后模拟导出持续失败，检查到了 24 个 span，24 批导出故障均未阻止对话和模拟申请。三类验证分别覆盖实验算术、正常传输与异常隔离。没有使用真实租客数据，未验证 Langfuse 服务端存储、Cloud 控制台和项目访问权限。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_langfuse_transport.py tests/test_langfuse_eval.py
```

面试时可以打开[本地结果页](showcase.html)，定位 Q44 和 Q34，说明哪些文档进入了各组前五。对应的实验编号和评分记录见 [rows](../reports/langfuse.json)。本地结果页按保存的报告生成。

## 从业务请求到本机接收器

[最新业务传输报告](../reports/langfuse-business.json)使用交付版应用 `065df012`。它在新建的 SQLite 上调用 FastAPI，走实际的 LangGraph、进程内 MCP、本地检索与模拟预约流程。追踪客户端使用正式 Langfuse 4.18.0 SDK，HTTP 只允许访问进程内的回环接收器。接收端解码 OTLP 和评分批次，按客户端事件或响应头的运行编号，与本地脱敏记录逐项核对。

| 测试操作 | 实际观察 |
| --- | --- |
| 找房和规则问答 | 两条对话追踪包含步骤、检索、查房和通勤子节点。核验目标为 U102、U103 和 R01 v2 |
| 选时与预览 | 生成待确认草稿，检查点已保存。错误的草稿版本返回 HTTP 409，对应 `booking_http_ok=0`。此时本人日历为空 |
| 确认、重放与撤回 | 本人确认后返回模拟回执。重放返回同一份回执，日历一条申请。最后主动撤回成功 |
| 总计 | 10 条轨迹、36 个 span、10 条评分。9 次成功请求评分为 1，预期冲突的请求评分为 0。未调用计费接口 |

传入应用生成的 `trace_id` 并省略父节点时，这一版本的 SDK 会创建不导出的父节点。首次测试曾错误要求应用顶层节点的父编号为空。检查安装版本实现后，改为验证 10 个独立的非记录父编号均未指向已导出的节点、所有子节点直接归属本次应用节点且各 span 的编号唯一。没有放宽运行编号、状态、评分或脱敏要求。

受检的合成手机号、邮箱、用户输入、设备 Cookie、会话号、消息号、草稿、申请号、回执号及确认凭据在回环请求正文与本机追踪文件中均无明文匹配。未发现原始输入输出属性。这项检查仅覆盖选用的标记、格式和路径。公开报告保留运行编号、动作、分数与汇总，不包含原始请求体。

以下命令运行独立子进程。第一条会覆盖本次业务追踪报告，第二条只在临时目录复测。使用时请先保留原始记录。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m tests.test_langfuse_business
.\.venv\Scripts\python.exe -X utf8 -B -m pytest -q tests/test_langfuse_business.py
```

## 可选的真实运行追踪

只有具备获准使用的 Langfuse 项目并确认数据传输范围后，才在后端进程的密钥管理环境中注入 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY` 与项目对应的 `LANGFUSE_BASE_URL`。设置 `RENT_LANGFUSE=1`，按项目正常启动方式重启后端。不要把密钥写进前端、命令历史或实验报告。上面的回放脚本始终使用本地接收器。

先查看 `GET /api/agent/v1/health` 的 `langfuse`，它只表示客户端已初始化。用模拟房源完成一次搜索，在项目里按会话 `lastRun.runId` 查找 `rentagent.turn`，确认检索、工具子节点和 `run_completed` 评分实际到达。按 `degraded`、工具耗时和模型用量对照异常与正常轮次。模拟预约另看 `rentagent.booking` 与 `booking_http_ok`，HTTP 成功不代表房东接受。线上运行评分与离线排名指标口径不同。可在[追踪实现](../backend/telemetry.py)核对允许导出的字段。停用时关闭开关并重启进程。
