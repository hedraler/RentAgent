# 本地 MySQL 备份恢复演练

这项演练验证[九张业务表](database.md)能否通过一次逻辑导出恢复到全新的 MySQL 8.4 实例。当前版本新增了历史检索表 `session_history`。演练结束后只保留脱敏报告，无法用它找回数据。长期备份、时间点恢复、业务接口重放和生产环境恢复均需单独验证。

## 上一版八张表的本机实测

[交付复测](../reports/restore.json)从专用库导出 1,442 行。恢复后八张表的结构、行数均一致。会话 276 行、对话 1,078 行、预约 12 行、预约历史 15 行、偏好 24 行、预约操作 37 行，这六张非空表的内容摘要均匹配。执行租约、预约占位两表各零行，内容校验为 `null`。从启动临时实例至清理耗时 8.594 秒。演练没有验证异地存档、增量日志、历史时点重放或密钥恢复。

[首轮](../reports/restore-first.json)与[第二轮](../reports/restore-second.json)分别暴露导出参数兼容性与导入时字符集声明重复的问题。修复后[首次成功](../reports/restore-before-final.json)核验了 831 行。[上一版](../reports/pre-delivery/restore.json)恢复 1,160 行。后续测试新增模拟记录，各次数据规模不同。

## 运行

在 Windows 项目根目录使用 Python 3.11 或 3.12。Docker Desktop 应已运行 Linux 容器，`rentagent-check` 项目的 `mysql` 服务应已启动并完成业务表初始化。请选择没有写入、迁移或压力测试的时段。脚本不会暂停业务，也不会启动或重建现有服务。

```powershell
.\.venv\Scripts\python.exe -B deploy\restore_drill.py
```

退出码为 0 且本次 [报告](../reports/restore.json) 中的 `ok` 为 `true`、`cleanup` 为 `REMOVED` 才算通过。每次运行都会更新同一路径。先核对 `startedAt` 和 `endedAt` 的 UTC 时间，避免把上次结果当作本次结果。`elapsedSeconds` 包含建库、校验与清理时间。

若只需检查脚本逻辑，可运行以下离线测试。测试模拟 Docker 命令，在临时目录生成报告，不需要启动数据库。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_restore_drill.py
```

## 演练边界

- [脚本](../deploy/restore_drill.py) 复用 [部署工具](../deploy/manage.py) 的本机 Docker 端点与环境清洗。它只接受唯一一个正在运行的 `rentagent-check` 项目常规 `mysql` 容器，要求镜像名为 `mysql:8.4`。脚本没有连接串、源库或目标库参数，不解析环境文件。
- 源端命令在容器内通过 `127.0.0.1:3306` 访问 `rent_agent`，从已有环境取得 `rent` 账号口令。用 `mysqldump --single-transaction --quick` 读取 InnoDB 快照，禁用锁表、触发器导出和删表语句。只导出 `sessions`、`session_history`、`turns`、`bookings`、`booking_history`、`active_runs`、`preferences`、`booking_ops`、`booking_holds`。不包含可重建的房源检索表、Redis 或 SQLite 账本。
- 临时容器使用同一个本地镜像 ID，禁用镜像拉取、外部网络和 Docker 日志，不发布端口、不挂载用户目录或现有卷。口令在临时容器内随机生成并放在 `/dev/shm`。容器内存限额为 1 GiB，数据目录用 512 MiB 的 tmpfs，容量需覆盖 MySQL 系统表和日志。主机进程通过管道接收整份导出内容，在内存中暂存并送入目标客户端。只适合小规模本地测试库。
- 启动、导入、清理前都要验证创建返回的完整 ID、随机名称、UUID 标签、镜像和隔离配置。目标库必须为空。退出时只对已核验的临时 ID 执行 `docker rm --force --volumes`，随后复查容器是否消失。脚本不执行卷清扫或删除已有数据库。

## 如何核对结果

每张表的 `columns` 列出参与比较的字段。`schemaMatches` 比较两端的 `SHOW CREATE TABLE`，覆盖字段、主键、唯一约束和排序规则。MySQL 8.4 重建表后可能给字符列补写与表默认值相同的 `CHARACTER SET utf8mb4`。脚本独立核对每个字符列在 `information_schema` 的实际字符集与排序规则，仅将这种重复声明规范化。字段类型、排序规则和索引仍需完全相同。`sourceRows`、`restoredRows` 和 `countMatches` 来自实际计数。

每次校验都在只读一致性事务中进行。MySQL 按字段顺序把整行编码为 JSON 数组，保留空字符串和 SQL NULL 的区别，再计算 SHA-256。脚本按主键顺序汇总这些摘要，`contentMatches` 记录比较结果。两端均为空表时该值为 `null`，只能验证结构与零行计数。报告不包含原始行、摘要值、建表语句、容器环境或客户端错误输出。

导出前后分别校验源库，导出使用独立事务。两次校验可以发现持续存在的变化，无法排除期间写入后又撤销的情况。请勿把演练耗时直接当作实际故障的恢复时间。

| 报告信息 | 处理方式 |
| --- | --- |
| `SOURCE_NOT_UNIQUE`、`SOURCE_IMAGE` | 核对测试项目、服务和镜像是否符合当前 Compose 配置。 |
| `SOURCE_CHANGED` | 等业务写入结束再运行。 |
| `TARGET_NOT_EMPTY`、`TARGET_IDENTITY_OR_ISOLATION` | 检查临时实例和隔离配置。脚本拒绝向已有表导入，身份不符时拒绝删除。 |
| `SOURCE_CHECK*`、`TARGET_CHECK*`、`RESTORE_MISMATCH` | 检查九张表是否与当前版本一致。若有逐表结果，定位结构、行数或内容差异。 |
| `DUMP`、`IMPORT`、`*_TIMEOUT` | 检查本机 Docker 资源、数据库就绪状态和数据规模。 |
| `CLEANUP` 或 `cleanup` 既非 `REMOVED` 也非 `NOT_CREATED` | 清理未确认。按本次 `runId` 核对临时名称 `rentagent-restore-<runId>` 与标签 `rentagent.restore.drill=<runId>`。不要按名称前缀批量删除容器或卷。 |

若进程被强制终止或 Docker 不可用，可能遗留临时容器且本次报告未写出。终端出现 `REPORT_WRITE` 表示报告未成功保存，也不能沿用旧报告判定通过。
