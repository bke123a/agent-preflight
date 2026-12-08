# Agent Preflight

**面向 Kubernetes 灰度发布的多 Agent 决策工作台。**

新版接收部分生产流量后，值班人员需要知道故障是否集中在新版、哪些接口受影响，以及应当继续放量还是中止。Agent Preflight 用 Argo Rollouts 的修订哈希区分两版，从 Prometheus 读取同一时间窗口的指标，再由三个 Agent 调查现场遥测、GitHub 变更和历史事故。发布负责人可以复核证据、审批动作，并确认 Istio 的实际路由是否生效。

[版本与镜像](https://github.com/bke123a/agent-preflight/releases/tag/v1.1.0) · [部署与接入](docs/deployment.md) · [验收与评测](docs/verification.md)

![Agent Preflight 回放工作台](docs/workspace.png)

## 先跑一次异常演练

启动 Docker Desktop 或 Docker Engine，在项目根目录执行。

```bash
docker compose build api web
docker compose up -d --wait
```

打开 `http://127.0.0.1:8080`，点击「回放场景」并选择支付超时案例。

1. 在 10% 灰度阶段查看稳定版与灰度版的错误率和 P95 延迟。
2. 展开「异常发布调查」，查看遥测、变更和历史案例 Agent 的证据与引用。
3. 点击「批准中止」，在执行时间线确认模拟流量返回稳定版。随后可填写事故复盘，复核通过后进入知识库。

正常商品目录案例可以演练逐阶段放量，低流量案例可以演练样本不足时保持当前阶段。Compose 回放使用内置场景和演示身份，基础流程无需模型 API Key。

## 它如何决定一次灰度能否继续

| 环节 | 实现 |
| --- | --- |
| 识别并比较版本 | 读取 Argo Rollouts 的稳定和当前修订哈希，按 `namespace`、`job` 和 `rollout_hash` 区分 Prometheus 指标。服务整体达标时，关键接口仍须通过独立门槛。策略可要求多个独立观测窗口连续达标。 |
| 并行调查与补查 | LangGraph 并行调用遥测 Agent 与变更 Agent，再依据异常信号调用历史案例 Agent。可选模型综合 GitHub 差异和现场证据生成带引用的待验证假设，并可申请一次按 HTTP 状态码或错误原因的只读补查。平台固定补查版本和时间窗口。 |
| 沉淀事故记忆 | PostgreSQL 全文检索与 pgvector 词项哈希向量经 RRF 融合，支持中英文事故术语扩展、资料时间和共享范围过滤。事故复盘经审核入库，历史发布仍能查阅当时引用的文档版本。向量查询失败时降级到全文。 |
| 审批、执行和恢复 | 审批绑定修订、阶段和证据版本。Worker 通过任务租约、条件更新和执行回执处理重试与接管，经 Argo 执行动作后核对 Istio 路由。待审批的动作由授权人员确认，达标自动放量由版本化策略配置。 |

## 架构

```mermaid
flowchart LR
    UI["React 工作台"] --> API["FastAPI · OIDC 与服务权限"]
    API <--> DB[("PostgreSQL · 审批、审计、任务租约")]
    DB <--> Worker["发布 Worker"]
    Worker --> Rules["版本化策略与关键接口门槛"]
    Rules --> Prom["Prometheus · 双版本指标"]
    Worker --> Argo["Argo Rollouts · 更新发布状态"]
    Argo --> Istio["Istio · 灰度流量"]
    Worker --> Graph["LangGraph · PostgreSQL Checkpoint"]
    Graph -->|A2A| Telemetry["遥测 Agent"]
    Graph -->|A2A| Changes["变更 Agent"]
    Graph -->|A2A| History["历史案例 Agent"]
    Telemetry --> Prom
    Changes --> GitHub["GitHub · 提交与文件差异"]
    History --> Knowledge[("PostgreSQL 全文检索 + pgvector")]
    Graph <-->|证据、假设与补查请求| Model["可选 OpenAI 兼容模型"]
```

OpenTelemetry 使用同一个 Trace ID 串联工作流、A2A 调用、知识检索和发布执行。Prometheus 可采集队列积压和过期租约指标，Helm 支持 API 和 Worker 多副本、外部数据库及命名空间级目标授权。[部署与可观测性](docs/deployment.md)

**技术栈**　Python 3.12、FastAPI、LangGraph、A2A、PostgreSQL、pgvector、React、TypeScript、Kubernetes、Argo Rollouts、Istio、Prometheus、OpenTelemetry、Helm。

## 真集群演练与业务接入

安装 Docker、kind、kubectl、istioctl、curl 和 Python 3.12 后，在项目根目录执行。脚本部署本地 AMD64 集群，默认工作台地址为 `http://127.0.0.1:8082`。

```bash
python scripts/kind_demo.py up
python scripts/kind_demo.py publish v2-bad
```

Argo 从稳定版创建候选修订，Istio 将 10% 的演练流量切到新版。平台采集业务服务收到的真实 HTTP 请求。批准中止后，工作台确认路由权重归零。还可以运行 `python scripts/kind_demo.py smoke --continuous`，验证异常中止、旧审批失效，以及健康版经连续观测逐步全量。可用 `PREFLIGHT_KIND_CLUSTER` 和 `PREFLIGHT_KIND_PORT` 指定独立环境。

接入自己的服务时，在业务仓库部署 Argo Rollout、稳定版与灰度版 Service 和 Istio 路由，并为 Prometheus 暴露双版本指标。用目标 YAML 登记资源名称、查询指标、灰度策略和候选镜像，再通过接入 CLI 生成 Helm 参数。平台可先以只读模式评估，开通授权后可从工作台发起灰度并审批。[业务目标样例](examples/onboarding/inventory.yaml) · [接入步骤](docs/deployment.md#从业务仓库接入)

## 可复现的验收结果

| 范围 | 本地验收 |
| --- | --- |
| Kubernetes 灰度 | 10% 阶段，稳定版 `0/1654` 次失败，灰度版 `84/193` 次失败。中止后 90 次探测均返回稳定版，健康版本全量后 90 次探测均返回新版。 |
| 事故检索 | 20 条中英文合成查询中，相比原混合检索，Recall@2 从 68.75% 提升至 100%。4 条无匹配查询均未召回文档。 |
| 故障恢复 | 验证 Worker 重启后的任务接管和历史 Agent 不可用时的降级。三节点 kind 环境还验证了 CloudNativePG 主库故障后的自动切换。 |

验收文档记录了环境、样本、复现命令与测试边界。异常假设的五组证据对照可用 `python -m preflight.investigation.replay_eval` 运行。[完整记录](docs/verification.md)

## 开发与测试

使用 Python 3.12、Node.js 24 和 PostgreSQL。配置 `PREFLIGHT_DATABASE_URL` 后安装依赖、执行迁移，再分别启动 API、Worker 和前端。开发前端默认监听 4173，API 代理指向 8000。

```bash
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn preflight.api:app --host 127.0.0.1 --port 8000
python -m preflight.worker
npm --prefix web ci
npm --prefix web run dev
```

后端集成测试使用独立的 PostgreSQL + pgvector，测试数据库名以 `_test` 结尾。设置 `PREFLIGHT_TEST_DATABASE_URL`、`PREFLIGHT_KNOWLEDGE_TEST_URL` 和 `PREFLIGHT_DATABASE_URL`。浏览器测试默认使用 `8080` 的 Compose 环境，可用 `PREFLIGHT_E2E_URL` 覆盖。

```bash
ruff check .
ruff format --check .
pytest
alembic check
npm --prefix web run build
npm --prefix web exec -- playwright install chromium
npm --prefix web run test:e2e
```

历史 Agent 初始化时导入四篇内置事故案例。要导入自己的报告，可配置 `PREFLIGHT_KNOWLEDGE_URL` 并执行 `python -m preflight.investigation.knowledge_cli import report.md`。[事故文档格式](preflight/investigation/corpus/checkout-client-timeout.md)
