# Agent Preflight

Agent Preflight 是面向值班人员的灰度发布工作台。它把新旧版本的流量、指标差异、变更记录和审批放在同一张发布单上。发布负责人可以核对证据、批准中止，并从执行时间线确认流量已回到稳定版。

![Agent Preflight 工作台](docs/workspace.png)

## v0.1 · 本地回放

| 场景 | 工作台中的结果 |
| --- | --- |
| 结账服务支付超时 | 在 10% 阶段触发阈值并等待审批。批准后，回放执行器中止灰度，流量归零并记录审计。 |
| 商品目录服务正常 | 在 10% 和 50% 两个阶段分别评估，策略通过后推进到 100%。 |
| 库存同步请求过少 | 保持当前流量。重新采样会生成一份新的证据快照。 |

当前版本使用固定的指标和变更记录、真实 PostgreSQL 以及独立的沙箱执行事务。本地审批使用固定的沙箱角色。真实 Argo 接入、多 Agent、RAG 和数据库主备切换分别由后续里程碑覆盖，详见 [PRD](PRD.md)。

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
