# RentAgent · 享租客 AI 找房与独立演示

从享租客的「找房」页打开「AI 找房」，一句话给出预算和区域，在每条回复里看房、对比或申请约看。修改预算后仍能操作先前推荐的原房间。P1 空白首页、P2 历史侧栏和 P3 单列对话由两个入口共用。

**享租客接入**　[隔离找房页](http://127.0.0.1:5273/find) · [站内对话](http://127.0.0.1:5273/agent) · [启动、接口与复验](docs/integration.md) · [交互说明](docs/ui.md)

同级放置 `enjoy-rent` 和 `rent-agent`。先完成本项目依赖安装。已有享租客隔离库和中间件时，在 `enjoy-rent` 执行 `.\infra\scripts\Start-Backend.ps1 -TestDatabase`，然后执行 `.\infra\scripts\Start-Assistant.ps1 -TestDatabase -WithFrontend`。正式接入模式使用享租客登录、审核库存和订单服务。在本机测试库完成验证，未部署公网或接入真实资金。

**独立演示**　[本机 8018](http://127.0.0.1:8018/) · [三分钟演示](docs/demo.md) · [历史 Qwen 录像](docs/demo/rentagent-qwen.webm) · [历史离线录像](docs/demo/rentagent.webm) · [原版交付和评测](docs/delivery.md)

独立版不依赖享租客。默认使用离线解析、模拟房源和模拟预约。独立云端版会调用计费模型，业务数据仍为样本。原录像、评测和静态展示记录的是改版前独立版本，现行界面以运行中的应用为准。

## 第一次运行独立演示

在 Windows PowerShell 打开项目根目录。已验证的环境为 Python 3.11.9、Node.js 22.18、npm 10 和 Microsoft Edge。项目支持 Python 3.11 或 3.12。第一次安装依赖需要网络。解压交付包后可以直接双击 [start.cmd](start.cmd)，它会在缺少环境或前端构建时运行 [setup.cmd](setup.cmd)。也可以分两步执行。

```powershell
.\setup.cmd
.\start.cmd
```

打开 [本机找房页](http://127.0.0.1:8018/) 与[运行状态](http://127.0.0.1:8018/api/agent/v1/health)。默认仅监听本机。用 [stop.cmd](stop.cmd) 停止默认端口的原生服务。安装和容器脚本共用 [Python 选择逻辑](deploy/find-python.cmd)。优先复用版本兼容的 `.venv`，否则检查显式指定的 `$env:RENT_PYTHON` 或在本机查找 Python 3.11 / 3.12。若需要指定解释器，设置该变量为 `python.exe` 的完整路径后再运行 `.\setup.cmd`。如已有损坏或版本不符的 `.venv`，先关闭项目进程并将该目录改名备份。安装脚本不会自动覆盖它。

**无需安装的预览**　直接用浏览器打开 [docs/showcase.html](docs/showcase.html)，逐轮看真实 HTTP 的计划、工具、成本、检索改善与退化。页面数据内嵌，离线可用。另有[移动端截图](docs/demo/mobile.png)和[真实模型的证据面板](docs/demo/qwen-evidence.png)。

### 演示路线

首次进入不会自动提问。打开侧栏选择租客甲，核对「长期偏好」后点击「新对话」，逐句发送。

| 输入或操作 | 观察点 |
| --- | --- |
| 杭州滨江整租，月租不超 3500 元，喜欢安静，地铁通勤最多 35 分钟。 | 先追问终点，未提供终点前不调用路线工具 |
| 到江陵路地铁站，工作日早上九点前到。 | 展示闻溪庭、栖云里、清川公寓，模拟通勤分别为 30、23、32 分钟 |
| 上限改成 3200 元，比较前两套。 | 保留通勤和偏好，对比闻溪庭与清川公寓的 100 元差价及卧室描述 |
| 如果临时有事，能取消吗？ | 打开模拟条款 R01 v2 原文，查看适用状态 |
| 第二套周六下午帮我约一下。 | 核对 U103，选择可用时段，点击「预览申请」 |
| 刷新页面、核对确认卡、确认申请 | 先找回草稿，再查看「已提交，待房东确认」和看房日历 |
| 从日历撤回该条申请 | 需要再次确认，保留历史并释放时段，便于下次演示 |

打开「运行记录」查看筛选与淘汰原因、工具、来源和用量。可在「长期偏好」保存月租上限，开新对话后再切到乙核对隔离。甲乙用设备 Cookie 区分，清理 Cookie 会失去原会话归属。八个样例单元有一个已出租。现场日期按上海时间动态计算，自动验收单独固定时钟。详见[演示词和故障处理](docs/demo.md)。

## 选择运行方式

原生服务和默认容器都占用本机 8018 端口，切换前先停止上一种方式。以下命令逐项选择。

| 入口 | 解析和检索 | 持久化与依赖 |
| --- | --- | --- |
| `.\start.cmd` | 本地规则、哈希向量、BM25、词法重排 | SQLite、本机缓存、stdio MCP，无模型费用 |
| `.\start-cloud.cmd` | Qwen 结构化输出、工具选择、云向量和云重排 | SQLite、本地余弦检索、BM25，需项目密钥 |
| `.\start.cmd --stack` | 本地规则、哈希向量、Milvus Lite、ngram、词法重排 | 需 `setup.cmd --vectors`、Docker Desktop、专用 MySQL 和 Redis |
| `.\start-cloud.cmd --stack` | Qwen、云向量、Milvus Lite、MySQL ngram、RRF 与云重排 | 同上，需项目密钥，使用真实计费接口 |
| `.\start-docker.cmd --tag release` | 本地规则、Milvus Lite、MySQL ngram 与词法重排 | 独立四容器，含 Nginx、API、MySQL、Redis |

### 使用完整技术栈

先打开 Docker Desktop 的 Linux 引擎。需要真实模型时，在根目录已有的 `.env` 填写 `DASHSCOPE_API_KEY`。若尚无该文件，按 [.env.example](.env.example) 新建。不要覆盖已有配置。使用中国内地服务端点、`QWEN_MODEL=qwen-plus` 和 `RENT_BUDGET_CNY=10`。以下最后一行会启用计费。

```powershell
.\setup.cmd --vectors
.\start-cloud.cmd --stack
```

启动器只加载允许的设置，`start.cmd` 默认强制离线。`--stack` 启动本机专用项目 `rentagent-check` 的 MySQL 与 Redis。健康接口应显示 `parser=qwen`、`storage=mysql`、`cache=redis`、`vectors=cloud`、`mcp=stdio`、`routes=sample`，索引降级列表为空。可在「运行记录」核对实际检索引擎。云模式会向服务商发送处理后的当前需求、必要上下文、公开模拟资料和只读工具参数，可能产生费用。通勤只在另行准备[经审核的公开地点与地图配置](docs/amap.md)后用 `--amap` 启用。

```powershell
.\stop.cmd
.\.venv\Scripts\python.exe deploy\manage.py stop --dev --tag check
```

首行只停原生进程。等它退出再停专用依赖。在服务启动前加 `--no-rerank` 可关闭重排。自定义端口时用原启动窗口的 Ctrl+C 退出。

**切换配置时先停旧进程。** 同一目录、版本和选项的原生离线服务允许重复启动。端口被容器、其他副本或正在计费的服务占用时，新启动器会退出。修改密钥、预算或重排开关后，必须关闭旧服务再启动，原进程不会自动加载新配置。启动器先保留本机端口，再准备数据库和索引，收到停止信号后不再打开浏览器。

**计费边界。** 首次建云索引也要调用向量接口。每次尝试先在 `runtime/api-usage.sqlite3` 预留上限，收到用量后结算。总额度按本机账本约束，硬上限 10 元，服务商账单、其他机器、其他目录和新账本相互独立。保留原账本，切勿靠删除文件恢复额度。不要把真实密钥、数据库连接串、终端日志、Cookie、确认卡令牌或 `runtime` 目录提交到仓库。参见[用量报告](reports/cost.md)和[资源评估](docs/resources.md)。

### Docker Compose 启停

此方式需要 Docker Desktop 和可用的 Python 3.11/3.12。镜像内构建 Vue 和安装后端依赖，宿主机无需 Node。启动脚本生成独立私有参数，构建镜像并等待四个容器健康。

```powershell
.\start-docker.cmd --tag release
Invoke-RestMethod http://127.0.0.1:8018/api/agent/v1/health
```

演示结束执行 `.\stop-docker.cmd --tag release`，保留卷。默认容器项目名 `rent-agent`，只发布回环 Web 端口。`runtime/stack.env` 与专用验证栈的 `runtime/compose.env` 分开保存。切换 SQLite 和 MySQL 不迁移会话。若已有卷但配置丢失，先恢复原私有配置。参考[部署、备份和回退](docs/deployment.md)。

## 设计与代码

| 环节 | 去哪里看 |
| --- | --- |
| API、会话、限流、SSE | [FastAPI](backend/app.py)、[接口文档](docs/api.md)、[独立演示](docs/openapi.json) 17 条路径、19 个操作，[享租客接入](docs/openapi-enjoyrent.json) 14 条路径、16 个操作 |
| 解析与编排 | [LangChain 提示和 Pydantic 校验](backend/parse.py)、[库存边界](backend/search_policy.py)、[LangGraph 主图](backend/graph.py)。每轮最多 6 次工具，最多重规划 1 次 |
| Function Calling 与 MCP | [模型选择与参数复核](backend/tools.py)、[FastMCP 子进程](backend/catalog.py)、[三个只读工具定义](docs/mcp.json)。时段由预约服务读取，模型只能选择查房和查路线 |
| 房源与规则 RAG | [文档与索引](backend/retrieval/)、[检索设计](docs/retrieval-design.md)。双路各 20 条，RRF 融合前 30 条，重排后分批复核并展示最多 3 套 |
| 记忆和隔离 | [上下文与偏好](backend/memory.py)、[数据表](docs/database.md)。历史压缩为结构化状态，只保留用户明确授权的跨会话偏好 |
| 预约与恢复 | [确认流程](docs/booking.md)、[事务与恢复代码](backend/booking/)。LangGraph 中断、确认后复核、原请求号查单、并发唯一约束 |
| 观测 | [追踪与脱敏](backend/telemetry.py)、[Langfuse 实验及传输验证](docs/langfuse.md)。本机可查看运行记录，未连接外部 Langfuse 控制台 |
| 客户端 | [Vue 3 与 TypeScript](web/src/)、[交互说明](docs/ui.md)、[浏览器测试](web/e2e/) |

[系统架构图](docs/architecture.svg) · [Agent 工作流图](docs/workflow.svg) · [设计说明](docs/architecture.md) · [享租客接入与复验](docs/integration.md)

## 自动化与评测

下列审计命令要求使用生成原评测时的代码版本。当前接入版已更新应用指纹，审计会拒绝把旧评测当成当前结果。复核历史证据时请在原版本执行。它读取包内报告，检查应用指纹、已存轨迹、逐题分数、延迟、测试结果和费用算术。无需私有账本或模型密钥，复核时不发起新实验。可用 `python -m evals.diagnostics` 查看[字段差异与排序上限](reports/diagnostics.json)，使用项目虚拟环境执行。请先保留原报告，避免后续复测覆盖数据。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m deploy.audit_reports
```

以下命令使用项目虚拟环境，日常回归无须云密钥。浏览器测试在本机 18018 端口启动隔离服务，Windows 调用 Edge。`RENT_VIDEO=check` 会额外核对保存的离线录像。省略真实 MySQL 配置时，相应集成测试按条件跳过。

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m ruff check
.\.venv\Scripts\python.exe -m ruff format --check
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests
.\.venv\Scripts\python.exe -X utf8 -m evals.acceptance
.\.venv\Scripts\python.exe -X utf8 -m evals.agent --output runtime/agent-local.json
Set-Location web
npm.cmd run build
$env:RENT_VIDEO='check'
npm.cmd run test:ui
Set-Location ..
```

[交付版完整回归](reports/tests.md)开启本机 MySQL 后 Pytest 通过 672 项。另在[解压后的默认安装](reports/windows-basic.json)中验证了无 Milvus、无数据库服务的路径，671 项通过，跳过 1 项专用 MySQL 测试。两个结果使用同一套测试。桌面与窄屏预览见[原生浏览器记录](reports/native-browser.json)。

需要实测 MySQL 时，先关闭其他使用专用库的作业，然后执行以下命令。完整容器恢复和 30 分钟压测按[部署手册](docs/deployment.md)串行执行。修改前端后重新运行 `npm.cmd run build`。开发时可在 `web` 下用 `npm.cmd run dev` 访问热更新页面，Vite 将 `/api` 转发到运行中的本机 8018 端口。

```powershell
.\.venv\Scripts\python.exe deploy\manage.py db --dev
$env:RENT_BOOKING_MYSQL_TEST='1'
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests
Remove-Item Env:\RENT_BOOKING_MYSQL_TEST
```

### 可选的计费复现

已配置 `--vectors`、密钥、Docker Desktop 并核过本机预算后，再使用两个终端。终端一运行下列命令。使用独立缓存命名空间，防止旧排序影响采样。

```powershell
$env:RENT_CACHE_SCOPE = [guid]::NewGuid().ToString('N')
.\.venv\Scripts\python.exe -X utf8 run_local.py --cloud --stack --port 18038
```

待 API 就绪，在终端二项目根目录执行。测完回到终端一按 Ctrl+C，停止临时计费服务。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evals.agent --http --live --stack --output runtime/agent-http-repeat.json
```

[实测报告](docs/agent-evaluation.md)将多轮任务与独立解析分开。云端回环 HTTP 通过 16/16 个固定任务、29/29 轮工具策略，实际调用 23 次工具。23 字段解析首次接触的 120 条独立合成请求中通过 92 条。打开[解析对照页](docs/parsing.html#N014)可以看“严格低于 2500 元”的边界错误。点「仅组合对」能看到本地规则如何修正模型。28 条失败中，7 条提前追问，21 条输出了错误变更。Skills 和 Multi-Agent 在同一组任务上未提高完成率，保留实验代码，默认运行单 Agent。

| [检索对照实验](docs/retrieval-results.md) | Recall@10 | NDCG@5 | P95 取 40 条查询 |
| --- | ---: | ---: | ---: |
| 向量 | 0.3009 | 0.4580 | 517.42 ms |
| 向量与关键词融合 | 0.4285 | 0.6705 | 796.75 ms |
| 融合后重排 | 0.5146 | 0.8590 | 1,294.96 ms |

144 个合成单元，20 条开发题与 40 条正式题分开。排名均值只取有正例的 34 条，另外 6 条已由硬条件排空。使用预标硬条件与程序相关性标签。这里的排名在业务核验和页面裁剪之前计算，不能代替真人满意度。可用[人工盲评页](docs/review.html)和[复核说明](docs/human-review.md)收集独立评分。

## 交付和排查

- [测试汇总](reports/tests.md)、[A01–A26 逐项验收](reports/acceptance.md)、[负载测试](reports/load.md)、[故障演练](reports/deployment.json)、[镜像往返](reports/rollback.json)和[备份恢复](docs/restore-drill.md)保留真实记录。部分命令覆盖同名报告，复测前先备份需要保留的版本。
- 页面无更新时检查 `web/dist` 的构建时间。启动冲突时先确认是否有另一个运行方式占用了同一端口。确认时遇到冲突请重新选时段。显示「核对中」时按原号查询，避免新建申请。
- 交付版可从项目根目录运行 `python -B deploy/package_release.py` 生成白名单压缩包，再运行 `python -B deploy/package_release.py --verify`。包内 `SHA256SUMS` 对应每个文件。真实密钥、账本、数据库、日志、开发环境和构建缓存不随包分发。
- [开发记录](docs/progress.md) · [简历项目描述](docs/resume.md) · [技术难点与面试问答](docs/interview.md) · [所有成果和未验证项](docs/delivery.md)
#   R e n t A g e n t  
 