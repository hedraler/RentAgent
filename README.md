# RentAgent · AI 找房助手

用自然语言筛选房源、比较通勤时间、预约看房。RentAgent 基于 **FastAPI、LangGraph 和 Vue 3**，可以独立离线运行，也可以接入 [EnjoyRent](https://github.com/hedraler/enjoy-rent)。

[快速开始](#快速开始) · [接入 EnjoyRent](#接入-enjoyrent) · [OpenAPI](docs/openapi.json) · [MCP 工具](docs/mcp.json)

在同一个会话里试试这三句话。助手会保留上轮条件，逐步缩小范围。

| 你说 | 离线样例结果 |
| --- | --- |
| 杭州滨江整租，月租不超 3200 元 | 3 套 |
| 到江陵路站通勤 35 分钟内 | 2 套 |
| 一定能养猫 | 1 套 · 闻溪庭，月租 3,100 元 |

## 快速开始

在 Windows 上安装 Git、**Python 3.11 或 3.12**、**Node.js 22.18+** 和 npm。在 PowerShell 中执行以下命令，首次启动会联网安装依赖并构建前端。

```powershell
git clone https://github.com/hedraler/RentAgent.git rent-agent
Set-Location .\rent-agent
.\start.cmd
```

浏览器会自动打开 [本地助手](http://127.0.0.1:8018/)。默认使用本地规则和 SQLite，无需 Docker 或模型 API 密钥。[健康检查](http://127.0.0.1:8018/api/agent/v1/health) 中的 `mode` 应为 `demo`。

房源、通勤和预约均为模拟数据。选择看房时段后，点击「确认申请」才会提交。

在另一个终端进入 `rent-agent`，执行 `.\stop.cmd` 停止演示。

<details>
<summary>使用 Docker 或运行离线测试</summary>

Docker 版使用 MySQL 和 Redis。请先停止占用 `8018` 的本地演示，再用 Python 和 Docker Desktop 的 Linux 引擎启动。

```powershell
.\start-docker.cmd
```

使用 `.\stop-docker.cmd` 停止容器。若已通过 `.\start.cmd` 安装本机依赖，可直接运行离线对话和接口契约测试。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_demo.py tests/test_contracts.py
```

</details>

## 工作原理

- **多轮对话** · [LangGraph 工作流](backend/graph.py) 跟踪预算、区域和通勤条件，通过 SSE 向前端推送进度和结果。
- **混合检索** · 离线版用 [RRF](backend/retrieval/rank.py) 合并关键词和本地向量两种检索结果的排名。
- **多 Agent 协作** · 站内启用 `supervised` 模式后，[主管 Agent](backend/agents/supervisor.py) 按需调度房源检索、通勤查询、比较建议和预约协助。
- **预约确认** · [预约流程](backend/booking/) 将预览与提交分开。提交后若连接中断，可用原请求号查询处理结果。

## 接入 EnjoyRent

将 `enjoy-rent` 和 `rent-agent` 放在同一父目录下。在已部署的 Windows 主机上，启动 Docker Desktop 的 Linux 引擎，从 `enjoy-rent` 根目录运行[统一启动脚本](https://github.com/hedraler/enjoy-rent/blob/main/infra/scripts/EnjoyRent.ps1)，预检通过后再启动。

```powershell
.\infra\scripts\EnjoyRent.ps1 Preflight -Environment dev
.\infra\scripts\EnjoyRent.ps1 Start -Environment dev
```

用平台账号登录 [站内助手](http://127.0.0.1:24131/agent)。网页通过统一网关访问 [站内 API](docs/openapi-enjoyrent.json)，会话和预约与 `8018` 离线演示相互独立。

## dev-hk 的多 Agent 实例与云检索

在已配置网关、PostgreSQL、Nacos 和受限主体的站内环境中，启动器使用 [backend.discovery](backend/discovery.py)。每个进程在回环地址上申请一个动态端口。监督器和找房、顾问、通勤、预约四个角色共享同一个 FastAPI 生命周期，在 Nacos 中合计注册为一个 `enjoy-agent` 临时实例。扩容时启动另一套完整应用。健康检查失败时撤销实例，恢复后重新注册。

网关通过 `/api/agent/v1/health` 暴露健康状态。检查 `orchestration.flow=supervised`、四个角色、`intent=model_function_calling` 和 `ruleFallback=false`。模型通过工具调用决定如何处理请求。[找房角色](backend/agents/scheduler.py) 生成参数时可提前校验网关的签名就绪响应。这一步不读取房源，真正调用工具时还要重新检查服务身份与本轮授权。

在 [approved-cloud-v1](backend/retrieval/semantic.py) 下，百炼 `text-embedding-v4` 生成文档和查询向量，平台用 PostgreSQL 的 pgvector 召回候选。核对房源发布版本、价格和可租状态后，由百炼 `qwen3-rerank` 重排。展示前再次校验业务事实。该策略关闭关键词召回，云服务失败时保留失败状态。模型配置、索引就绪和付费权限分别检查。

验证一次真实查询时，核对查询向量与重排的供应商回执、检索代际和网关子请求。再比较页面上的房源顺序、两次读取的版本与会话刷新结果。[流式解码](backend/structured_stream.py) 只交付结构完整的片段，引用和回答还需通过审核。相关测试见 [服务发现](tests/test_discovery.py)、[通道授权](tests/test_search_channel.py)、[检索](tests/test_m75_retrieval.py) 与 [流式结构](tests/test_structured_stream.py)。
