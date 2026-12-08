# Agent Preflight

[v1.1.0 发布与镜像](https://github.com/bke123a/agent-preflight/releases/tag/v1.1.0)

Agent Preflight 是一个灰度发布决策工作台。新版上线先接收少量流量，工作台找到 Argo 中的稳定版和灰度版，对比同一时间窗口内的指标。新版结账失败率升高时，三个 Agent 分工调查遥测、GitHub 变更和历史事故。值班人员复核证据后可以中止灰度，再核对旧版是否收回流量。

![Agent Preflight 回放工作台示例](docs/workspace.png)

## 本地回放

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

发布脚本更新 Rollout 的镜像和 Pod 模板注解。Argo 创建新的 ReplicaSet，Istio 按演练配置将 10% 的流量分给灰度服务。工作台读取实际版本哈希和路由权重，用 Prometheus 区分两版请求。默认在发现灰度后约 35 秒开始采样，实际时间受策略和数据源影响。两版具备完整 Git SHA 且仓库可访问时，变更证据可包含提交、关联 PR 和文件差异。面板上的「批准中止」会触发 Argo 动作。[打开集群工作台](http://127.0.0.1:8082)

```bash
python scripts/kind_demo.py smoke --continuous
```

该命令发布三个测试修订，验证故障中止、旧审批返回 HTTP 409，以及健康版在 10% 和 50% 分别通过两个独立窗口后全量。脚本用 HTTP 请求验证 Envoy 实际路由。可用 `PREFLIGHT_KIND_CLUSTER` 和 `PREFLIGHT_KIND_PORT` 指定独立演练环境，并用 `PREFLIGHT_ARGO_MANIFEST` 指定本地 Argo 安装文件。

接入自己的服务时，在业务仓库维护一份目标 YAML，列出 Rollout、路由和指标映射。接入 CLI 可以生成部署参数并检查接入。镜像与 Git SHA 的核验可按目标启用。[部署与接入](docs/deployment.md)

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

- **灰度与审批。** 平台按服务聚合请求数、错误率和 P95 延迟。每次发布保存策略快照，支持多个连续达标窗口，以及基于单份历史快照的只读阈值试算。审批绑定目标修订、灰度阶段、观察记录和调查摘要指纹。审批和任务在同一事务写入，Worker 接手后先核对动作是否已执行。工作台通过轮询更新发布进度。
- **调查与记忆。** LangGraph 先并行路由遥测和变更 Agent，按信号检索历史事故，需要时返回遥测 Agent 补查。同一观察使用一个持久化检查点。事故经人工复核才进入记忆。更正生成新版本，已归档发布能打开当时版本的原文。
- **检索与模型。** PostgreSQL 全文检索与 pgvector 词项哈希向量使用倒数排名融合，支持中英文事故术语扩展，并按资料时间和共享范围过滤。向量查询失败时可降级到全文。可选 OpenAI 兼容模型产出带引用的假设，并可发起一次按 HTTP 状态码或错误原因的同窗口补查。平台校验结构化请求，再由 LangGraph 通过 A2A 调用遥测 Agent。放量和中止由策略和授权人决定。
- **部署与可观测性。** Helm 支持多副本、命名空间级目标权限、OIDC 和外部数据库。OTLP 链路覆盖 A2A、图、检索和执行。队列年龄与过期租约可由 Prometheus 抓取。[部署与运维](docs/deployment.md)

当前面向单集群内多个服务的灰度发布。回放环境使用内置场景模拟发布动作，真实集群模式通过 Argo Rollouts 执行并确认动作。Agent 的遥测补查使用固定的只读工具，当前工具调用协议为结构化 JSON 和 A2A。

## 导入与评测

用同一条库存代码假设回放五种现场证据。两组案例有相同的灰度错误率，实际失败原因不同。其他案例覆盖灰度指标缺失、分组错误数和快照对不上、Prometheus 不可用。命令运行实际 LangGraph 和遥测验证逻辑，用固定假设和指标样本复现这些场景。每个案例同时检查查询次数和检查点复用。CI 使用同一命令。

```bash
python -m preflight.investigation.replay_eval
```

历史 Agent 初始化时会导入四篇内置事故案例。也可以设置 `PREFLIGHT_KNOWLEDGE_URL`，用命令行导入自己的版本化 Markdown。原文、分段、全文检索数据和向量都保存在知识库中。[事故文档样例](preflight/investigation/corpus/checkout-client-timeout.md)

```bash
python -m preflight.investigation.knowledge_cli import report.md
python -m preflight.investigation.knowledge_cli show checkout-client-timeout 1
```

## 开发与测试

使用 Python 3.12 和 Node.js 24。先启动 PostgreSQL 并设置 `PREFLIGHT_DATABASE_URL`。安装依赖后执行迁移，再在独立终端启动 API、Worker 和前端。开发前端默认监听本机 4173 端口，并将 API 请求代理到 8000 端口。

```bash
python -m pip install -e ".[dev]"
alembic upgrade head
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
npm --prefix web exec -- playwright install chromium
npm --prefix web run test:e2e
```

检索和诊断评测命令、Kubernetes 演练及数据库故障恢复结果见 [验收与评测](docs/verification.md)。
