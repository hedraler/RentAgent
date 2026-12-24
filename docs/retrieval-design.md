# RentAgent 检索设计与复查

## 本机结果

[离线原始报告](../evals/retrieval/offline.json)于 2026-12-15 在 Windows、Python 3.11.9 上运行。使用 PyMilvus 3.0.4、Milvus Lite 3.2.2、MySQL ngram 全文检索、本地哈希向量与词法重排。运行编号为 `62cc87663ff74c2cb7cae6c62f303fa9`，共 60 条合成查询，零降级、零云请求。下表仅列最终组 40 条。排名指标取有相关单元的 34 条的均值，另外 6 条无结果查询均正确返回空列表。延迟与费用包含全部 40 条，入库耗时 2978 ms 单列。

| 方案 | Recall@10 | NDCG@5 | 前三命中率 | P95 毫秒 | 平均云费用（元） |
| --- | ---: | ---: | ---: | ---: | ---: |
| A 纯向量 | 0.4540 | 0.7441 | 100% | 6.52 | 0 |
| B 混合召回 | 0.4805 | 0.7839 | 100% | 283.71 | 0 |
| C 混合召回加重排 | 0.4939 | 0.7872 | 100% | 284.41 | 0 |

本地基线使用字和双字特征的 1024 维带符号哈希向量。重排使用词组重合、同义词表和否定词规则。离线结果不能推断云端向量或云端重排的表现。B、C 包含逐次连接本机 MySQL 的耗时。本次样本规模小，同义问题成对，命中率还受候选中相关房源占比影响。

- **排序改善**　Q35 希望拱墅区、非西向的房间近地铁并有书桌。唯一两项都满足的 E124 在 A、B、C 依次排第 12、6、5。NDCG@5 从 B 的 0.596 升到 C 的 0.752，前三仍然只有部分匹配。
- **排序退化**　Q54 排除临街和西向，希望有杂物间、厨房带门。满足两项的 E126 被词法重排从第 2 降到第 6，NDCG@5 从 0.893 降到 0.769。
- **召回遗漏**　Q45 需要买菜方便且有冰箱。纯向量前 20 没有两项都满足的单元。混合召回找回 E107、E047、E115，但重排后仍在第 14 到 16 位。只看前三是否有部分匹配会掩盖这一问题。

## 复现和校验

从项目根目录运行。默认不加载云配置，不连接 MySQL，使用内存余弦和本地 BM25，结果会和上表不同。测试套件包括保存报告的逐例回放，不要求启动数据库。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_retrieval.py tests/test_retrieval_eval.py
.\.venv\Scripts\python.exe -m evals.retrieval.run --split dev --output runtime/retrieval-dev.json
```

复现上表需要 `setup.cmd --vectors` 和项目专用的本机 MySQL。`--mysql` 自动从 `runtime/compose.env` 读取测试栈配置，拒绝非回环数据库。请从没有额外数据库环境变量的终端运行。

```powershell
.\.venv\Scripts\python.exe deploy/manage.py db --dev
.\.venv\Scripts\python.exe -X utf8 -m evals.retrieval.run --mysql --milvus --split all --index-dir runtime/retrieval-report --output runtime/retrieval-offline.json
```

云端实验直接读取根目录 `.env` 的模型配置，会产生实际费用。由 `backend.cloud` 统一计量。冷启动在固定样本上需 145 条文档向量，分为 15 批。52 个非空问题各需一次查询向量和一次重排。复用同一专用索引目录可命中文档缓存。先用 `--limit 1` 做连通性检查时，另存文件，避免覆盖完整结果。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evals.retrieval.run --cloud --mysql --milvus --split all --index-dir runtime/eval-cloud --output runtime/retrieval-cloud.json
```

核对 `runId`、`timestamp`、`dataSha256`、`codeSha256`、`split`、`embedding`、`reranker`、`mysql`、`milvus` 以及记录条数。只有 `valid`、`complete` 均为真且最终组全量齐备，才能引用最终组成绩。任何降级都会使 `valid` 为假，命令保存诊断报告后以非零状态退出。索引原文与固定语料不一致时会终止，另选目录重建。用量缺失时保留 `unsettledCny`，费用字段只统计已回执部分。勿将未结算金额计作免费。

## 数据和判分

[语料](../evals/retrieval/units.jsonl)包含 144 个虚构单元，132 个可租。它与产品演示用的 8 套样例分别存储，互不改变。每间分间有独立的 `unitId`。规则库另有 13 条有效演示条款和 1 条停用旧版，房源排名实验只检索房源。

