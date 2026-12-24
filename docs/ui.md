# AI 找房交互说明

[站内找房](http://127.0.0.1:5273/find) · [独立演示](http://127.0.0.1:8018/) · [启动与测试](integration.md)

## 首页和新对话

- 左上角保留展开侧栏及铅笔形的新对话按钮。输入区居中，三条建议只填入输入框，可编辑后发送。加号打开区域、月租、租法、设施、排序和当前条件。新会话不自动发送示例。
- 发送前可以用 Shift+Enter 换行，输入法选词时忽略 Enter。新对话清空当页选择和待确认状态，不删除既有会话。没有有效提问的会话不会出现在历史列表里。独立版顶部始终标出模拟身份。

## 侧栏与阅读位置

- 桌面侧栏 250px，主内容在剩余宽度内居中。手机为带遮罩的抽屉，支持 Esc、遮罩关闭和键盘焦点管理。横屏高度不足时工具区紧凑排列。
- 「主对话」打开最近更新的会话。标题由第一条有效提问生成，可搜标题、消息正文和房源名。历史按最近活跃时间倒序，支持加载更多。未匹配、空列表、列表到底和读取失败分别提示。
- 页面把会话号与阅读锚点按身份放在该标签页的 sessionStorage 中。收起侧栏保留草稿，切换已有会话也会在本页内暂存未发送的文字。账号改变时卸载旧页面。

## 单列对话

每条助手回答有自己的房源、对比、选时、核对信息和回执。宽屏只在该回复内部排列两列推荐，手机按阅读顺序排列一列。没有图片时显示房屋图标。查看历史卡前重新核对状态，详情定位到出租单元。向上阅读时保留当前位置，可点右上角箭头回到最新消息。

- 可直接追问「第二套呢」「比较前两套」或「把预算降到 3200」。选中两套会产生独立的比较回复。享租客模式可说「换一批」查看符合相同条件的其他房源。
- 享租客使用真实测试平台的时间范围，预览后需要明确确认。提交后等待房东接受，后续去「我的订单」。独立版才提供模拟租客切换、看房日历、模拟撤回和运行记录。长期偏好从侧栏或加号面板进入，对新会话生效。
- 流式响应按请求和序号去重。断流后先按用户消息编号读取保存结果，不自动补发。离开会话后再回来，若该轮仍在生成，页面接续原回复。提交申请的响应丢失时只查原号，不自动重建申请。

## 历史录像与复验

[原 Qwen 录像](demo/rentagent-qwen.webm)和[原离线录像](demo/rentagent.webm)保留旧独立版本的现场证据。按[更新后的演示稿](demo.md)在当前界面演练。开发测试使用临时库，不覆盖既有录像。

## 在 Windows 复现

按根目录说明安装后端依赖和前端依赖，确认 Edge 可用。以下 PowerShell 命令从项目根目录运行。Playwright 独占本机 18018 端口，由 `tests/ui_server.py` 创建临时数据库。录制脚本应单独运行，避免与其他测试共用预约时段。

```powershell
Set-Location web
$env:RENT_SOURCE='demo'
$env:RENT_PARSER='local'
$env:RENT_MCP='inprocess'
$env:RENT_LANGFUSE='0'
$env:RENT_VECTORS='offline'
$env:RENT_MILVUS='0'
$env:RENT_REDIS_URL=''
$env:RENT_MYSQL_URL=''
$env:DASHSCOPE_API_KEY=''
npm.cmd run build
npm.cmd run test:ui
```

可选录制会在 `docs/demo/rentagent.webm` 写入新视频，覆盖已有演示。首次安装 Playwright 录制组件需要联网，安装位置限于项目。

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH=Join-Path $PWD 'node_modules/.cache/ms-playwright'
npm.cmd exec --offline -- playwright install ffmpeg
$env:RENT_VIDEO='rehearse'
npm.cmd run test:ui -- video.spec.ts
$env:RENT_VIDEO='record'
npm.cmd run test:ui -- video.spec.ts
$env:RENT_VIDEO='check'
npm.cmd run test:ui -- video.spec.ts
Remove-Item Env:RENT_VIDEO
```

录制前的演练跳过字幕停留时间。最后一步用浏览器解码、检查时长和尺寸，抽取八个节点的画面到 `runtime/chapter-*.png`。

复核真实版文件只需要本地解码，不触发云调用。在上面的 `web` 目录执行以下命令。

```powershell
$env:RENT_VIDEO='cloud-check'
npm.cmd run test:ui -- video.spec.ts
Remove-Item Env:RENT_VIDEO
```

如需重录真实版，另开终端从项目根目录手动运行 `.\.venv\Scripts\python.exe -X utf8 run_local.py --cloud --stack --port 18038`。这一步需要密钥和本机测试数据库，启动索引和随后的聊天会产生费用。确保存在可用的 U103 模拟时段。把上面的模式改为 `cloud-record`，命令改为 `npm.cmd run test:ui -- --config playwright.cloud.config.ts`。运行会写入一条模拟申请，覆盖真实版视频和记录。结束后在根目录执行 `Set-Content runtime/stop-18038.signal stop` 停止计费模式。若仅展示，直接打开现有文件即可。

