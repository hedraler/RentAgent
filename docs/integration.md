# 在享租客里使用 AI 找房

登录享租客后从「找房」进入 `/agent`，可查找历史、比较原卡片、打开单元详情和确认预约。[共享对话组件](../web/src/Conversation.vue)由平台用户端直接编译。两个仓库应放在同一父目录。独立演示使用模拟身份和库存，不能接入站内流量。

## PostgreSQL 接入

[操作手册](../../enjoy-rent/docs/micro/PostgreSQL与服务治理.md)包含双实例、停写快照、向量回填及恢复方法。原部署仍可使用下面的 SQLite / Milvus 路径。选择 `RENT_AGENT_POSTGRES_URL` 后，Agent 仅连接自己的 `ms_<环境>_agent`，由 [pg_storage](../backend/pg_storage.py) 独立安装或导入同环境的冻结快照。运行进程不应得到 owner 凭证。

每个 FastAPI 进程启动一个 [Psycopg 连接池](https://www.psycopg.org/psycopg3/docs/api/pool.html)。`RENT_AGENT_PG_POOL_SIZE` 默认为 6，可取 1 到 64。池最少维持 1 条连接，最多允许两倍于池上限的请求等待，借用最多等待 2 秒。耗尽时返回 503，先检查事务和数据库负载。多进程部署按进程数累加上限，预留发布与维护连接。导入和核验进程使用独立短连接。

`RENT_PLATFORM_VECTORS` 支持 `milvus`、`shadow`、`pgvector`、`off`。影子模式复用查询向量，记录两路结果的交集，展示仍采用 Milvus。pgvector 由 search 查询，助手不直接访问 search 数据库。向量后端与模型开关独立。新文档由受限 [pg_job](../backend/retrieval/pg_job.py) 处理，默认仅复用已有缓存，未授权时不会补发模型请求。

启用 `pgvector` 后可用 `RENT_PGVECTOR_PERCENT` 指定 5、25 或 100，缺省为 100。5 和 25 需要同时配置已追平的 Milvus 对照组。Agent 只用网关已验证的账号和当前环境做稳定分组，跨会话和扩副本时保持一致。区域与向量召回共用分组，不接受客户端指定分组。PG 组查询异常时只保留 ES 及权威核验，禁止在另一后端再次调用模型。平台委托失效时停止访问受限接口。百分比只控制展示流量。

## 运行位置

| 环境 | 用户端 | 网关 | Agent 回环端口 | 身份与向量库 |
|---|---|---|---|---|
| 开发 | [站内助手](http://127.0.0.1:24131/agent) | [健康](http://127.0.0.1:24100/api/agent/v1/health) | 24108 | dev 密钥与 `erms_dev` |
| 复验 | [站内助手](http://127.0.0.1:24231/agent) | [健康](http://127.0.0.1:24200/api/agent/v1/health) | 24208 | test 密钥与 `erms_test` |
| 独立演示 | [离线版](http://127.0.0.1:8018/) | 无 | 8018 | demo、模拟预约、独立存储 |

已部署的主机从两仓的父目录启动。首次安装依赖、离线构建及完整恢复见[部署与恢复](../../enjoy-rent/docs/micro/部署与恢复.md)。不要用 `setup.cmd` 覆写正在使用的环境。

```powershell
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Preflight
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Start -Environment dev -SkipBuild
.\enjoy-rent\infra\scripts\Start-Assistant.ps1 -Status -WithFrontend
.\enjoy-rent\infra\scripts\Start-Assistant.ps1 -Restart
```

`Start` 已包含 Agent。网关已运行时可独立执行 `Start-Assistant.ps1`，使用 `-WithFrontend` 一并管理用户端，`-TestDatabase` 选 test，`-Stop` 停止所选进程。停助手期间，普通搜索、私信和订单继续运行。脚本验证部署身份、PID、创建时间、可执行文件和实例标签。旧端口不会被接管。

## 身份与请求顺序

1. 浏览器同源访问 `/api/agent/v1`。网关校验访问令牌、用途、签发者、受众和时效，用户服务核验 Redis 会话与最新账号角色。外部提供的内部身份头被清除。刷新令牌仅在平台刷新和退出时使用。
2. 网关签发短时、限定目标和操作的委托。Agent [本地验签](../backend/delegation.py)，以核验出的平台用户编号读取自己的会话、偏好和操作。不会为重复认证调用 `/api/me`。前端主动取资料仍使用该接口。访问令牌和委托均不得进入日志、图节点输入、历史或模型输入。
3. [平台检索器](../backend/retrieval/platform.py)从显式条件构造搜索，向网关请求 ES 关键词候选。启用云服务时对由找房条件生成的检索词做向量化，通过配置好的向量后端召回，按稳定单元号合并去重，批量核对权威可租状态、租金、版本、产权与硬条件，重排后保留明确排序。换一批排除已看过的候选。查询不会写浏览或推广触达。遇到权限、库存或平台故障会说明原因。
4. SSE 按帧送达。每轮最多三套，历史按该轮快照和原顺序展示。比较或预约使用 `messageId + unitId`，不会通过卡片序号猜测对象。详情使用平台单元路径，回到对话时保留会话。旧消息缺少可靠快照时保留原文。
5. 预览核验原单元、价格、版本、时段与已有预约。按服务器窗口选择 15 分钟后至 60 天内的时间，10 分钟有效的确认卡仅保存在本人草稿中。本人确认后，[操作记录](../backend/booking/platform.py)先持久化意图与原号，再调用交易服务。超时、202 或断流时先按原号查单，查询不会补发写入。确认无记录且草稿仍有效时才可按原号重试。房东接受后有 15 分钟支付 50 元模拟预约款。改约、支付和取消沿用平台订单。
6. 每个客户端请求有网关 `X-Request-ID`，流式回答有 `runId`。Agent 日志以 `request`、`child`、`callback` 连接独立回调。回调重新核验登录状态与权限，只有确认草稿的作用域可以提交订单。详见[排障与复验](../../enjoy-rent/docs/micro/排障与复验.md)。

## 平台回调与公开快照

下列路径的共同前缀为 `/api/rent-assistant`，网关全量契约见 [OpenAPI](../../enjoy-rent/docs/micro/enjoyrent-gateway.openapi.json)。对话接口见[接入版](openapi-enjoyrent.json)与[独立版](openapi.json)。

| 请求 | 调用与约束 |
|---|---|
| `GET /inventory?after=0` | 已登录用户可见的单元。房源服务在同一事务内返回游标与快照，每次最多 100 个单元号。空页仍可能有 next。 |
| `GET /public-index?after=0` | 仅管理员索引任务可用。保留撤回单元号和版本，不含旧正文。与普通用户查询分开。 |
| `POST /candidates` | 仅限经网关校验的 Agent 委托。ES 可租库存不要求有推广帖，单批最多 200 个。 |
| `GET /vector-context` | 仅 Agent 委托。读取当前代、模型、模板与可见区域，客户端短缓存。 |
| `POST /vector-candidates` | 仅 Agent 委托。使用同一查询向量、硬条件及候选 ID，返回版本和文档键。代冲突刷新上下文后最多再试一次。 |
| `POST /units/check` | 最多 20 个不同编号，按输入顺序返回 AVAILABLE、RENTED、OFFLINE。 |
| `GET /window` 与 `POST /preview` | 时间范围、费用与只读预检。 |
| `POST /bookings` | 房源服务版本裁决，平台与 AI 复用交易预约业务键。约看本身不会独占出租单元。 |
| `GET /bookings/{requestId}` | 只查本人原请求号，区分暂无记录、已有订单和暂时无法核验。 |

## 存储、向量和外部接口

- 原 SQLite 配置下，[启动器](../run_enjoy.py)使用 `enjoy-rent/.local/ms-261218/<环境>/agent`。账号历史、操作和确认状态在 `enjoyrent-<网关地址摘要>/assistant.sqlite3`，共享公开向量进度在 `public-index/public-vectors.sqlite3`。账号库与索引库都要备份。Agent 无平台业务库账号。不要把其他环境的数据库、确认材料或历史复制到当前身份空间。
- HK 使用 `RENT_SOURCE=enjoyrent`、`RENT_PARSER=local`、`RENT_PLATFORM_VECTORS=pgvector`、`RENT_PGVECTOR_PERCENT=100`。`er cloud on` 使 `RENT_VECTORS=cloud` 和 `RENT_RERANK=1` 生效。`er cloud off` 关闭这两项。两种模式都关闭站内通勤地图和外部追踪。独立演示可离线使用本地词法重排。
- [投影实现](../backend/retrieval/projection.py)对环境、模型、维度、模板、单元与内容摘要做区分。按主键游标分批同步，未改正文复用已核实向量。恢复时先检查已完成页、写入租约、目标集合与缓存，模型或维度变更时生成新集合，核对完整性再切换。公开索引不包含个人偏好、对话或凭证。
- 查询只发送由显式找房条件构造的检索词和公开房源摘要。启用模型后，查询向量为 1024 维。明确租金排序时跳过重排。供应商拒绝、超时或不可用时检查该轮的降级标志和平台核验结果。不要把离线或回放结果计为云端成功。
- `backend.retrieval.job` 与 `pg_job` 是独立索引任务。只有明确配置 `RENT_INDEX_DOCUMENTS=1` 并满足相应任务的权限要求，才可请求生成公开文档向量。日常服务与查询均不自动重建。不要把令牌写入参数和报告。
- `er cloud status`、`er map status` 和 `er check` 用于 HK 核验。`GET /api/agent/v1/health` 中 `vectors`、`index.engine` 和 `index.rerank` 表示运行配置。pgvector 的 `index.ready` 取决于最近获取的上下文，空闲时可能为假。实际调用还需核对本轮的 `retrieval`、`usage` 和 `degraded`。API 配额和费用由服务商管理。

## 隔离环境复验

以下为 Windows 隔离测试流程，从两仓父目录执行。在目标环境先确认 `vectors=offline`，确保测试不访问真实模型。测试会保留业务审计记录。

```powershell
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Verify -Environment dev -Suite agent,live,contracts
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Switch -Environment test -SkipBuild
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Verify -Environment test -Suite journeys
.\enjoy-rent\infra\scripts\EnjoyRent.ps1 Switch -Environment dev -SkipBuild
```

专用的 Agent 浏览器、跨设备、预约恢复、回放压力与故障测试见[复验表](../../EnjoyRent微服务改造/专项验收记录.md)。同一时刻只对一套专属环境做停机或回放。历史的云评测、Compose 记录和 Lite 数据用于比较，不能据此判断当前平台可用性。
