# RentAgent 对话 API

所有路径以 `/api/agent/v1` 为前缀。使用 UTF-8 JSON，发送对话使用 POST SSE。服务端入口见 [app.py](../backend/app.py)。运行时根路径 `/openapi.json` 只描述该进程注册的路由，离线可对照 [享租客接入契约](openapi-enjoyrent.json) 和 [模拟演示契约](openapi.json)。

## 接入方式

| 项目 | 享租客接入 | 独立演示 |
| --- | --- | --- |
| 来源 | `X-Rent-Source: enjoyrent` | `X-Rent-Source: demo` |
| 身份 | 平台 Bearer 登录。每次业务请求经过 Spring /api/me | 设备 Cookie 和模拟租客 |
| 新会话 | 只提交空对象，不能传用户或模拟租客 | 可传甲或乙 |
| 预约 | 平台服务器的可申请时间范围。订单页办理后续步骤 | 模拟时段、确认和模拟日历 |
| 外部依赖 | Spring 库存、身份和订单，解析与检索本地执行 | 默认本地解析及 stdio MCP，云模型须显式启用 |

浏览器总是发送来源头。显式来源不符返回 503，未登录的享租客业务请求返回 401，当前账号不可见的对象返回 404。享租客模式拒绝切换模拟身份。独立演示的 Cookie 和 MCP 说明只适用于演示环境。

## 建立会话

| 请求 | 输入与响应 |
| --- | --- |
| `GET /health` | 查看 `service, mode, parser, storage, cache, mcp, vectors, index, routes, langfuse, appSha256`。`routes=sample` 代表固定模拟样本，`amap` 只由启动器显式打开。`appSha256` 是启动时后端源码与根层夹具 JSON 的 SHA-256，便于核对镜像版本。`mcp=reconnecting` 表示工具连接恢复中。接入版为 `mode=enjoyrent, mcp=platform, routes=unavailable`。不支持的来源返回 503。 |
| `POST /profiles/activate` | 传 `{"profile":"甲"}` 或选乙，仅演示版可用。返回 `profile` 并切换当前浏览器的模拟租客。 |
| `POST /sessions` | 接入版传 `{}`，演示版传同一 `profile`，不传时默认甲。返回会话视图，保存其中的 `sessionId`。不接受显示名或账号编号。 |
| `GET /sessions/{sid}` | 按当前登录或原演示身份读取最新视图。断线、切换身份、版本冲突后先读取。 |
| `GET /sessions?q=关键词&offset=0&limit=40` | 本人历史。返回 `items[{sessionId,title,updatedAt}]` 和 `more`，时间为 Unix 毫秒。按最近活跃降序，标题和正文均可搜索。关键词最多 100 字，limit 为 1 到 100，空会话不显示。 |
| `POST /sessions/{sid}/check` | 传 `messageId, unitId`，先定位本人原消息，再核对可租状态、版本和价格。失效返回 409。 |
| `GET /rules/{rule_id}?version=2` | 可省略版本。只返回当前有效条款的 `id, version, scope, active, validFrom, validTo, title, text, source`。指定旧版或缺失时返回 404。 |

独立演示的[身份实现](../backend/identity.py)使用七天有效的 HttpOnly、SameSite=Strict Cookie。`ra_device` 绑定设备，`ra_profile` 记录激活的模拟身份，`ra_tenant_a/b` 分别用于恢复身份。HTTPS 部署开启 `RENT_SECURE_COOKIE=1`。浏览器应同源请求。非 GET 请求若显式标记为 `cross-site`，或 `Origin` 的主机和端口与请求 `Host` 不一致，服务返回 403。未激活租客时第一次建会话会设置设备 Cookie。已携带有效设备身份的建会话响应不会重写 Cookie，避免较早的响应覆盖另一标签刚刚切换的租客。已有激活标记但设备身份失效时，建会话返回 409，请先重新激活租客。设备身份无法替代正式登录。API 响应禁用缓存。禁止记录 Cookie、整段响应、确认令牌或把确认卡送给模型。

