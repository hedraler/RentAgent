# RentAgent · AI 找房助手

RentAgent 使用 **FastAPI、LangGraph 和 Vue 3**，支持多轮筛选、房间对比、预约预览、本人确认与按原请求号恢复。享租客站内版与独立演示共用 [Conversation.vue](web/src/Conversation.vue)。两种入口的身份、房源、操作和历史分开保存。

[PostgreSQL 与服务治理手册](../enjoy-rent/docs/micro/PostgreSQL与服务治理.md)列出独立助手库迁入、旧缓存回填、影子检索与隔离演练步骤。

## 享租客站内版

在 Windows 上保持 `rent-agent` 与 `enjoy-rent` 同级。已部署的主机先打开 Docker Desktop 的 Linux 引擎，从两仓父目录执行以下命令。

```powershell
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Preflight
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Start -Environment dev
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Verify -Environment dev -Suite live,contracts
```

从[找房页](http://127.0.0.1:24131/find)进入 [AI 找房](http://127.0.0.1:24131/agent)，使用平台登录。试试「杭州，两居，按租金从低到高」，然后比较已展示的房间。确认前会重新核对可见性、房间、版本和价格。预约与订单使用同一业务入口，资金均为模拟资金。

平台由 Elasticsearch 召回关键词，search 管理 pgvector，另支持原 Milvus。HK 用 `er cloud status` 核对状态，用 `er cloud on` 或 `er cloud off` 切换百炼查询向量与重排。启用后，`text-embedding-v4` 处理检索条件，`qwen3-rerank` 对通过核验的公开候选排序。云服务不可用时保留可核验的关键词结果。网站高德定位单独使用 `er map status`、`er map on` 和 `er map off` 管理。

站内意图解析在本地完成。正常服务不重建全库向量，不调用聊天模型或演示路线。调用次数、Token 与耗时用于排障，配额和费用由服务商管理。

- [联调、关键接口与恢复](docs/integration.md)
- [部署、依赖与切换](../enjoy-rent/docs/micro/部署与恢复.md)
- [网关 OpenAPI](../enjoy-rent/docs/micro/enjoyrent-gateway.openapi.json)
- [本轮验收结果](../EnjoyRent微服务改造/改造说明与验收结果.md)

## 独立离线演示

演示的房源、路线和预约为模拟数据。可以先说「滨江整租，月租不超 3500 元，到江陵路站通勤不超过 35 分钟」，再说「上限改成 3200 元，比较前两套」。只有点击「确认申请」才会提交模拟预约。

![离线演示按月租和通勤时间筛选滨江整租](docs/rentagent-preview.png)

Windows 需要 Python 3.11 或 3.12、Node 22.18 及以上版本和 npm。独立使用时从本仓根目录执行 `.\start.cmd`，首次启动安装依赖并构建前端，之后可离线运行。默认地址为 [8018](http://127.0.0.1:8018/)，使用 `.\stop.cmd` 停止自己启动的演示。端口已有其他服务时先核对归属，不要按端口终止进程。

- 站内模式首次安装依赖用 `.\setup.cmd --vectors`。已有工作环境无需重新安装。独立演示支持 `.\start-docker.cmd --tag release`，其 [Compose](compose.yaml) 只提供离线样本、专用 MySQL、Redis 与 Nginx。请在没有现存同名资源冲突的演示环境使用。
- 默认演示向量使用本地哈希和余弦检索。平台强制校验 Standalone 环境、账号与集合。历史 Lite 文件留存供恢复，启动不读取旧 `rent.db`。
- 独立演示的 `start-cloud.cmd` 和带 `--live` 或 `--cloud` 的评测会使用外部接口。运行前核对目标和密钥。它们与 HK 的站内服务独立。
