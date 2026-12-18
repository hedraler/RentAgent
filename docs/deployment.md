# RentAgent 部署、迁移与回退

**当前范围是 Windows 本机离线演示。** 香港 4 核 8 GB 主机是待评估的目标，尚未验证容量、网络、备份恢复或与享租客同机运行的影响。下文的服务器步骤是后续方案。现阶段只使用虚构信息，保留 `RENT_SOURCE=demo`。享租客的本地联调使用单独的 `run_enjoy.py` 启动器及 `RENT_SOURCE=enjoyrent`，见[接入文档](integration.md)。未识别的来源拒绝业务访问。

## 选择本机环境

在项目根目录使用 PowerShell。原生版和默认容器版共用默认端口，切换前先停原来的服务。首次安装、拉镜像和构建可能需要联网。离线指演示过程使用本地解析、检索和样例路线。

| 用途 | 入口和停止方式 | 绑定与数据 |
| --- | --- | --- |
| 快速演示 | [start.cmd](../start.cmd) 和 [stop.cmd](../stop.cmd) | `127.0.0.1:8018`，业务库为 `runtime/demo.sqlite3` |
| 完整容器演示 | [start-docker.cmd](../start-docker.cmd) 和 [stop-docker.cmd](../stop-docker.cmd) | 项目 `rent-agent`，默认仅发布 `127.0.0.1:8018`，使用独立的 MySQL 和 API 状态卷 |
| 故障与负载测试 | [manage.py](../deploy/manage.py) 加 `--dev --tag check` | 项目 `rentagent-check`，本机 Web 端口 18028，[测试覆盖文件](../deploy/compose.dev.yaml)另发布回环端口 33318 和 36318 供 MySQL 和 Redis 使用 |

容器操作需要 Docker Desktop 的 Linux 引擎和支持 `up --wait` 的 Compose。管理脚本固定连接本机引擎。默认项目使用 `runtime/stack.env`，测试项目使用 `runtime/compose.env`。限制文件访问权限，单独加密保管，禁止把展开的 Compose 配置、容器环境或连接串贴进报告。

**已有卷但对应文件丢失时，先恢复原配置。** 首次运行 `init`、`up`、`rebuild` 或 `db --dev` 时，脚本会在配置缺失的情况下核对本机卷名和项目标签。发现本项目的 MySQL 卷、状态卷或其他带项目标签的卷，或无法查询 Docker 时，脚本会退出。确认无相关卷才会创建配置。`--port` 只在初次初始化时生效。`check`、`status`、`stop` 和 `rollback` 均要求已有配置。还原备份时先配对凭据和卷，禁止并行初始化。

默认项目可按以下顺序分步启动。示例使用已安装在项目内的 Python 虚拟环境。如果只装了 Python 而未使用 `setup.cmd`，可把示例中的 `.\.venv\Scripts\python.exe` 换为本机 Python 3.11 或 3.12 的实际路径。每步成功再执行下一步。`check` 只静默校验配置，`rebuild` 会构建并启动，`stop` 会保留数据卷。

```powershell
.\.venv\Scripts\python.exe deploy\manage.py init
.\.venv\Scripts\python.exe deploy\manage.py check
.\.venv\Scripts\python.exe deploy\manage.py rebuild
.\.venv\Scripts\python.exe deploy\manage.py status
Invoke-RestMethod http://127.0.0.1:8018/api/agent/v1/health
```

核对四个容器均健康。默认容器版应返回 `service=RentAgent`、`mode=demo`、`parser=local`、`vectors=offline`、`storage=mysql`、`cache=redis`、`mcp=stdio`、`routes=sample`、`langfuse=false`，且 `index.degraded` 为空。原生版默认使用 SQLite 和进程内缓存。核对 `appSha256` 时按[指纹算法](../backend/revision.py)计算，它只覆盖后端 Python 文件和样例 JSON，前端和基础镜像需另核对。

## Windows 独立演练

仅在可中断的测试项目中运行。先用 [setup.cmd](../setup.cmd) 准备开发依赖。保持 18028 端口与 `check` 镜像标签，停掉共用测试数据库的其他进程，包括 `start.cmd --stack`。以下命令按行执行，每次只做一项演练。

```powershell
.\.venv\Scripts\python.exe deploy\manage.py rebuild --dev --tag check
.\.venv\Scripts\python.exe -m evals.load --preflight
.\.venv\Scripts\python.exe -m evals.deployment --test-stack
.\.venv\Scripts\python.exe -u -m evals.load
.\.venv\Scripts\python.exe -B deploy\restore_drill.py
.\.venv\Scripts\python.exe deploy\manage.py stop --dev --tag check
```

