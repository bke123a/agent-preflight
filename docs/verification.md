# v1.0 验证记录

试验时间为 2026 年 12 月 1 日。回放使用 Docker Desktop、PostgreSQL 17、pgvector 0.8.1 和 Playwright。集群测试使用独立 kind 单节点集群，包含两个 API 副本和两个 Worker 副本。结账延迟由示例服务生成，Prometheus 指标统一从真实 HTTP 请求采集。

| 范围 | 验证结果 |
| --- | --- |
| A01 回放 | Playwright 覆盖创建异常回放、A2A 调查完成、审批中止、复盘复核入库和重新采样。 |
| A02 真实 Kubernetes | 在 10% 灰度中记录稳定版 0/1654 请求失败，灰度版 84/193 请求失败。批准中止后，90 个探测请求均返回稳定版。健康版依次放量至 50% 和 100%，随后 90 个请求均返回新版。 |
| A03 Worker 重启 | 在独立 kind 集群发布异常版本并删除两个 Worker Pod。新的 Worker 完成采样与降级调查。LangGraph 检查点恢复另外由集成测试验证。 |
| A04 丢失动作回执 | PostgreSQL 集成测试终止已经执行沙箱放量的进程，再由另一 Worker 接手。接手方读取回执，同一审批只推进一次。真实 Argo 场景验证了条件更新和结果确认。 |
| A05 审批并发和失效 | 数据库测试覆盖并发提交只生成一条执行任务、调查补齐后旧审批返回 409、OIDC 签名与服务授权。kind 中部署更新的修订后，旧审批返回 409。 |
| A06 降级 | 停止 kind 历史 Agent。遥测和变更正常返回，历史标记不可用，灰度保持 10%。人工中止后恢复历史 Agent。后端测试通过模拟向量 SQL 错误和模型错误响应验证降级。 |
| A07 数据库主备 | 在三节点 kind 集群部署 CloudNativePG 1.28.1 同步复制。删除主库 Pod 后自动切换到备库，原读写 Service 在一次演练中约 4.42 秒后重新写入，切换前提交的探测记录仍可读取。应用层故障脚本另行验证审批重试和 Worker 幂等确认。 |
| A08 RAG | 以九个合成案例对照全文、哈希向量和混合检索，包含六个正例和三个无匹配负例。单 Agent 与多 Agent 的大样本对照仍待补充。 |
| A09 部署 | 通过 Alembic 迁移检查、前端构建和 Helm 校验。Helm 在独立命名空间用本地镜像和演示身份实际部署了 API、Worker、Web 和三个 Agent。 |
| 观测 | Tempo 通过同一个 Trace ID 返回 Worker、三个远程 Agent 和知识检索的 span。Prometheus 查询返回实际采集的任务队列年龄。 |

## RAG 评测

九个案例对照四篇内置事故文档。以下耗时为本机 Docker 中的一次运行，时间只含检索，引用比对使用保存的版本原文。

| 检索方式 | Recall@2 | MRR | 负例有返回比例 | 引用行匹配 | 平均耗时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 全文 | 1.00 | 1.00 | 0/3 | 100% | 3.53 ms |
| pgvector 哈希向量 | 1.00 | 1.00 | 0/3 | 100% | 2.81 ms |
| 混合 | 1.00 | 1.00 | 0/3 | 100% | 3.83 ms |

样本只检验本仓库的评测集，三条检索路线在该样本上的排名结果相同。当前向量以词项哈希构建，跨表述语义召回与真实事故误判率需要更大评测集。历史案例中的根因作为验证线索，工作台只复核已有同窗口指标。按支付渠道和耗时分桶的现场根因验证仍需业务侧指标。

### 中英文补充评测

8 篇合成事故报告覆盖连接池、限流、迁移、库存预留和重试。20 个查询包含 16 个相关查询和 4 个无匹配查询。默认混合检索扩展已维护的中英文事故术语，并校验哈希向量候选与原始或扩展词项有交集。原混合检索保留为评测基线。

| 检索方式 | Recall@2 | MRR | 相关查询平均精确率 | 负例有返回比例 | 引用行匹配 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 全文 | 50.00% | 0.5000 | 40.63% | 0/4 | 100% |
| pgvector 哈希向量 | 68.75% | 0.6875 | 59.38% | 1/4 | 100% |
| 原混合检索 | 68.75% | 0.6875 | 53.13% | 1/4 | 100% |
| 当前混合检索 | 100% | 1.0000 | 87.50% | 0/4 | 100% |

在独立 pgvector 数据库中执行以下命令。CI 会检查召回、无匹配查询和引用原文，评测样例只导入测试库。

    python -m preflight.investigation.knowledge_cli import examples/knowledge/benchmark/*.md
    python -m preflight.investigation.knowledge_cli evaluate examples/knowledge/bilingual-cases.yaml --top-k 2

## 复现

    python scripts/kind_demo.py smoke
    python scripts/kind_demo.py smoke --continuous
    python scripts/kind_demo.py resilience
    python -m scripts.database_failover

运行以上命令会创建测试修订。resilience 会重启该演练环境的 Worker 并临时关闭历史 Agent。复现检索时，在 pgvector 环境导入内置文档，再执行 evaluate。

### PostgreSQL 故障恢复

故障脚本在独立 Docker 网络创建 PostgreSQL 17 主库和同步备库。API 写入审批，Worker 执行沙箱动作后保留未确认的任务。停止主库时，审批接口返回 HTTP 503。手动提升备库后，API 重试同一个审批，Worker 用已复制的执行回执恢复任务。实际检查只有一个执行任务、一份回执和一条确认事件。本地一次演练从开始停止主库到重试成功用时 5.78 秒，包括容器操作和接口的失败等待。GitHub CI 运行同一脚本。

另在三个 kind 节点上部署仓库的 CloudNativePG 示例。通过 `preflight-business-rw` 写入一条记录，删除当前主库 Pod，等待主库从 `preflight-business-1` 自动换到 `preflight-business-2`，再用同一个 Service 写入并读回两条记录。备份恢复和生产环境恢复时间仍需按实际部署拓扑验收。

### 连续灰度

`smoke --continuous` 先验证故障中止和失效审批，再为健康版本发布连续两次达标的策略。在本地 kind 集群，10% 和 50% 两个阶段各记录两份互不重叠的达标快照。中止后 90 次请求全部到旧版，将健康版放量到 100% 后 90 次请求全部到新版。GitHub Actions 在独立集群运行同一套验收。

    python -m preflight.investigation.knowledge_cli import preflight/investigation/corpus/checkout-client-timeout.md preflight/investigation/corpus/checkout-provider-latency.md preflight/investigation/corpus/checkout-cold-cache.md preflight/investigation/corpus/catalog-dependency-latency.md
    python -m preflight.investigation.knowledge_cli evaluate examples/knowledge/retrieval-cases.yaml --top-k 2

## 交付边界

OIDC 使用签名令牌和模拟 JWKS 验证，仍需接入真实组织的身份服务。模型合同使用 HTTP 替身测试，线上模型的质量、延迟与成本待实测。GitHub 证据依赖部署注解和 GitHub API，镜像摘要的签名证明仍由发布系统提供。页面通过轮询更新，断开期间的历史依据 PostgreSQL 快照和时间线恢复。
