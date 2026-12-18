# RentAgent 简历项目描述

[演示录像](demo/rentagent-qwen.webm) · [可点击的实验结果](showcase.html) · [面试追问](interview.md) · [证据和边界](delivery.md)

## 简历正文

**RentAgent｜中文租房搜索与模拟约看 Agent**  
Python · FastAPI · LangGraph · LangChain · Qwen · MCP · Milvus Lite · MySQL · Redis · Vue 3

- 用 LangGraph 编排多轮找房、通勤核验和规则问答。Qwen 提取本轮条件变化并选择只读工具，服务端核对参数和列表版本。真实 HTTP 联调完成 16 个合成任务，29 轮工具策略检查全部通过。
- 将出租单元与规则分开建索引，融合云向量和 MySQL ngram 检索结果，再用 qwen3-rerank 重排。在 34 条有正例的合成查询上，NDCG@5 从纯向量 0.4580 提至 0.8590。
- 用 LangGraph 中断等待本人确认，结合 MySQL 唯一约束、原请求号查单和持久化检查点处理重复点击、时段竞争与回执丢失。26 项模拟业务验收全部通过。

## 版面只有两行时

**RentAgent 多轮找房助手**　基于 Qwen、LangGraph 和 MCP 实现条件更新、证据检索与人工确认，模拟预约支持断线恢复和幂等查单。对 34 条有正例的合成查询做三组检索对照，混合召回加重排的 NDCG@5 为 0.8590，纯向量为 0.4580。

## 按岗位替换一条

**偏 Agent 工程**　设计 23 字段的完整状态评分，分别保留规则、模型和组合输出。组合解析在 120 条新合成需求上首次通过 92 条，定位了租金开界、并列取消和跨轮排序误判。

**偏 RAG 工程**　在 144 个合成单元上按近义组拆分 20 条开发题与 40 条正式题。以有效条款和出租单元为检索粒度，使用 Langfuse SDK 复核 120 条实验轨迹和 324 个评分，保留排序改善和退化样例。

**偏后端工程**　用 FastAPI 提供 POST SSE、幂等确认和模拟预约日历。通过 Docker Compose 部署到本机，实测 API 重启、Redis 降级、MySQL 中断、镜像回退和数据库恢复。

## 数字追问时的依据

| 简历数字 | 现场可展示的证据 | 需要主动说明 |
| --- | --- | --- |
| 16 个任务、29 轮 | [HTTP 原始结果](../reports/verified/agent-delivery-http.json)中的 `tasks`、`toolChecks` 和 `summary` | 固定合成场景，含正确追问、空答和未知路线。本次实际有 23 次工具调用，人工确认写入另测 |
| 92/120 | [第一轮解析记录](../reports/verified/parsing-prospective.json)及[标注来源](parsing-dataset.md) | AI 编题与交叉复核。合并后 23 字段全对才通过。已知集分数不可代替此数 |
| 0.4580 到 0.8590 | [检索实验](retrieval-results.md)与[Langfuse 复核](langfuse.md) | 自动相关性标签，34 条计排名，6 条空答另报。重排增加延迟与费用 |
| 26 项 | [逐项验收](../reports/acceptance.md)和[容器演练](../reports/deployment.json) | A01–A26 使用本地解析与隔离模拟数据。数据库与浏览器集成另行验证 |

投递时仅保留自己能解释和复现的内容，按实际分工说明 AI 辅助开发与个人贡献。没有真实租客流量、线上订单转化率、真人满意度或香港服务器容量数据。
