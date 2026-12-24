# RentAgent 数据库设计

享租客模式使用独立的 `runtime/enjoyrent-<上游地址摘要>/assistant.sqlite3` 存放助手数据，按平台核验的用户编号隔离。库存、出租状态和订单仍由 Spring 管理的享租客 MySQL 提供，助手不直接访问该数据库。详见[接入说明](integration.md)。

演示版有三类持久数据。业务库负责恢复会话和模拟申请，独立的 SQLite 账本记录云调用，检索目录保存公开资料的版本和索引。Redis 只用于候选顺序、路线缓存和限流。各存储之间没有分布式事务。

## 存储位置与恢复边界

| 数据 | 本机默认与可选配置 | 丢失后的处理 |
| --- | --- | --- |
| 业务库 | `RENT_RUNTIME` 默认指向项目的 `runtime`，库文件为其下的 `demo.sqlite3`。配置 `RENT_MYSQL_URL` 后九张表全部使用 MySQL。显式传入 `create_app(path)` 时优先使用该路径或连接串。 | 重启可沿用原库。丢库只能从一致备份恢复，切换连接不会迁移数据，MySQL 故障也不会自动改写 SQLite。 |
| 云用量 | `RENT_LEDGER` 默认是项目下的 `runtime/api-usage.sqlite3`，独立于 `RENT_RUNTIME` 和业务库选型。 | 重启仍计算未结算预留。丢失或回滚后须先核对服务商用量，不能用空账本继续计费。 |
| 公开资料 | 运行目录的 `index/manifest.sqlite3`，即使启用 MySQL 也保留。 | 演示可从完整的房源与规则样本重建。仅有增量时须保留最新版本、删除标记和可重放的上游变更。 |
| 检索与缓存 | MySQL 全文表、可选 Milvus Lite 文件 `index/rent.db`、向量缓存、可选 `RENT_REDIS_URL`。 | 索引和路线可重新计算，云向量重建可能再次计费。限流计数丢失后从头累计。 |

[Compose](../compose.yaml) 将 MySQL 8.4 数据保存在 `mysql` 卷，将 API 的 `/app/runtime` 保存在 `state` 卷。Redis 7.4 禁用快照和 AOF，采用 96 MB 的 `allkeys-lru` 淘汰策略。卷可跨容器重启保留，仍需单独备份。追踪文件 `traces.jsonl` 与 `booking-traces.jsonl` 会轮转，不能用于恢复业务或结算。

## 业务实体和字段

下图为应用维护的逻辑关系。[建表代码](../backend/storage.py) 只声明主键与唯一键，没有外键或级联删除。图中的 `tenant` 是用于隔离数据的计算值，没有对应的账号表。历史申请可能没有配套的操作行。

```mermaid
erDiagram
    tenant ||--o{ sessions : "设备与模拟身份"
    tenant ||--o{ preferences : "owner"
    sessions ||--o| session_history : "按本人搜索"
    sessions ||--o{ turns : "sid"
    sessions ||--o| active_runs : "sid"
    sessions ||--o{ booking_ops : "sid"
    sessions ||--o{ bookings : "sid"
    sessions ||--o{ booking_history : "sid"
    booking_ops ||--o| booking_holds : "id"
    booking_ops |o--o| bookings : "request_id 对应 id"
    booking_ops |o--o| booking_history : "request_id 对应 id"
```

[身份逻辑](../backend/identity.py) 使用设备 Cookie `ra_device`。读取会话按 `id + owner` 匹配，存在激活身份 Cookie 时还要核对 `state.profile`。其他表的租客键由服务端拼接设备值和“甲”或“乙”。同一租客可以跨会话读取偏好和日历。浏览器切换身份会使用各自保存的设备值。Cookie 有效期为 7 天，丢失后没有账号找回机制。

下表按实际列顺序列出字段。`V(n)` 表示 `VARCHAR(n)`，主键记为 PK，唯一键记为 UK。JSON 均由应用序列化到文本列。

