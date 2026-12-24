# 模拟看房申请与持久化

本文只适用于独立演示。享租客预约使用[平台时间窗口、原号提交与查询](integration.md)，接口差异见 [API](api.md)。

演示服务仅创建模拟申请。单元、时段和申请不对应实际房源或交易。模拟申请免费，服务器采用上海时间。申请写入后返回 `REQUESTED`，界面应显示“申请已提交，待房东确认”。演示端没有替房东接受、支付或签约的入口。

## 日历与确认卡

以下路径均位于 `/api/agent/v1`。会话归属由服务端设备 Cookie、会话中的模拟租客和当前激活身份核对。接口不接受请求正文传入用户。先查询会话，拿到当前 `version`、单元编号和可选时段，再请求预览。

| 方法与路径 | 入参及结果 |
| --- | --- |
| `GET /sessions/{sid}/slots/{uid}` | 先核对会话和当前列表，再调用只读 MCP。返回 `slots`、`timezone` 和模拟标志。剔除单元已占用时段、本人日历冲突和正在核对的预约。 |
| `GET /sessions/{sid}/calendar` | 返回当前租客跨会话的模拟申请 `bookings`，包括已释放时段的历史回执。当前会话持有的回执有变更时同步会话，并附带最新 `view`。客户端使用其中的新版本号。 |
| `POST /sessions/{sid}/bookings/{request_id}/withdraw` | 路径使用本人原业务请求号 UUID，正文只接受 `{"confirmed":true}`。成功或重复撤回返回 HTTP 200，含 `booking` 和 `simulated:true`。 |
| `POST /sessions/{sid}/drafts` | 接收 `unitId`、`slot`、`version`，返回含 `draft` 的会话。每次预览都重新生成草稿和业务请求号。 |
| `POST /booking-drafts/{draftId}/confirm` | 仅接收 `draftVersion`、`confirmationToken`，从持久化预览中提取所有业务参数。成功返回会话、`booking` 和 `bookingOperation`。 |
| `POST /booking-drafts/{draftId}/dismiss` | 接收 `draftVersion`。放弃等待中的草稿，不能撤销已提交的申请。 |
| `GET /booking-operations/{operationId}` | 仅返回本人操作，含执行状态及可用的业务回执。刷新可找回已提交申请或更新业务状态，不会发起新申请。 |
| `POST /sessions/{sid}/drafts/{confirm或dismiss}` | 兼容旧接口，正文传 `draftId`、`confirmationToken`，可另传 `draftVersion`。草稿编号和令牌均与单次预览绑定。 |

`operationId` 与 `draftId` 共用同一编号。业务 `requestId` 和回执 `booking.id` 各自独立。预览有效期为 10 分钟，包含单元版本、月租分值、真实日期及时区、模拟费用和条款版本。改房、改时间或重新搜索会使等待确认的旧卡失效。HTTP 409 的 `detail` 说明冲突原因，业务拒绝时还会返回可选 `slots` 和已核实的变更字段。确认凭据仅用于该租客恢复确认卡，切勿写入日志、模型或追踪。

### 多条申请与异常回执

“查 U102 12月19日下午两点半预约状态”只核对 14:30，不能取 14:00 的单。查询可以指定编号或名称、具体日期、工作日历中的周几和时间。多条记录或草稿同时符合时要求进一步说明。本人跨会话查到的其他申请只用于本轮回答，当前卡片仍按原 `requestId` 显示。具体规则见[日历筛选](../backend/booking/calendar_time.py)和[状态回归](../tests/test_booking_semantics.py)。

时段工具整批校验，空数组表示没有发布时段。无时区、重复、格式错误或混入异常条目均返回 503。首次模拟投递的内容必须等于业务提交的原回执，传输丢失、单元错位、编号或状态被改写时都进入核对中。查询以原号重新读取业务记录，允许房东状态在后续发生变化。见[异常传输测试](../tests/test_booking_receipts_review.py)。

## 暂停与恢复

1. 预览时执行 LangGraph 的 `approve` 节点。该节点只调用 `interrupt`。将包含待处理写入的检查点、预览快照与会话放入同一事务，状态为 `WAITING`。此时没有业务申请，也未占用名额。
2. 显式确认后，服务端校验归属、令牌、版本、费用、租金、可租状态和时段。按会话、操作的顺序锁定记录，创建临时占位并持久化 `SUBMITTING`。其他用户竞争同一时段、同一租客申请同一时间的另一套房源，均受数据库唯一键约束。
3. 先按用户和原请求号查单。仅明确返回无记录时，才允许确认请求恢复原检查点。使用 `Command(resume=True)`，在独立的 `submit` 节点再次核验并写入业务表。放弃使用 `Command(resume=False)` 并直接结束。每次调用的内存缓冲在请求结束后即可丢弃。重启恢复依赖数据库中的 JSON 检查点，支持此单次暂停图，没有通用历史回放功能。
4. 模拟业务事务先独立提交，然后保存操作回执。若响应丢失，返回 HTTP 202 和 `VERIFYING`。如在此间进程退出，可从会话的 `bookingOperation` 取编号查询。查到记录直接恢复原回执，即使卡片已过期。结果不明或业务仍在处理时，保留占位，禁止补发。
5. 明确无记录且确认仍有效时，查询返回 `retryable=true`。用户可再次确认原草稿，服务器仍先查单，并沿用原请求号。无记录且卡片已过期时，明确拒绝并释放占位。未收到可靠结果前不以本地超时推断业务失败。
6. [对账任务](../backend/booking/recovery.py)随单 worker 启动，此后约每分钟扫描状态为 `SUBMITTING` 或 `VERIFYING` 的操作，每批最多 32 个。即便房东已取消、时段已释放，也能找回先前丢失的回执。它调用查询接口的同一处理逻辑，不调用提交。未确认的 `WAITING` 草稿不进入对账。即使本人不再上线，已查到的回执也可收回，超时且被明确认定为未提交的卡片会释放时段。
7. `COMPLETED` 表示已拿到回执。业务是否接受由 `booking.status` 决定。查询历史回执不会清空新确认卡。操作终态同时清除检查点和临时占位，待确认或已接受的申请由业务表继续占用模拟时段。