| 步骤 | 影响和验收依据 |
| --- | --- |
| [故障演练](../evals/deployment.py) | 写入模拟申请并撤回，重启 API，短暂停 Redis 和 MySQL，关闭再恢复重排。核对[本次部署报告](../reports/deployment.json)的时间、镜像、`complete=true` 和各项 `ok`。检查草稿恢复、重复确认只有一笔、撤回释放时段、Redis 降级、MySQL 故障返回 503 及恢复后历史仍在。 |
| [低并发测量](load-method.md) | `--preflight` 检查运行环境。完整测量会写入模拟数据。对照[负载摘要](../reports/load.md)与[原始记录](../reports/load.json)的起止时间、失败和降级数。当前脚本要求 `complete=true` 和 `passed=true`，后者还检查时段释放和资源采样等。重放确认的耗时无法代表新增订单吞吐量。 |
| [恢复演练](restore-drill.md) | 确保源库静止，脚本将八张表导入隔离的临时 MySQL，结束后清理。要求退出码为零、[本次恢复报告](../reports/restore.json)中 `ok=true` 且 `cleanup=REMOVED`。这一步不保留备份文件。 |

中断后先核对项目状态、占用时段和临时实例，再决定是否重试。报告路径会复用，旧报告不能证明新一轮通过。故障脚本只覆盖重排开关回退。另有下方的独立旧版镜像往返实测。数据库迁移和整机恢复仍需另行演练。