| 表 | 字段和类型 | 键与用途 |
| --- | --- | --- |
| `sessions` | `id V(64), owner V(192), state LONGTEXT` | PK `id`。状态含身份、筛选、候选、完整的消息序列和各轮有序卡片、会话版本、列表版本、当前草稿与回执。 |
| `session_history` | `sid V(64), owner V(192), profile V(24), title V(128), body LONGTEXT, touched BIGINT` | PK `sid`。索引 `by_owner(owner,profile,touched)`。标题取首问的前 36 个字符，正文可搜房源名。历史迁移只回填缺失项，旧记录无时间时用 0，空标题不展示。 |
| `turns` | `sid V(64), msgid V(64), text TEXT, action V(128)` | PK `(sid,msgid)`。新消息仅保存会话号、消息号和原文合成的 SHA-256 摘要以及动作。兼容旧库的原文记录。 |
| `active_runs` | `sid V(64), run_id V(64), msgid V(64), expires_at BIGINT` | PK `sid`。到期时间为 Unix 秒，默认租期 60 秒。 |
| `preferences` | `owner V(192), pref_key V(64), pref_value TEXT, version BIGINT` | PK `(owner,pref_key)`。删除后值为 SQL NULL，保留递增版本。 |
| `booking_ops` | `id V(64), request_id V(64), sid V(64), owner V(192), token_hash V(64), snapshot TEXT, checkpoint LONGTEXT, status V(32), detail TEXT` | PK `id` 即草稿号，UK `request_id`。保存令牌摘要、预览快照、可空的审批检查点、操作状态和结果。 |
| `booking_holds` | `id V(64), owner V(192), unit V(64), slot V(48)` | PK `id` 即操作号。确认后暂占时段，结果明确时释放。 |
| `bookings` | `id V(64), owner V(192), sid V(64), unit V(64), slot V(48), result TEXT` | 新记录 PK `id` 为业务请求号。回执编号是 `result.id`，另存业务状态和预览摘要 `snapshotHash`。 |
| `booking_history` | `id V(64), owner V(192), sid V(64), unit V(64), slot V(48), result TEXT` | PK `id` 沿用原业务请求号。保留撤回、取消、房东拒绝后的回执，不设时段唯一键。 |

占位表和申请表**各自**有两个 UK，分别为 `(unit,slot)` 和 `(owner,slot)`。前者限制单元容量，后者限制本人冲突。跨表检查由[模拟预约服务](../backend/booking/provider.py)完成。时段按上海时间的字符串精确匹配，无法处理不同时长的区间重叠。

## 事务、并发和幂等

- **隔离。** 每次事务单独连接。SQLite 用 `BEGIN IMMEDIATE`，包括读取会话的事务，同库写者串行。MySQL 业务表采用 InnoDB 和 `utf8mb4_0900_bin`，事务采用 `READ COMMITTED`，关键行使用 `SELECT ... FOR UPDATE`。异常时回滚。初始化使用 `CREATE TABLE IF NOT EXISTS`，不会自动调整旧列或补齐约束。
- **锁顺序。** 已有会话的变更先锁 `sessions`。只有操作号时，先普通查询定位 `sid`，再依次锁会话和 `booking_ops` 并核对租客。确认时检查执行租约，再插入占位。预览在会话锁下先查租约再建操作。同一会话由首把锁串行化，不同会话争用同一时段由唯一键裁决。
- **对话。** [运行入口](../backend/app.py)先核对版本和消息号并提交租约，在事务外执行模型与 MCP。提交时重读会话版本，按会话、运行号、消息号删除本轮租约，与偏好变更、写入 `turns`、更新会话一并提交。过期租约在下一次检查时清理，被替换的旧任务无法提交。同号同文返回当前视图，同号异文返回 409。未保存完整 SSE 事件流。
- **偏好。** 写入前先确保键存在，再锁行并比对版本。未设置或已删除的键对外接受版本 0，新值沿用库内序号递增。删除偏好不会清除历史对话里的原文。
- **预约。** [确认流程](../backend/booking/service.py)先持久化 `WAITING` 和 [LangGraph 暂停点](../backend/booking/workflow.py)，仅显式确认后复核 10 分钟有效期、令牌、版本、费用和时段，提交占位及 `SUBMITTING`。下一事务按原请求号查单，仅明确无记录时才允许确认请求恢复并提交。模拟申请先落库，之后另开事务保存回执。这样即使两次提交之间断线，仍可按原号找回结果。
- **恢复。** 查单可以更新本地状态，不创建新申请。结果不明时保留 `VERIFYING`、占位和检查点。查明确无申请且草稿有效时才提示原号重试。终态清理检查点，完成或拒绝时释放占位。`COMPLETED` 表示已取得业务回执，房东决定见 `booking.status`。详见[预约时序与故障用例](booking.md)。
- **撤回。** 跨会话撤回先以普通读校验调用会话、定位本人的申请，再锁原会话、对应操作和活跃申请。只锁一条会话，避免两个会话互相等待。撤回在一个事务内写入历史、移出活跃库存、释放残余占位并同步原操作与相关回执。查询日历和请求号均覆盖活跃与历史两表，旧确认重放沿用原号。

## 检索、缓存与账本