### 视图与单位

- `sessionId, profile, version, listVersion` 标识会话、租客、会话版本和列表版本。两种版本初值为 0。保存会话递增前者，搜索替换列表递增后者。每条 `messages` 都有稳定的 `id, role, text`，新消息含 `createdAt`。旧纯文本按原序号补 ID，不补造时间或房源。
- 助手消息按需提供 `units + unitIds`、`comparison + comparisonIds`、`visit`、`preview`、`receipt`、`citations`、`actions`、`after`。卡片由消息自己的数组渲染，顶层 `units` 仅表示最新结果。每轮展示至多三项。历史确认卡只含公开字段，可操作的当前草稿另在顶层 `draft`，已失效草稿的结果在 `decisions`。
- [filters](../backend/parse.py) 中 `district` 为区名，`mode` 为 `WHOLE` 或 `ROOM`，`minimum, budget` 为月租下限和上限，均用整数**元**，范围 0 到 1000000。`cat, bathroom, quietRequired` 表示硬条件，`preferCat, preferBath, quiet` 表示偏好。`station` 是终点，`minutes` 为 1 到 500 的整数上限，`commuteMode` 默认为地铁，`condition` 默认为工作日09:00前到达。`order` 取 `match`、`rent` 或 `route`，默认按匹配度。未设布尔值默认为 false，其余无默认值的条件为 null。
- `minimumExclusive, budgetExclusive` 各自表示严格大于下限和严格小于上限，默认都为 false。换算成分后，严格上限减一分，严格下限加一分。例子中低于 3000 元最多到 299999 分。改变通勤或面积不能同时放宽租金。
- `rooms` 为 1 至 9 室，`halls` 为 0 至 4 厅，可分别增删。`minArea, maxArea` 是 1 至 9999 的整数平方米，包含端点。`facing` 接受东、南、西、北或四个对角朝向。`balcony=true` 要求有明确的阳台描述。房源没有对应证据时不会算满足。筛选变更通过对话提交，客户端无权直接覆盖整个 `filters`。
- `units` 用 `unitId` 选房，`propertyId` 只标识所属房源。卡片月租 `monthlyRentFen`、预约费 `feeFen` 均用整数**分**。路线有证据时可见 `minutes` 和 `route.source/origin/condition/checkedAt`。不要把缺失值显示成零分钟。
- `parser` 和可选的 `lastRun` 反映解析方式及最近已保存任务。`lastRun` 包含 `runId, status, steps, tools, degraded, usage, ms` 等诊断信息。`routeReuse.session` 与 `.redis` 只记录实际复用的公开单元编号。`estimate_routes` 的 `matchesPlan` 表明实参是否与本轮计划一致，`knownIds` 只含成功取得有效分钟数的单元。`draft, booking, bookingOperation` 可能为空或缺省。

可选的 `lastAction` 与最近一次成功提交的对话同时存储，值与原始 `completed.data.action` 一致，例如 `compare` 或 `slots/U103`。连接丢失时先读取会话，按同一会话和本人身份核对 `messages` 中的 `clientMessageId`，从服务端恢复所有已提交消息，避免重复追加。选时面板不提交预约，确认仍需有效凭据与本人操作。旧快照可能没有这个字段。

`lastRun.evidence` 保存 `kind`、搜索实际展示的 `shownIds`、参与对比的 `comparisonIds`、有效条款 `rules[{id,version}]` 和 `pricesMatch`。后者只对本轮搜索展示的至多三套逐一比对核验价格，没有新展示则为 null。价格不一致时本轮失败，客户端应重新读会话。`lastRun.usage` 区分请求次数、输入输出 Token、估算费用与未结预留。不要把 `runId` 当作身份凭据。

## 发送一轮对话