单独验证管理脚本和恢复逻辑可运行以下[离线测试](../tests/test_manage.py)。测试使用临时目录和模拟的 Docker 响应，无需启动容器。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_manage.py tests/test_restore_drill.py
```

## 香港 4 核 8 GB 私有演示方案

获得部署授权后，先在隔离环境复核资源和版本。若拟与享租客同机，先取得原服务的高峰 CPU、可用内存、换页、磁盘余量、I/O 延迟及接口耗时基线。资源余量未知时暂缓同机发布。使用独立项目、网络、卷、数据库账号、端口和访问域名，禁止挂载其他业务目录或复用业务凭据。

1. **资源预算。** [Compose](../compose.yaml) 中 API 内存上限 2304 MiB、CPU 配额 2 核，MySQL 1024 MiB、Redis 160 MiB、Web 96 MiB。内存上限合计 3584 MiB。其他三个容器未设置 CPU 配额。另为系统、容器引擎、代理、同机服务及备份预留空间。提前构建镜像，避免在目标机上安装依赖和编译前端。
2. **保持单实例。** [API 镜像](../Dockerfile)启动一个 Uvicorn worker，应用同时执行最多两个对话任务。索引清单采用单写者，云用量按本地账本核算。未统一索引写入、预算和恢复协调前，保持单个 API 实例。不要让新旧版本同时写同一状态卷。
3. **入口隔离。** 保持 Web 仅绑定主机回环地址。由同机入口代理接入受限网络、访问授权和 HTTPS，启用 `RENT_SECURE_COOKIE=1`。仅允许约定域名，保留外部 Host 和端口，验证同源 POST。沿用[内层 Nginx](../deploy/nginx.conf)对 SSE 关闭缓冲、缓存和压缩的设置，复核各层超时与流式首帧。限制健康详情和接口描述的访问。禁止发布测试数据库端口。
4. **隔离密钥和外发。** 使用专用运行账号，限制 Docker 管理权限。日志只保留路由模板、状态、耗时和脱敏标识。禁记 Cookie、正文、令牌、完整路径和模型凭据。默认拒绝非必要外联。[云覆盖文件](../deploy/compose.cloud.yaml)未被管理脚本加载。启用前另审传输范围、地域、专用单密钥文件、`RENT_MODEL_ENV`、`RENT_BUDGET_CNY` 及历史支出。不同账本不会共享额度。[地图能力](amap.md)与 [Langfuse 本地复核](langfuse.md)均不能证明线上路线和 Langfuse Cloud 已接通。

## 迁移与可核验备份

首次私有演示建议使用空库和版本一致的样例。切换连接不会把 Windows SQLite 搬进 MySQL。确需保留 SQLite 历史时，先在副本上设计字段转换、主键保留、唯一约束冲突处理及逐行校验，独立验收后再迁移。当前仓库没有自动转换工具。换域名后原设备 Cookie 也无法直接恢复会话归属。

对已有 MySQL 环境，发布前先约定可接受的数据丢失窗口和恢复时间，按窗口安排定期备份和恢复抽查。以下步骤需要另行建立运维流程。

1. **冻结写入。** 在入口暂停新请求，等在途任务结束，记录待核对操作，停 API 及其他写入方，阻止[后台对账](../backend/booking/recovery.py)继续更新。记录 UTC 截止时间、版本、表结构和数据水位。保留原卷，禁止清卷后重建。
2. **保存同一批次的数据。** 参照[数据库说明](database.md)，对八张 InnoDB 业务表做一致性逻辑导出，包含建表语句、索引和数据。同步保存停写后的 `state` 卷所需文件，包括索引清单、删除标记和已有用量账本。保留对应样例、规则版本与增量来源。完整来源可重建全文表和向量索引。Redis 缓存可以冷启动，限流计数会重置。若要求时间点恢复，还要归档连续的 MySQL 二进制日志并验证回放位置。
3. **校验和保管。** 趁源库仍停写，留存各表的结构、字符集、行数和按主键汇总的内容摘要。记录备份编号、时间、版本、加密后各文件的字节数与 SHA-256。异机保存密文，将受保护的校验清单与解密凭据分开保管，按已定期限清理。备份中可能含消息和确认令牌。只向报告写检查结果。
4. **从存档试恢复。** 从异机副本取回并核验文件摘要，解密到隔离环境，恢复到空 MySQL 和独立状态卷。先禁止启动 API。按[演练校验方法](restore-drill.md)逐表比对结构、字符集、行数和按主键汇总的内容摘要。空表单列。核验 SQLite 完整性、版本水位及账本预留。恢复脚本只处理本机测试库，无法直接读取这些存档。
5. **核准切换。** 检查租客归属、占位、历史申请和待核对操作，再隔离启动同版本 API，复测查单和已保存草稿。记录从取回到业务可用的实际用时及最后恢复时间点，超出目标或有差异就暂停切换。旧账本恢复后先与服务商对账，未核清前保持付费功能关闭。

## 发布、预警与回退

发布前归档新旧两套 Web 和 API 镜像、镜像摘要、基础服务版本、配置版本及迁移记录。[建表逻辑](../backend/storage.py)只在表不存在时创建，旧列、约束与已保存检查点需要单独验证。先在恢复副本测试迁移，再验证旧应用能否读取升级后的数据。当前 `manage.py up --tag` 按标签启动，缺镜像时可能构建。服务器发布流程需另外固定镜像摘要、禁止现场构建并校验实际运行版本。

在维护窗口停旧 API，完成备份与必要的迁移，再启动已核验版本。先限制在测试人员范围内，核对健康字段、浏览器 Cookie、SSE 连续事件和完成帧、样例路线、规则引用及甲乙隔离。模拟申请的预览、确认、重放、查单与撤回在专用测试数据上验收。核实无意外外联、付费和同机服务退化后再逐步放开授权名单。

下表是待配置的监控规则。上线前用目标机基线设定阈值、持续窗口、通知对象和升级路径，安排一次告警送达演练。

| 信号 | 处置 |
| --- | --- |
| 健康探测失败、503、MySQL 不可用、实例重启或 OOM | 暂停放量，检查数据库与资源。保持写入关闭，禁止切到 SQLite 或样例数据承接原业务。 |
| `cache=local`、`mcp=reconnecting`、索引降级、SSE 断流或 P95 延迟升高 | 即使健康接口返回 200 也要排查。对照[脱敏追踪](../backend/telemetry.py)、任务失败率、限流、CPU、可用内存、换页和磁盘延迟。若影响同机业务，先撤下 Agent 入口并停其负载。 |
| `SUBMITTING` 或 `VERIFYING` 积压、重复回执、跨租客访问异常 | 立即暂停相关写入，按原请求号核对并保留未知结果的占位。禁止盲目补发。身份异常时同时隔离入口。 |
| 备份逾期、摘要不符、恢复失败、磁盘空间不足、预算或未结算预留异常 | 阻止升级，保留最近可恢复副本，核对存储和账本。费用异常时关闭外部付费调用。 |

若只需停用重排，可在默认本机演示项目使用 `.\.venv\Scripts\python.exe deploy\manage.py up --no-rerank`，恢复时执行 `.\.venv\Scripts\python.exe deploy\manage.py up`。两步都默认使用 `dev` 标签，使用其他版本时需在两步中指定相同的 `--tag`。

### 本机镜像回退

为每次构建指定独立标签，保留旧镜像。发布前用下列命令记录默认项目正在运行的两个应用镜像 ID，连同对应的 `--tag` 存入发布记录。回退后重复执行并逐项比对。这是 Docker 本地完整镜像 ID，格式为 `sha256:` 后接 64 位小写十六进制字符。仓库清单摘要和 `appSha256` 不能填入这些参数。

```powershell
docker --host npipe:////./pipe/dockerDesktopLinuxEngine inspect --format '{{.Name}} {{.Image}}' rent-agent-api-1 rent-agent-web-1
```

先关闭入口、备份并确认旧应用兼容当前数据库和配置，保持 MySQL、Redis 运行。用发布记录中的标签和 ID 执行回退，期间暂停其他构建和标签变更。

```powershell
$tag = Read-Host '旧版本标签'
$apiId = Read-Host '发布记录中的 API 镜像 ID'
$webId = Read-Host '发布记录中的 Web 镜像 ID'
.\.venv\Scripts\python.exe deploy\manage.py rollback --tag $tag --api-id $apiId --web-id $webId
```

`rollback` 先按标签核对两个本机镜像。缺少镜像或 ID 不符时，在调用 Compose 前退出。通过后仅对 API 和 Web 执行 `up --no-build --pull never --no-deps` 并等待健康检查。该操作沿用当前配置和卷，无法还原旧配置、数据或迁移。命令失败时可能已有部分容器更换，保持入口关闭，重新核对两个容器的镜像 ID 和健康状态。独立测试项目需要加 `--dev`，并将容器名前缀换成 `rentagent-check-`。

### 本机往返实测

[镜像切换报告](../reports/rollback.json)保存了本机镜像的完整 ID 和时间。隔离项目先创建一份月租 3200 元以内的滨江整租会话，经 Nginx 收到 3 个出租单元。随后只切换 API 与 Web，沿用同一用户和会话查询。每次都核对四个容器健康、Vue 页面、消息、列表版本与房源、租赁方式、预算和空日历，数据库与缓存实例的容器 ID 及启动时刻不变。

| 操作 | 从发出切换到完整读回 | 结果 |
| --- | ---: | --- |
| 新版切换到本机留存的旧版 | 18.30 秒 | 3 套房源与消息仍在。该旧版未返回 `appSha256`，通过两项实际镜像 ID 核对版本 |
| 恢复交付版 | 18.29 秒 | 实际 API 与 Web 镜像 ID 逐一吻合，应用指纹恢复为 `065df012`，模拟申请数仍为零 |

两版使用相同表结构。没有执行数据库迁移、生产流量切换或交易补偿。标签在后续构建时可能重新指向其他镜像，旧报告里的 ID 只适合核对原演练。若要重复演练，应提前保存两对可信且兼容的本地镜像。当前专用项目需要运行 `check` 版本，且与当前源码一致。另一个旧标签、旧 API 和 Web ID 在本机自行输入。

```powershell
$oldTag = Read-Host '备存旧标签'
$oldApi = Read-Host '备存旧版 API 完整镜像 ID'
$oldWeb = Read-Host '备存旧版 Web 完整镜像 ID'
.\.venv\Scripts\python.exe -m deploy.rollback_drill --test-stack --tag $oldTag --api-id $oldApi --web-id $oldWeb
```

[往返脚本](../deploy/rollback_drill.py)固定指向 `rentagent-check`，旧版读取失败时仍执行恢复。一旦命令未成功完成，核对 `reports/rollback.json` 的本次启动时间、`complete`、`restore`、实际运行镜像和服务健康，再决定是否放行。

另见[依赖故障记录](../reports/deployment.json)。13 项检查通过，包含 API 重启后 4.10 秒找回待确认草稿、Redis 停用再恢复、关闭重排退回 RRF、MySQL 中断期间返回 503、恢复后读回历史与全文检索。可按下列命令在没有其他作业使用验证库时复测。脚本会停启专用容器、创建并撤回一条模拟申请，覆盖原报告。

```powershell
.\.venv\Scripts\python.exe -m evals.deployment --test-stack
```

### 数据回退与放行

版本回退时先关闭入口、停写并保留故障现场。数据兼容时切回已核验的旧镜像和配置，保留最新业务库。数据不兼容时在新卷恢复发布前备份，核对并补齐切换后的有效变更，再按原请求号对账。无法确认差异就继续停写，禁止直接覆盖现库。恢复后重做健康、历史、占位、隔离和流式检查，记录时间线与未解决项。

**正式业务仍需单独放行。** 设备 Cookie 和甲乙身份只适合演示。真实登录授权、房源与路线来源、库存和费用核验、预约幂等、交易查单、隐私留存、独立停写与故障切换须按[接入计划](integration.md)逐项验证。私有演示通过后仍不能直接开放公网交易。
