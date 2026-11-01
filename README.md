# Agent Preflight

Agent Preflight 是一个灰度发布决策工作台。新版上线先接收少量流量，工作台找到 Argo 中的稳定版和灰度版，对比同一时间窗口内的指标。新版结账失败率升高时，三个 Agent 分工调查遥测、GitHub 变更和历史事故。值班人员复核证据后可以中止灰度，再核对旧版是否收回流量。

![Agent Preflight 工作台](docs/workspace.png)

## 五分钟试用

安装并启动 Docker Desktop，在项目根目录运行。

```bash
docker compose build api web
docker compose up --wait -d
```

在工作台选择「回放场景」。支付超时案例停在 10% 等待审批，正常商品目录案例逐阶段放量，低流量案例保持当前阶段。支付超时案例可从调查面板检查 A2A 任务和引用，确认中止后填写复盘。Compose 使用固定的演示身份，复核步骤可由该身份演示。业务与知识库分别使用持久化卷。[打开回放工作台](http://127.0.0.1:8080)

## 真实 Kubernetes 灰度

在 Docker、kind、kubectl、istioctl、curl 和 Python 3.12 可用后执行。脚本部署本地 AMD64 集群，使用 Argo Rollouts 1.8.3、Istio 1.25.5 和 Prometheus。

```bash
python scripts/kind_demo.py up
python scripts/kind_demo.py publish v2-bad
```

发布脚本改变 Rollout 的镜像和 Pod 模板注解。Argo 创建新的 ReplicaSet，Istio 给新 ReplicaSet 所在的灰度服务分配 10% 流量。工作台读取真实版本哈希和路由权重，用 Prometheus 区分新旧请求，约 35 秒后显示首份评估。构建 SHA 可用时，变更证据包含 GitHub 提交、PR 和变更文件。面板上的「批准中止」会触发 Argo 动作。[打开集群工作台](http://127.0.0.1:8082)

```bash
python scripts/kind_demo.py smoke
```

Smoke 运行三次测试发布，验证真实故障中止、旧审批 HTTP 409 和健康版从 10% 到 50% 再到 100%。脚本用 HTTP 请求验证 Envoy 实际路由。已有待审批发布时，可以通过 PREFLIGHT_KIND_CLUSTER 和 PREFLIGHT_KIND_PORT 指向独立演练环境。已有本地并核对过的 Argo 安装文件可通过 PREFLIGHT_ARGO_MANIFEST 提供。

## 架构

```mermaid
flowchart LR
    UI["React 工作台"] --> API["FastAPI · OIDC 与服务权限"]
    API --> DB[("PostgreSQL · 审批、审计、任务租约")]
    DB --> Worker["Worker"]
    Worker --> Rules["Prometheus 与版本化策略"]
    Rules --> DB
    Worker --> Argo["Argo Rollouts · 条件更新和状态确认"]
    Worker --> Graph["LangGraph · PostgreSQL 检查点"]
    Graph --> T["A2A 遥测 Agent"]
    Graph --> C["A2A 变更 Agent"]
    T --> H["A2A 历史案例 Agent"]
    C --> H
    H --> Memory[("全文检索 + pgvector")]
    H --> Verify["按条件复核新旧指标"]
    Verify --> DB
    API --> Memory
```

- **灰度与审批。** 每个服务配置指标来源和策略，发布保存策略快照。审批绑定目标修订、灰度阶段、观察记录和调查摘要指纹。调查补齐后，已打开的旧审批需要重新确认。审批和任务在同一事务写入，Worker 接手后先查询已发生的动作。
- **调查与记忆。** LangGraph 先并行路由遥测和变更 Agent，按信号检索历史事故，需要时返回遥测 Agent 补查。同一观察使用一个持久化检查点。事故经人工复核才进入记忆。更正生成新版本，已归档发布能打开当时版本的原文。
- **检索与模型。** 全文与 pgvector 哈希向量使用倒数排名融合，检索受时间和范围限制。导入的共享案例可以按依赖召回，工作台提交的事故只在本服务检索。向量查询失败时可以降级到关键词。可选 OpenAI 兼容模型填写有出处的待验证假设，放量和中止由策略和授权人决定。
- **部署与可观测性。** Helm 支持多副本、命名空间级目标权限、OIDC 和外部数据库。OTLP 链路覆盖 A2A、图、检索和执行。队列年龄与过期租约可由 Prometheus 抓取。[部署与运维](docs/deployment.md)

## 导入与评测

用同一条库存代码假设回放五种现场证据。两组案例有相同的灰度错误率，实际失败原因不同。其他案例覆盖灰度指标缺失、分组错误数和快照对不上、Prometheus 不可用。命令运行实际 LangGraph 和遥测验证逻辑，用固定假设和指标样本复现这些场景。每个案例同时检查查询次数和检查点复用。CI 使用同一命令。

```bash
python -m preflight.investigation.replay_eval
```

在有 PREFLIGHT_KNOWLEDGE_URL 的环境运行下列命令。用版本化 Markdown 描述事故症状、根因、验证和处置。评测包含相似故障、共享依赖、知识发布时间和缺少相关证据的情况。[事故文档样例](preflight/investigation/corpus/checkout-client-timeout.md)

```bash
python -m preflight.investigation.knowledge_cli import report.md
python -m preflight.investigation.knowledge_cli show checkout-client-timeout 1
python -m preflight.investigation.knowledge_cli evaluate examples/knowledge/retrieval-cases.yaml --top-k 2
```

## 开发与测试

使用 Python 3.12 和 Node.js 24。设置 PREFLIGHT_DATABASE_URL 后运行 alembic upgrade head。API、Worker 和 Web 开发服务器分别运行以下命令。

```bash
python -m pip install -e ".[dev]"
uvicorn preflight.api:app --host 127.0.0.1 --port 8000
python -m preflight.worker
npm --prefix web ci
npm --prefix web run dev
```

后端集成测试使用独立的 PostgreSQL + pgvector，数据库名以 _test 结尾。设置 PREFLIGHT_TEST_DATABASE_URL、PREFLIGHT_KNOWLEDGE_TEST_URL 和 PREFLIGHT_DATABASE_URL，再运行测试。浏览器测试以默认 8080 的 Compose 环境为目标，PREFLIGHT_E2E_URL 可覆盖地址。

```bash
ruff check .
ruff format --check .
pytest
alembic check
npm --prefix web run build
npm --prefix web exec playwright install chromium
npm --prefix web run test:e2e
```

设计目标见 [PRD](PRD.md)。验证场景、测量结果及已知边界见 [v1.0 验证记录](docs/verification.md)。