`POST /sessions/{sid}/runs` 的示例正文如下。将 `<new-uuid>` 替换成客户端用 `crypto.randomUUID()` 生成的值。重试同一条消息时复用原编号，发送新消息时生成新编号，并回传页面所依据的版本。

```json
{"clientMessageId":"<new-uuid>","text":"滨江区整租，月租不超过3500元","version":0,"listVersion":0,"cardRefs":[]}
```

`text` 长度为 1 到 500，去除首尾空白后不能为空。两个版本均为可选的非负整数。`displayedIds` 最多两个不同编号，须在当前前三项中，服务端依当前列表顺序选择。建议总是同时发送两个版本。勾选卡片、指代“第二套”“最后一套”“后两套”等已有画面位置时，两个版本都缺失或所给版本过期会返回 409。重新搜索并比较新结果前两套可在新会话使用。服务端拒绝额外正文字段。

新客户端通过 `cardRefs` 显式引用历史卡片。每项为 `{"messageId":"原助手消息编号","unitId":"出租单元编号"}`，最多两项，不可与旧版 `displayedIds` 混用，必须同时提交两个当前版本。前端在同一组内按原展示顺序排列。纯文本序号依据最近一组展示或对比，无法唯一识别时追问。原号重试复用 `clientMessageId`。

使用 Fetch 读取 POST 响应，先检查 HTTP 状态及 `Content-Type: text/event-stream`。流式解码 UTF-8，以空行分帧，网络分块可能跨帧。每帧 `event` 对应 `type`，`id` 对应流内从 1 递增的 `seq`。业务字段从 `data` 对象取，顶层同名副本供旧客户端使用。

```text
event: progress
id: 1
data: {"message":"正在整理找房条件","runId":"example","seq":1,"type":"progress","data":{"message":"正在整理找房条件"}}

```

| 正常发送顺序 | data 与处理 |
| --- | --- |
| 1. `progress` | 可多次出现，`message` 和可选 `plan` 描述当前工作。 |
| 2. `clarification` 或 `candidates` | 可跳过。前者为追问 `text`，后者为 `units` 前三项和 `listVersion`。搜索无结果也可收到空列表。 |
| 3. `comparison` | 仅对比时出现，含最多两项 `units` 和 `listVersion`。 |
| 4. `citations` | 有证据时返回 `citations` 数组。 |
| 5. `approval_required` | 当前视图仍有 `draft` 时返回，可能是此前的卡。核对 `bookingOperation` 后决定能否操作。此事件不提交预约。 |
| 6. `answer_delta` | 每个 `text` 最多 18 个字符。来自已保存答案的分段。追问也会通过该段发送，避免显示两份。 |
| 7. `completed` | 用 `view` 替换本地视图。`action` 表示本轮操作，如 `search`、`compare`、`slots/U102`。`status` 为 `completed` 或 `partial`，部分结果需展示核验限制。 |

**错误与恢复**　开始流之前，403 表示跨站限制，404 表示当前身份不可见或对象不存在，409 表示冲突，422 表示入参错误，503 表示暂时不可核验。读取 `detail`。开始流后，即使 HTTP 为 200 也可能只收到 `failed` 和 `data.message`，包括限流、超时和保存冲突。可选的 `reason=timeout` 或 `connection_error` 用于区分超时和连接异常。连接提前结束也应先读取会话，不能据此推断写入失败。

同一会话同时只接受一个新任务。相同消息号搭配不同文本会在已提交后返回 409，处理中重试也可能返回 409。重发已提交的同号同文只返回一个 `completed`，携带当前视图，可能没有 `status`，历史消息可返回 `action=sync`。重发使用新的事件流编号，原执行编号保存在 `view.lastRun.runId` 中。按 `(runId,seq)` 去重，重发时单独处理终帧，不依赖跨连接序号或 `Last-Event-ID` 续传。聊天文本不能完成预约确认。

## 享租客预约

