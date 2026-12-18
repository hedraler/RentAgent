# RentAgent · AI 找房助手

RentAgent 是一款基于 **FastAPI、LangGraph 和 Vue 3** 的对话式找房助手，支持多轮筛选、房源对比和看房预约。

你可以先说「滨江整租，月租不超 3500 元，到江陵路站通勤不超过 35 分钟」，再说「上限改成 3200 元，比较前两套」。助手会保留区域和通勤要求，按新预算筛选，并排展示两套房的月租、面积和通勤时间。选好看房时段后，点击「确认申请」才会提交预约。

![RentAgent 独立演示，按月租和通勤时间筛选滨江整租房源](docs/rentagent-preview.png)

## 快速启动

默认演示使用本地规则，房源、通勤时间和预约均为模拟数据。安装后可离线运行，无需 API 密钥、Docker 或享租客服务。

在 Windows 上安装 Git、Python（3.11 或 3.12）和 Node.js（推荐 22.18，搭配 npm 10），然后打开 PowerShell 运行以下命令。

```powershell
git clone https://github.com/hedraler/RentAgent.git rent-agent
Set-Location .\rent-agent
.\start.cmd
```

首次启动会联网安装依赖并构建前端，完成后自动打开 <http://127.0.0.1:8018/>。以后可直接双击 `start.cmd` 启动，双击 `stop.cmd` 停止。

<details>
<summary>其他启动方式</summary>

切换启动方式前，请先停止正在运行的演示服务。

- **Qwen 云模型**　参照 [.env.example](.env.example) 在项目根目录创建 `.env`，填入 `DASHSCOPE_API_KEY`，运行 `.\start-cloud.cmd`。建索引和对话会产生 API 费用，房源和预约仍为模拟数据。
- **Docker Compose**　启动 Docker Desktop 的 Linux 容器引擎，运行 `.\start-docker.cmd --tag release`。停止时运行 `.\stop-docker.cmd --tag release`。详见[容器启动说明](docs/deployment.md)。
- **接入享租客**　将 `rent-agent` 和 `enjoy-rent` 放在同一目录下，按[联调指南](docs/integration.md)启动平台和助手，使用平台登录、房源和订单服务。

</details>