| 位置 | 字段或键 | 更新与降级 |
| --- | --- | --- |
| SQLite `units` | `id TEXT PK, revision INTEGER, digest TEXT, original TEXT` | 只保留公开字段或删除标记。忽略旧版本，同版本删除优先。规则来自 `fixtures/rules.json`，按生效期和版本选择。 |
| SQLite `embeddings` | `key TEXT PK, data BLOB` | 键为模型、维度和输入文本的 SHA-256。每条云文档向量为 1024 个小端 float32，本地哈希向量在内存计算。 |
| MySQL `rent_retrieval_<路径摘要前16位>` | `doc_key CHAR(64) PK, content TEXT` | 同一库中的可重建全文表，使用 ngram。未启用、同步或检索报错时用本地 BM25。此降级只覆盖检索。 |
| Milvus Lite `rent_{units或rules}_<配置摘要>` | `id VARCHAR(64) PK, vector FLOAT_VECTOR(1024)` | FLAT 余弦检索。未启用时在内存计算余弦。向量通路故障时保留关键词结果并补入合格候选，重排失败沿用融合排名。 |
| Redis `candidates` | 会话摘要、查询、候选文档版本和检索配置映射到公开单元编号顺序 | 有效 60 秒。仅完整无降级的 2–20 项排序可写入。命中后重新调用 MCP 验证租金与可租状态。 |
| Redis `routes` | 单元、版本、终点、出行条件和方式映射到 `revision, minutes, routeCheckedAt` | 有效 300 秒。优先使用会话内有效路线，缓存未命中时调用路线工具。 |
| Redis `runs` | 租客键与分钟桶映射到整数 | Lua 原子计数，首次设置 65 秒过期。默认每分钟 60 轮。不可用时退到单进程内最多 2048 个计数器，跨进程限额不再统一。 |
| SQLite `usage` | `id TEXT PK, run_id TEXT, started REAL, model TEXT, kind TEXT, reserved INTEGER, cost INTEGER, input_tokens INTEGER, output_tokens INTEGER, status TEXT, ms REAL` | 每次尝试单独记账。以千万分之一元为单位，用 `BEGIN IMMEDIATE` 汇总成本和预留并先扣预算，调用后凭用量结算，缺失回执保留预留。代码上限为每份账本 10 元。 |

[检索索引](../backend/retrieval/index.py)的文档键由索引版本、类型、内容摘要和文本生成。命中仍需按当前清单过滤，预约另行核验库存。[Redis](../backend/cache.py) 的实际键为 `rentagent:demo:v1:<类别>:<摘要>`，摘要包含 `RENT_CACHE_SCOPE` 和上述键参数。Redis 不保存预约凭据、检查点或用量账本。[云网关](../backend/cloud.py)的用量行不含请求正文。

## 备份和复核

[独立恢复脚本](../deploy/restore_drill.py)针对测试栈九张业务表，另起无网络的临时 MySQL，在导入前后核验结构、字符集、排序规则、行数和非空表逐行摘要。见[演练说明](restore-drill.md)与[原八张表的实测记录](../reports/restore.json)。空表仅能验证结构和计数。全文索引、向量索引、Windows 用量账本、配置和浏览器身份均不在这个逻辑导出的范围内。可用的完整备份需按[部署与回退](deployment.md)另行建立。

## 接入前需要解决的问题

1. **库存与对账。** 外部注入的关闭状态在下次查日历、查单或核验时段时归档。[后台对账](../backend/booking/recovery.py)在服务启动时及此后约每分钟扫描 `SUBMITTING` 和 `VERIFYING` 操作，包括已归档且占位已释放的记录，按原请求号只查不提交。模拟业务明确无记录且确认失效时才撤销占位。查不到确定结果时保持核对中，避免重复分配。真实服务需在业务状态变更时同步释放容量，按原号核对未知结果，避免按超时直接放号。远程查单和提交须移出本地事务，由业务端原子核验容量与幂等。
2. **身份与留存。** 演示 Cookie 不能证明真实账号身份。`booking_ops` 存令牌摘要，但恢复卡片所需的明文令牌在 `sessions.state`，`turns.text` 新写入已改为摘要，旧记录与 `sessions.state` 尚无自动清理期限。新版本保留各轮历史，使用正则遮盖常见手机号、门牌和凭据，不能代替正式隐私策略。接入版已复用平台登录，生产部署前仍需限制库和备份访问、制定留存与清理规则。
3. **多实例与升级。** 清单按单写者设计，进程锁不能协调多个实例。独立账本会分别计算预算。扩容前需统一索引写入与变更水位、集中预算，增加数据库迁移并验证旧检查点能否恢复。版本升级与故障切换的验收条件见[接入计划](integration.md)。