1. 使用 `GET /sessions/{sid}/slots/{uid}?messageId=…` 读取 `simulated=false, earliest, latest, timezone, feeFen, feeNote`。预约时间由租客提出，页面不能自行生成房东已开放的时段。
2. `POST /sessions/{sid}/drafts` 传 `messageId, unitId, slot, version`。选择整分钟的北京时间，如 `YYYY-MM-DDTHH:mm:00+08:00`。预览不创建平台预约。
3. 本人核对并确认后，向 `POST /booking-drafts/{draftId}/confirm` 传 `draftVersion, confirmationToken`。放弃用同级 `dismiss`。操作参数不能从聊天文字或历史卡还原。
4. 收到 202 或响应丢失，先 `GET /booking-operations/{opId}` 并重读会话。只在 `retryable=true` 且原卡仍有效时展示人工原号重试。
5. `GET /sessions/{sid}/bookings/{requestId}` 查询本人原回执对应的实时订单。订单页按回执 `id` 定位。状态变化时历史快照不改。

详见[平台服务和权限边界](integration.md)。

## 共同偏好与独立演示预约

独立演示的预约相关请求在 `X-Run-Id` 响应头提供独立追踪编号，可在本机 `booking-traces.jsonl` 中关联。询问“我的预约怎么样了”会核对模拟日历。享租客接入版核对当前会话最近一笔申请，全部预约可在平台「我的订单」查看。问“我的预约能取消吗”只查规则。

本人撤回待房东确认的模拟申请，需在日历中二次确认后调用 `POST /sessions/{sid}/bookings/{request_id}/withdraw` 并传 `{"confirmed":true}`。使用原申请的 `booking.requestId`。返回 `booking.status=WITHDRAWN` 和 `simulated=true`，相同请求重放返回同一状态。其他租客或未知申请返回 404，已接受等不可撤回状态返回 409。撤回后重读会话和日历，断线后先只读核对。聊天文字和 MCP 均无权限代为撤回。

[偏好接口](../backend/memory.py)都要求查询参数 `?sessionId={sid}`。`GET /preferences` 返回 `{"preferences":[{"key":"quiet","value":true,"version":1}]}` 这样的当前租客列表。`PUT /preferences/{key}` 传 `{"value":true,"version":0}`，新建或删除后重建用 0，修改传该键的当前版本。`DELETE /preferences/{key}` 也需 JSON 正文，例如 `{"version":1}`。两种写操作均返回 `key,value,version`，删除值为 null。冲突时重新读取。支持布尔键 `cat, quiet, bathroom`，另有 `district`（1 到 8 个汉字后接“区”）、`mode` 和 `budget`。新会话加载长期偏好，界面设置与明确的“请记住”都只改变后续会话的默认值，当前筛选和草稿保持原状。

聊天中的删除指令只解析明确指定的项目。比如“删除安静偏好，预算偏好不变”只会删除安静。指令相互矛盾、询问用法、目标值与已存值不符或夹杂其他更新时，不删除任何项目。也可以用「长期偏好」面板逐项核对。

预约按[预约接口表和恢复流程](booking.md)调用，具体请求类见 [booking/__init__.py](../backend/booking/__init__.py)。先查 `GET /sessions/{sid}/slots/{uid}`，把原样的 `slot`、`unitId` 和会话 `version` 送至 `POST /sessions/{sid}/drafts`。只有用户点击确认后才向 `POST /booking-drafts/{draft_id}/confirm` 回传原卡的 `draftVersion` 与 `confirmationToken`。202 后用 `GET /booking-operations/{op_id}` 获取操作对象，按 `requestId` 核对 `booking`。预览冲突读 `changes`，确认被业务拒绝读 `operation.changes`。拒绝和超时都不能自动换房或改时段。

## 独立演示的只读 MCP

