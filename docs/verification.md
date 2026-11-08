# 验收与评测

以下记录来自 2026 年 12 月 1 日至 8 日的回放、集群演练和离线评测。浏览器回放使用 Docker Compose、PostgreSQL 17、pgvector 0.8.1 和 Playwright。灰度演练使用 kind 单节点集群，其中运行两个 API 副本和两个 Worker 副本。Prometheus 从真实业务请求采集演练指标。数据库自动切换使用独立的三节点 kind 集群。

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

在独立 pgvector 数据库中设置 `PREFLIGHT_KNOWLEDGE_URL`，导入案例后执行评测。此处通配符命令使用 Bash。PowerShell 下可用 `(Get-ChildItem examples/knowledge/benchmark/*.md).FullName` 展开文件路径。

    python -m preflight.investigation.knowledge_cli import preflight/investigation/corpus/*.md
    python -m preflight.investigation.knowledge_cli evaluate examples/knowledge/retrieval-cases.yaml --top-k 2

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

前三个命令会在指定的 kind 集群创建测试修订。`resilience` 还会重启该集群的 Worker 并临时关闭历史 Agent。数据库故障脚本单独创建和回收 PostgreSQL 容器。

### PostgreSQL 故障恢复

故障脚本在独立 Docker 网络创建 PostgreSQL 17 主库和同步备库。API 写入审批，Worker 执行沙箱动作后保留未确认的任务。停止主库时，审批接口返回 HTTP 503。手动提升备库后，API 重试同一个审批，Worker 用已复制的执行回执恢复任务。实际检查只有一个执行任务、一份回执和一条确认事件。本地一次演练从开始停止主库到重试成功用时 5.78 秒，包括容器操作和接口的失败等待。GitHub CI 运行同一脚本。

另在三个 kind 节点上部署仓库的 CloudNativePG 示例。通过 `preflight-business-rw` 写入一条记录，删除当前主库 Pod，等待主库从 `preflight-business-1` 自动换到 `preflight-business-2`，再用同一个 Service 写入并读回两条记录。备份恢复和生产环境恢复时间仍需按实际部署拓扑验收。

### 连续灰度

`smoke --continuous` 先验证故障中止和失效审批，再为健康版本发布连续两次达标的策略。在本地 kind 集群，10% 和 50% 两个阶段各记录两份互不重叠的达标快照。中止后 90 次请求全部到旧版，将健康版放量到 100% 后 90 次请求全部到新版。GitHub Actions 在独立集群运行同一套验收。

## 外部服务接入和调查对照

在单独的 kind 集群接入独立 `inventory-api` 仓库，通过登记 CLI 生成目标环境配置。接入检查通过，Worker 对库存 Rollout 的状态写入授权检查返回拒绝。第一份快照记录稳定版 0/1468、灰度版 76/175，灰度继续暂停在 10%。

重新部署同一个库存镜像验证了两个场景。正确的 Git 注解得到「镜像核验通过」和 GitHub 文件差异。将注解改成稳定版提交后，同一个灰度镜像触发不匹配，GitHub 差异被抑制，两次观测均判定指标退化，发布保持只读。

另一次库存演练在切换到只读模式后验证了旧审批失效，流量保持稳定版 90%、灰度版 10%。在按 Pod 检查采集的配置下，缺少 `pod` 标签会导致自检报告两组就绪实例的采集缺口。补齐标签后，最近两分钟的快照读取到稳定版 5,258 次请求和灰度版 611 次请求。

### 模型调用与遥测补查

在可执行模式下，用库存稳定版 `162a360` 和故障版 `b90dfc3` 验证代码调查。模型成功时引用了新增的 503 分支，快照记录稳定版 0/2,039 次失败、灰度版 93/206 次失败。模型超时时，工作台仍保留指标和已有证据。两种情况下，人工批准中止后平台都确认灰度权重归零。另一次把模型超时从 12 秒调到 25 秒后，约 47 秒生成调查和代码引用，灰度保持 10% 待审批。该次发布 ID 为 `6cc10b13-3730-498c-893f-ccea0e8059e1`，调查 Trace ID 为 `0a1e1f6527eac8779182198a38cdedc1`。[库存故障版代码](https://github.com/bke123a/inventory-api/blob/b90dfc3111a207537544c417e9cfd931ed7f67f1/inventory.py#L17-L25)

另用独立 Prometheus 和分组指标做了受控实验，两组各 96 次请求，目标 503 在稳定版出现 0 次，在灰度版出现 48 次。补查对正确原因返回「数据支持假设」，对错误原因返回「数据未支持假设」，对缺失指标返回「缺少分组指标」。实际 Weiloo 模型也根据代码差异触发了补查。接入服务需要给两版同时提供分组指标，才能在真实灰度中复现这一验证。[分组指标约定](deployment.md#遥测补查)

### 诊断对照

使用当前 Weiloo 模型和 5 份预先标注的演练与合成案例，分三组发送相同候选原因和不同证据。标准答案留在评测端。命令同时统计正确诊断、证据不足时的正确保留判断、引用越界和请求耗时。

| 输入证据 | 正确数 | 证据不足时正确保留判断 | 平均单次耗时 |
| --- | ---: | ---: | ---: |
| 现场指标和日志摘要 | 4/5 | 2/2 | 2.71 秒 |
| 加入发布代码差异 | 5/5 | 2/2 | 2.56 秒 |
| 再加入历史证据 | 5/5 | 2/2 | 2.25 秒 |

    python -m preflight.investigation.diagnosis_eval examples/knowledge/diagnosis-cases.yaml

这次新增的正确答案来自结账超时的代码证据。第三组使用冻结的历史证据片段，评估它们进入模型后的效果。真实事故语料上的端到端检索和人工定位耗时需要组织数据和参与者才能衡量。

## 交付边界

OIDC 使用签名令牌和模拟 JWKS 验证，仍需接入真实组织的身份服务。部署使用可信构建映射时，镜像签名由发布系统负责。页面通过轮询更新，断开期间的历史依据 PostgreSQL 快照和时间线恢复。