## 撤回与时段释放

本人在任一会话显式确认后，可撤回 `REQUESTED` 申请。聊天和 MCP 不提供撤回工具。已撤回的请求仍返回原 `WITHDRAWN` 回执。其他状态（含 `ACCEPTED`）返回 409。非本人或无记录返回 404。缺少确认、确认值不是布尔真、传入多余字段或使用无效 UUID 返回 422。

服务器先核对调用会话与租客，再锁申请所属会话、原操作和活跃记录。写入历史回执、移除活跃占用、清理遗留占位和同步原操作在同一事务内完成，任一步出错都回滚。响应丢失后可刷新日历，或使用原请求号再次提交撤回。重放旧确认只读取原回执，不会影响重新预约同一时段的新申请。

若模拟业务记录已变为 `CANCELLED`、`REJECTED` 或 `WITHDRAWN`，下次核验相关时段、查询日历或按原号查单时归档。日历保留旧记录，时段允许重新申请。旧版缺少 `requestId` 的回执以库内主键补齐请求号，并从原记录补齐单元和时段。非 UUID 的历史编号仅供查询。

## 存储与升级

`DemoStore` 接收 SQLite 文件路径或应用传入的 MySQL 连接地址。MySQL 8.4 使用 PyMySQL、InnoDB、区分大小写的 utf8mb4 排序规则和 READ COMMITTED。SQLite 用 `BEGIN IMMEDIATE`，MySQL 用 `SELECT ... FOR UPDATE` 锁定会话。统一事务接口使用 `?` 位置参数，读取结果为字典。数据库异常回滚并关闭连接。工具请求在事务外执行。

| 表 | 字段数 | 字段和主要约束 |
| --- | ---: | --- |
| `sessions` | 3 | `id, owner, state`，主键为会话编号。保存有限消息、会话版本及可恢复视图。 |
| `turns` | 4 | `sid, msgid, text, action`，同一会话和消息号只能提交一次。新写入的 `text` 为含会话和消息号的摘要。 |
| `bookings` | 6 | `id, owner, sid, unit, slot, result`，新记录主键使用业务请求号，业务回执存于 result。单元与时段、用户与时段分别唯一。 |
| `booking_history` | 6 | 与 `bookings` 列相同，仅以原请求号为主键。同一时段可以保留多次已撤回、已取消或已拒绝的申请。 |
| `active_runs` | 4 | `sid, run_id, msgid, expires_at`，每会话一个执行租约。仅持有该运行编号的任务可释放或完成。 |
| `preferences` | 4 | `owner, pref_key, pref_value, version`，按租客和键隔离。删除时清空值并保留递增版本，重建后旧版本不能覆盖新值。 |
| `booking_ops` | 9 | `id, request_id, sid, owner, token_hash, snapshot, checkpoint, status, detail`，操作主键及请求号均唯一。 |
| `booking_holds` | 4 | `id, owner, unit, slot`，在未获确定结果期间维持单元和租客两组时段唯一约束。 |

初始化只补建缺失的表。旧 SQLite 文件中前三张表的列顺序保持不变，不删表或重写历史申请。旧会话缺少列表版本时使用原会话版本。旧版待确认卡缺少费用快照和检查点，需要重新预览。切换到 MySQL 时需预先创建项目专用库。两种后端使用独立数据，切换连接不会搬迁历史记录，变更前应备份原数据库并完成在途操作核对。

## 复测

在项目根目录使用 PowerShell 运行固定时钟、并发和故障注入用例。测试只用本地解析、模拟库存和临时 SQLite 文件。

```powershell
$env:RENT_PARSER='local'
.\.venv\Scripts\python.exe -m pytest -q tests/test_booking.py tests/test_booking_storage.py tests/test_withdrawal.py tests/test_booking_semantics.py tests/test_booking_receipts_review.py
```

MySQL 集成用例默认跳过。启动本项目的独立本机数据库后，显式开启下列测试。它仅允许 `runtime/compose.env` 指向回环地址的 `rent_agent` 库。使用随机测试设备和远期模拟时段，保留本次记录，不清空已有数据。

```powershell
$env:RENT_PARSER='local'
$env:RENT_BOOKING_MYSQL_TEST='1'
.\.venv\Scripts\python.exe -m pytest -q tests/test_booking_mysql.py --tb=no
```