[查询与标签](../evals/retrieval/queries.jsonl)由[固定种子的生成器](../evals/retrieval/dataset.py)生成。每组有两个近义问题，共 30 组。G01 到 G10 为开发组，G11 到 G30 为最终组。每条查询带有公开文本、硬条件、合格单元清单、相关等级和按首个不符合条件归类的排除名单。房源按生成时的模拟设施事实自动判级，命中两项偏好为 2，命中一项为 1，其余为 0，未经人工标注或审核。事实标签和偏好答案都不进入检索文本。八个空查询全部由硬过滤产生，因此只能验证空集合处理。运行 `python -m evals.retrieval.dataset` 可以重建两份固定输入。

1. 用硬条件重新计算合格编号并与冻结清单校验。查询不经过对话模型。A 为向量前 20。B 直接使用 A 和关键词前 20 的名次，按单元去重，对各路的 `1/(60+名次)` 求和，缺席计 0，同分按单元编号排序，截取前 30。C 只调整 B 的顺序。三组均在最终推荐核验和展示裁剪之前打分。
2. 相关等级大于 0 即为相关。Recall@10 的分母为全部相关单元数。NDCG@5 使用指数增益 `2^等级−1` 和折损 `log2(名次+1)`，理想排序按全体合格单元的等级降序计算。前三命中按至少一条相关记录计。没有正样本时只判空答。报告中 `records` 保留各路顺序、逐条分数、耗时、降级和失败类型。`candidate_miss`、`top3_miss`、`best_not_recalled`、`best_below_5` 分别表示候选缺失、前三未命中、最高等级未召回、最高等级排在第五名以后。
3. 在一次运行中按 A、B、C 的完成时点记录累计耗时和累计费用。A、B 共享查询向量，C 才增加重排请求。P95 为排序后的第 `ceil(0.95×样本数)` 项。总费用只计一次入库和每条 C 的累计用量，不把三列相加。

## 索引与应用接入

- FastAPI 生命周期创建一个 `Retriever(path, cloud=cloud, mysql_url=url, milvus=True, rerank=True)`，调用 `await start(units)`，退出时 `await close()`。每个索引目录由单进程单写者独占，应用和实验用不同目录。MCP 不打开索引。部署依赖见 [Milvus Lite 安装说明](https://milvus.io/docs/milvus_lite.md)和 [MySQL 中文 ngram 文档](https://dev.mysql.com/doc/refman/8.4/en/fulltext-search-ngram.html)。
- `await sync(changes)` 接受可发布的完整单元记录或含 `unitId`、`revision`、`tombstone=true` 的失效记录。可租记录必须显式标明 `AVAILABLE`。同版本重复、冲突和旧版回放会忽略，同版本下架优先。重新发布须升版。没有出现在某个增量批次里不代表下架。清单保存公开原文、版本和内容摘要。先提交失效状态，后更新外部投影。写入串行化，查询返回前再查摘要。出现同步故障后，可调用 `await sync([])` 重试。
- 只有白名单公开字段进入文档。云向量缓存以模型、维度和实际输入文本为键，每批最多 10 条。Milvus 中的规则和房源按集合分开，本地和云模型也使用不同集合。使用 FLAT 与 COSINE 精确检索，避免 Windows 中文路径下默认自动索引的本机文件编码问题。MySQL 全文表名为 `rent_retrieval_` 加索引目录摘要，正文使用 InnoDB FULLTEXT 和 ngram。单目录只应对应一个业务环境和一份语料。
- `await search(query, ids)` 的候选编号必须由上游硬过滤提供。两路都在召回前限制到相同版本集合，按 `ids` 返回排序。实际价格、可租性、通勤和时段仍需实时核验。向量不可用时用关键词和结构化候选补齐，MySQL 不可用时转本地 BM25，重排失败或返回集合不完整时保留 RRF 顺序。关闭重排会显示 `disabled`。显式离线模式与服务故障分别记录。追踪只带编号、版本、后端、降级类型和耗时。
- `await rule(text)` 只搜索适用范围内且处于左闭右开有效期的最新启用版本。标题、条款编号或主题词匹配后才可引用。未覆盖的问题返回空证据。主题词表覆盖有限，需要随新条款维护。原文链接包含版本号。R01 v2 未规定已接受后的退款金额。查询个人申请状态须走业务工具。
