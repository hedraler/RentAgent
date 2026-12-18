# 在享租客里使用 AI 找房

租客从「找房」进入站内 `/agent`。登录后可查询享租客的已上架房间、比较、追问、申请看房并在本人订单里继续办理。独立离线演示仍在 8018，使用单独的模拟身份和库存。两个页面编译同一份 Vue 源码。

## 本地启动

目录保持为同级的 `enjoy-rent` 和 `rent-agent`。使用 Windows PowerShell、Python 3.11 或 3.12、Node.js 22.18 及以上、JDK 21、Maven 和 Docker Desktop。首次使用需先按享租客的 Windows 指南准备本机开发中间件、独立测试库及测试库存。已有数据卷请复用其原有配置及身份密钥，不要重新初始化有数据的实例。以下命令从两仓的父目录执行。

```powershell
# 仅首次安装 RentAgent 或升级依赖时执行
.\rent-agent\setup.cmd

# 已有享租客测试库和中间件时，启动隔离应用、助手和用户端
Set-Location .\enjoy-rent
.\infra\scripts\Start-Backend.ps1 -TestDatabase
.\infra\scripts\Start-Assistant.ps1 -TestDatabase -WithFrontend
```

| 用途 | 用户页 | 业务服务 | 助手 | 识别方式 |
| --- | --- | --- | --- | --- |
| 隔离验收 | [5273 找房](http://127.0.0.1:5273/find) | 18088 | 18019 | `enjoy-rent-browser` 签发的测试登录 |
| 日常开发 | [5173 找房](http://127.0.0.1:5173/find) | 8088 | 8019 | 日常开发登录 |
| 离线独立演示 | [8018 首页](http://127.0.0.1:8018/) | 不需要 | 8018 | 顶部明确标注模拟房源与预约 |

从已有的开发应用启动助手可用 `Start-Assistant.ps1 -WithFrontend`。享租客标准开发启动脚本支持 `Start-Dev.ps1 -WithAssistant`，同时指定 `-WithTestBackend` 时会再启动隔离验收环境。该完整脚本沿用平台初始化和演示数据流程。只需要测试环境时用上面的两条隔离命令。独立演示用 RentAgent 根目录的 `start.cmd`，停止用 `stop.cmd`。

查看 [隔离助手健康状态](http://127.0.0.1:18019/api/agent/v1/health)，应为 `mode=enjoyrent`、`parser=local`、`mcp=platform`、`vectors=offline`、`routes=unavailable`。平台 [基础设施检查](http://127.0.0.1:18088/actuator/health/infra) 中数据库、Redis 和主节点许可均需正常。健康接口只表示进程和本地存储就绪，跨项目调用还需登录后实测。

```powershell
# 以下命令从 enjoy-rent 执行，按需选用
.\infra\scripts\Start-Assistant.ps1 -TestDatabase -WithFrontend -Restart
.\infra\scripts\Start-Assistant.ps1 -TestDatabase -WithFrontend -Stop
.\infra\scripts\Stop-Dev.ps1 -OnlyTest
```

`-Stop` 只停止该脚本记录且校验通过的进程。带 `-WithFrontend` 的隔离停止会同时停 5273，日常开发的 5173 由平台管理。停止助手后仍能继续普通找房、私信和订单流程。

## 请求和数据流

1. 享租客用户端的 `AgentPage.vue` 挂载 [Conversation.vue](../web/src/Conversation.vue)。路由复用平台登录、主题和返回导航。浏览器同源请求 `/api/agent/v1`，Vite 保留原 Host 代理到对应助手。房源图片沿用同源公开文件路径。只编译共享 `web/src`，享租客用户端自行声明 Vue 和图标依赖。
2. [请求中间件](../backend/app.py)检查来源并把当前请求的访问令牌交给 [EnjoyRent](../backend/enjoy.py) 调用 Spring `GET /api/me`。只有该响应能确定用户编号。业务接口按本人读取会话、历史、偏好、草稿及回执，禁止指定租客身份。令牌不进入对话图、历史和运行跟踪。访问令牌过期时前端走平台的单次刷新，刷新失败回登录页。
3. 每次检索以单元主键游标读取当前用户可见的审核版本。Spring 排除本人及关联产权人、当前版本已移除的房间和已有 ACTIVE 租约的单元。一次请求内用公开字段建内存混合索引，沿用多轮条件与排序，再按候选编号批量复核。无独立的样本索引兜底。检索和核验不调用写入浏览、推广触达的详情接口。
4. 每轮推荐最多展示三套，顺序写入该条回复。`换一批` 在原条件下重新读库存，排除本次筛选中看过的单元。新条件重新开始分批。对比或预约通过 `messageId + unitId` 引用原卡，查看详情仍用平台 `unitPath(propertyId, unitId)`。价格、版本、上下架及出租状态变化时要求重新搜索。
5. 平台没有房东预先发布的固定时段。页面按北京时间展示服务器允许申请的范围，由租客选择 15 分钟后至 60 天内的时间。预览只读平台，产生本地 10 分钟有效确认卡。确认后才创建真实测试订单。提交不扣款，房东接受后需在 15 分钟内前往订单页支付 50 元预约款。平台开发环境的资金能力为模拟资金。

## 接口与状态

[浏览器契约](openapi-enjoyrent.json) 与 [独立演示契约](openapi.json) 分别导出。共同消息协议见 [API 说明](api.md)。Spring 端的 6 个登录接口在享租客 Apifox 文档中可查，前缀为 `/api/rent-assistant`。

| 请求 | 作用 |
| --- | --- |
| `GET /inventory?after=0` | 读取本人可见的公开单元，每页扫描最多 100 行。按返回的 next 继续，不能用空页判断结束。 |
| `POST /units/check` | 按输入顺序核对最多 20 个不同编号，返回 AVAILABLE、RENTED 或 OFFLINE。 |
| `GET /window` | 服务器允许的最早、最晚时间和预约款说明。 |
| `POST /preview` | 复核原房源、原单元、版本、月租、时间、既有预约和本人权限。 |
| `POST /bookings` | 在原房源锁内复核版本、租金、费用与确认标志，复用 BookingService.create。 |
| `GET /bookings/{requestId}` | 只查本人原请求号，返回实际业务状态。查无记录与服务异常分别处理。 |

[平台预约服务](../backend/booking/platform.py) 在发 HTTP 请求前把确认意图和原请求号写入本地事务。服务端返回 202 或提交中断时，按操作号查单。查询本身不会补发写入。只有平台成功确认原号暂无记录且确认卡仍有效，用户才可以点「按原号重试」。平台按租客和原 UUID 幂等。改约、取消、支付和其他后续办理都在平台订单中完成。

## 持久化和边界

- [启动器](../run_enjoy.py) 在 `runtime/enjoyrent-<上游地址摘要>/assistant.sqlite3` 保存助手会话及操作状态。8088、18088 和独立演示的 `runtime/demo.sqlite3` 互相隔离。平台业务事实始终来自 Spring 和平台 MySQL。助手没有平台库写权限。切换同端口上的整套数据库或重新分配用户编号时应同时切换到对应助手存储，避免复用旧身份空间。
- [存储初始化](../backend/storage.py) 增加 `session_history` 和本人索引，按缺失记录回填，保留纯文本消息。旧回复没有可靠的房源快照时只展示原文。新消息保存稳定 ID、有序快照和操作关联编号。确认凭据只随可操作草稿下发，历史卡不含凭据。接入服务的访问日志关闭。
- 当前使用本地解析和逐次构建的内存索引，适合本机已验证的库存规模。没有开启云模型、外部地图或模拟路线，不能核实的宠物政策、通勤时长及设施不会承诺。无法核验服务时显示重试和返回平台入口。未做公网发布、线上容量或真实资金验证。

## 复验

从 `enjoy-rent/frontend-user` 运行。除 `--demo` 外，各命令会在 18088 的隔离库注册一次性测试账号，使用新浏览器上下文。运行前确认 5273、18019、18088 指向同一批隔离服务。独立演示检查只需 8018。

```powershell
node .\e2e\agent-live.mjs
node .\e2e\agent-live.mjs --inventory
node .\e2e\agent-live.mjs --restart
node .\e2e\agent-live.mjs --review
node .\e2e\agent-live.mjs --demo
```

默认流程用桌面和手机各申请一笔预约并在本人订单中取消。`--inventory` 由测试房东和管理员新建、审核、发布、调价并下架临时房源，核对原目录未变。`--restart` 只停启脚本管理的隔离助手，检验重试、跨批次和额外视口。`--review` 用同一账号在独立的桌面和手机浏览器上下文恢复两轮不同预算的推荐，核对原房间详情和平台预约链接，不创建预约。`--demo` 仅访问本机离线演示。截图和结果位于享租客 `.local/assistant-evidence/<时间>/`。账号、已取消订单和下架房源的审计数据保留在测试库。
