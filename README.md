# Agent Preflight

Agent Preflight 是面向值班人员的灰度发布工作台。它把新旧版本的流量、指标差异、变更记录和审批放在同一张发布单上。发布负责人可以核对证据、批准中止，并从执行时间线确认流量已回到稳定版。

![Agent Preflight 工作台](docs/workspace.png)

## v0.2 · Kubernetes 真实灰度

结账示例在本地 kind 集群运行。Argo Rollouts 管理 10% 和 50% 灰度，Istio 分配测试请求，`monitoring` 命名空间中的 Prometheus 按 ReplicaSet 分组采集错误率、请求量和 P95 延迟。工作台自动发现暂停的发布，保留每个阶段的证据和审批记录。样本不足或指标不可用时，发布保持暂停。异常版获得审批后由 Argo 中止，审批过期时接口返回 HTTP 409。

在 Docker Desktop 已启动且 `kind`、`kubectl`、`istioctl` 和 `curl` 可用的环境中执行以下命令。部署脚本针对本地 Linux AMD64 容器，使用 Kubernetes 1.32.2、Argo Rollouts 1.8.3 和 Istio 1.25.5。

```bash
python scripts/kind_demo.py up
python scripts/kind_demo.py publish v2-bad
```

打开 [集群工作台](http://127.0.0.1:8082)，等待第一份指标快照约 35 秒，再批准中止。该环境使用两个 API 副本、两个 Worker 副本和单实例 PostgreSQL。镜像构建参数决定示例新版是否出现支付超时，错误率来自实际发送的 HTTP 请求。

如需一键验证整条链路，在集群没有待审批发布时执行以下命令。它会触发三次测试发布并自动批准第一次中止。

```bash
python scripts/kind_demo.py smoke
```

验证脚本分开检查 Argo 与 Istio 的路由配置和客户端实际收到的版本，允许 Envoy 分发路由所需的短暂时间。可用的 Git 提交注解会生成 GitHub 比较链接，示例中的超时设置来自镜像构建参数。

## v0.1 · 本地回放

| 场景 | 工作台中的结果 |
| --- | --- |
| 结账服务支付超时 | 在 10% 阶段触发阈值并等待审批。批准后，回放执行器中止灰度，流量归零并记录审计。 |
| 商品目录服务正常 | 在 10% 和 50% 两个阶段分别评估，策略通过后推进到 100%。 |
| 库存同步请求过少 | 保持当前流量。重新采样会生成一份新的证据快照。 |

回放模式使用固定的指标和变更记录、真实 PostgreSQL 以及独立的沙箱执行事务。回放和本地集群均使用固定的演示审批身份。多 Agent、RAG、数据库主备切换属于后续里程碑，详见 [PRD](PRD.md)。

## 快速启动

安装并启动 Docker Desktop，然后在项目根目录运行。

```bash
docker compose up --build -d --wait
```

打开 [发布工作台](http://127.0.0.1:8080)。首次启动自动创建三个场景，可以点击「回放场景」反复创建独立的发布记录。数据库通过 Docker 卷保存审批和审计。设置 `PREFLIGHT_WEB_PORT` 可切换网页端口。执行以下命令可以同时运行两个 Worker。

```bash
docker compose up --scale worker=2 -d
```

```bash
docker compose logs -f api worker
docker compose down
```

## 开发

创建 PostgreSQL 数据库，设置 `PREFLIGHT_DATABASE_URL`，默认连接为 `postgresql+psycopg://preflight:preflight@127.0.0.1:5432/preflight`。使用 Python 3.12 和 Node.js 24。

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux: source .venv/bin/activate
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn preflight.api:app --host 127.0.0.1 --port 8000
```

在第二个终端激活虚拟环境，并使用同一数据库地址运行 Worker。

```bash
python -m preflight.worker
```

在第三个终端启动网页。网页通过代理访问 API，打开 [开发工作台](http://127.0.0.1:4173)，也可以打开 [OpenAPI 文档](http://127.0.0.1:8000/docs)。

```bash
cd web
npm ci
npm run dev
```

## 执行与恢复

```mermaid
flowchart LR
    UI["React 发布工作台"] --> API["FastAPI"]
    API --> DB[("PostgreSQL")]
    DB --> Worker["任务 Worker"]
    Worker --> Evidence["指标评估与证据"]
    Worker --> Publisher["沙箱发布执行器"]
    Evidence --> DB
    Publisher --> State[("沙箱状态与动作回执")]
    State --> Worker
```

- 审批绑定证据快照、目标版本和灰度阶段。审批与执行任务在同一事务写入，重复提交只返回同一审批结果。
- Worker 从 PostgreSQL 领取有期限的任务租约。租约到期后，其他 Worker 可接手，旧租约不能覆盖新结果。
- 沙箱执行器在独立事务里更新流量并写动作回执。即使 Worker 在执行完成后中断，接手者也能先读回执确认结果，同一动作只改变一次阶段。
- PostgreSQL 是此部署的单实例依赖。Compose 的两个 Worker 用于验证任务接管，多节点数据库切换属于后续验收。

## 验证

`PREFLIGHT_TEST_DATABASE_URL` 指向独立的 PostgreSQL 测试库，库名以 `_test` 结尾。测试会清空该库中的项目数据。

```bash
ruff check .
ruff format --check .
pytest
alembic check
```

浏览器测试默认使用 Compose 的 `8080` 端口。可设置 `PREFLIGHT_E2E_URL` 测试其他运行中的环境。

```bash
cd web
npm run build
npx playwright install chromium
npm run test:e2e
```