[工具定义](../backend/catalog.py)的[工具注册快照](mcp.json)由 `python -m evals.contracts` 同 OpenAPI 一起生成。服务以 `python -m backend.catalog` 启动 stdio 子进程。[客户端](../backend/tools.py)启动时校验三个工具名称，失败时重连。`RENT_MCP=inprocess` 为显式进程内模式。下面是 `tools/call` 的 `params`，返回值从 `content[0].text` 再解析一次 JSON。没有对浏览器开放同名 HTTP 路由。

```json
[
  {"name":"check_units","arguments":{"ids":["U102","U999999"]}},
  {"name":"estimate_routes","arguments":{"ids":["U102"],"station":"江陵路","condition":"工作日09:00前到达","mode":"地铁"}},
  {"name":"list_viewing_slots","arguments":{"unit_id":"U102","now_iso":"2026-12-15T10:00:00+08:00"}}
]
```

| 工具 | 输入约束 | 返回及异常语义 |
| --- | --- | --- |
| `check_units` | 必填 `ids: string[]`，1 到 5 项，每项匹配 `^U\d{3,6}$` | 按编号返回对象。公开字段包括 `unitId, propertyId, revision, city, district, name, rentalMode, monthlyRentFen, availability, area, layout, facing, bath, petPolicy, publicDescription, sourceRef`，可含 `publicPlaceId`。缺失项如 `{"unitId":"U999999","availability":"MISSING"}`。非 `AVAILABLE` 不可推荐。 |
| `estimate_routes` | 同样的 `ids`，必填 `station: string` 长 1 到 32。`condition, mode` 为可选字符串，默认同上例。 | 返回如 `{"U102":30}`。默认模式只在工作日 09:00 前地铁到站条件下有固定样本，未知单元、终点或不支持的方式及时点返回对应键的 null。可选[高德模式](amap.md)单独使用审核过的地点和出发时刻，失败时不混入样本。 |
| `list_viewing_slots` | 必填 `unit_id: string`，同一编号格式。`now_iso: string 或 null` 仅用于固定演示时钟，正常省略。 | 返回最多四个带 +08:00 的 ISO 时间字符串，缺失或不可租为 `[]`。尚未扣减本人冲突及占位，页面以 HTTP 时段接口为准。 |

应用在执行预先核准的工具后检查整批结果。库存和路线必须精确覆盖请求中的单元编号，库存每项的 `unitId` 还要与外层键一致。可租项需要完整的 [PublicUnit 契约](../backend/contracts.py)，不得从库存夹带路线。不可用状态包括 `MISSING`、`RENTED`、`UNAVAILABLE`、`OFFLINE`。路线只收 1 至 1440 的整数分钟或 null。时段数组可为空，但最多四个互异的 `YYYY-MM-DDTHH:mm:ss+08:00`，任意一项无效返回 503。批次不完整和连接异常都不能当作没有房源或时段。

模型只能建议前两个工具。服务端核对编号顺序及参数，路线方式限地铁、公交、步行、骑行、驾车，时间条件最多 32 字符。时段由预约接口调度。错误编号格式、空批次、非法日期会导致工具调用错误。stdio 客户端将 `isError` 转成 `ConnectionError`。未知工具被本地白名单拒绝。核验失败时搜索可返回部分结果，时段工具超时或不可用时 HTTP 返回 503。禁止把工具错误当作无冲突。日历、提交、查单和索引同步均未注册为 MCP 工具。

## 本机核对

在已安装开发依赖的项目根目录运行。测试配置使用临时数据库和离线模型，stdio 用例会拉起本机 Python 子进程。最后一条命令通过 FastMCP 的公共接口导出工具 schema 与 OpenAPI。

```powershell
$env:PYTHON_DOTENV_DISABLED='1'
$py = '.\.venv\Scripts\python.exe'
& $py -m pytest -q tests/test_demo.py tests/test_http_review.py tests/test_cloud_policy.py::test_real_stdio_session_restart_and_readonly_registry tests/test_booking.py::test_mcp_timeout_shows_unavailable_not_vacant
& $py -X utf8 -m evals.contracts
```
