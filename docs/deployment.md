# 部署与运维

Docker Compose 在本机 8080 端口运行三个发布回放案例和三个 A2A Agent。kind 脚本默认在 8082 端口提供结账演练，使用 Argo Rollouts、Istio、Prometheus 和业务服务收到的真实 HTTP 请求。Helm 用于接入已有集群和数据源。[本地启动命令](../README.md)

## Helm 接入现有集群

准备 Kubernetes、Argo Rollouts、Istio，以及能够采集稳定版和灰度版的 Prometheus。目标在每次 `setWeight` 后使用无时限暂停，Istio VirtualService 的路由名称为 `primary`。灰度权重由业务 Rollout 配置决定。

Prometheus 通过 `job`、`namespace` 和 `rollout_hash` 区分服务和版本。同一命名空间的目标使用各自的采集任务。平台按版本计算指定窗口内的总请求数与标有 `result="error"` 的请求数，再从以秒为单位的延迟直方图计算 P95。业务服务定义哪些响应计为错误。放量同时检查服务聚合指标和策略中配置的关键接口。需要读取代码证据时，将构建对应的完整 Git SHA 写入 Pod 模板注解 `preflight.io/git-sha`。

用 [values.example.yaml](../deploy/helm/values.example.yaml) 填写目标及 OIDC 配置。OIDC 客户端启用授权码流程、PKCE S256，登记 https://<工作台域名>/auth/callback。接入方签发 RS256 JWT access token，iss 和 aud 分别匹配 issuer 和 API audience，groups 为字符串数组。权限按命名空间/服务名、命名空间/* 或 * 授权，写权限同时需要 read。

| 权限 | 操作 |
| --- | --- |
| read | 查看发布、审计、策略和引用 |
| operate | 发起采样、提交事故复盘 |
| approve | 批准或驳回当前动作 |
| review | 复核事故案例并发布到知识库 |
| configure | 发布新策略版本 |
| publish | 从已登记镜像发起新的灰度 |

先创建应用命名空间，再创建两个 Secret。连接串使用 `postgresql+psycopg://`，仓库中的示例密码仅用于本地环境。

| Secret | 键 |
| --- | --- |
| preflight-database | PREFLIGHT_DATABASE_URL |
| preflight-knowledge | PREFLIGHT_KNOWLEDGE_URL |

业务库用于迁移、队列和工作流检查点。知识库需要 pgvector，初始化账号需要创建表、索引及扩展的权限。可以由 DBA 预先创建扩展。已有知识库的行会被保留，历史服务会补齐新字段及复核表。私有 GitHub 读取凭据通过 secrets.worker 引用含 PREFLIGHT_GITHUB_TOKEN 的 Secret。镜像访问凭据通过 images.pullSecrets 配置，也可改为自建镜像地址。

Chart 默认引用与 v1.1.0 对应的 GHCR 后端和前端镜像。使用自建镜像时，在 `preflight-values.yaml` 中覆盖 `images.backend` 和 `images.web`。

    helm upgrade --install release deploy/helm/agent-preflight --namespace preflight -f preflight-values.yaml --wait --timeout 8m
    kubectl -n preflight port-forward svc/release-preflight-web 8080:80

由集群 HTTPS Ingress 或 Gateway 将工作台域名转给 Web Service。Agent Service 供集群内 Worker 调用，Helm 包含依赖 CNI 支持的入站 NetworkPolicy。API 账号读取工作负载，Worker 账号额外获得配置目标的 Rollout 状态更新权限。相同命名空间的 ReplicaSet 元数据可按名读取。

下一次发现新修订时复制最新策略。已进入灰度的修订继续使用发现时的策略。`minimum_observation_seconds` 控制每阶段的最短观察时长，`minimum_requests` 控制每个版本的最少请求量。kind 结账演练默认允许达标后自动放量。Helm 接入示例默认只读。启用执行权限后，`auto_promote: false` 表示放量也需要人工审批。

将 `consecutive_passes` 设为 2 或更高，可以要求 Kubernetes 灰度在同一暂停阶段通过多个完整观察窗口。窗口不得重叠，退化、缺采和跨阶段都会中断累计。相邻有效窗口之间允许小于一个窗口长度的调度间隔，超过后重新累计。发布详情会显示当前进度，最终指标快照会保存用于判断的观察记录 ID。未配置此字段的策略默认只评估一次。

发布详情的「发布证据 → 用此快照试算阈值」可以用同一份历史指标比较原结果与候选阈值。试算包含样本量、错误率和延迟判断。每次仅评估选定窗口，原始采集缺口仍会显示为证据不足。

首次接入可在目标配置中设置 `observe_only: true`。平台保存评估建议、指标和异常调查，业务团队从已有发布流程处理灰度。Helm 仅为该目标生成读取权限。已有待审批记录在观察模式下会失效，之前已送达 Argo 的动作仍可读取执行结果。退出观察模式后，已进入观察的新修订保留当时的绑定，建议从一次新发布开始授权执行。

目标的 `scrape_max_age_seconds` 开启按 Pod 的采集校验，数值应大于 Prometheus 的抓取间隔并留出抖动余量。Prometheus 需将 Pod 名写入 `pod` 标签，Helm 会授予对应命名空间的 EndpointSlice 读取权限。评估会核对两版 Service 中的就绪 Pod。每个 Pod 都需要健康的采集状态和新鲜的请求数、错误数、延迟直方图。错误数为零时也应暴露相应序列。

在工作台的「灰度策略」里选择目标，再点「检查接入」。检查会读取 Rollout、ReplicaSet 和 Istio 路由。两版处于灰度暂停阶段时，还会验证监控采集。检查记录展示当前数据源状态，发布决策仍以正式评估的样本和策略为准。

### 从业务仓库接入

业务团队将单个目标的配置保存在自己的仓库中，可参考 [服务配置样例](../examples/onboarding/inventory.yaml)。先部署业务 Rollout 和两版 Service，确保 Prometheus 能采集指标。平台团队将该环境的所有服务配置一起传给 `render`。它校验字段、重复目标和采集任务命名，默认以只读模式登记目标。

```sh
python -m preflight.onboarding render examples/onboarding/inventory.yaml > preflight-targets.yaml
helm upgrade release deploy/helm/agent-preflight -n preflight -f preflight-values.yaml -f preflight-targets.yaml
python -m preflight.onboarding check http://127.0.0.1:8080 inventory inventory-api
```

生成文件中的 `targets` 是完整名单。已有多个目标时，将它们的 YAML 一并传给 `render`。若在 kind 环境直接管理 ConfigMap，可以用 `render --format json` 生成整个 `PREFLIGHT_ROLLOUT_TARGETS` 数组，更新后重启 API 和 Worker。检查命令使用当前工作台地址。启用了登录时，从环境变量 `PREFLIGHT_CHECK_TOKEN` 传入有读取权限的访问令牌。检测项未通过时命令返回非零退出码。验收端到端采集时，保持两版在暂停阶段，让两边都收到足量请求。

### 用运行镜像核验代码证据

在目标里添加 `source_revisions` 开启核验。它是受信任发布流水线维护的「镜像摘要 → 完整 Git SHA」映射，需同时覆盖稳定版和候选版。应在构建成功后从制品记录生成映射，选择目标集群 Pod `containerStatuses[].imageID` 实际报告的摘要类型。不同运行时可能报告镜像配置或镜像清单摘要。Helm 会为该目标添加读取 EndpointSlice 和 Pod 的权限。

评估时 Worker 核对两组就绪服务端点的运行摘要、发布注解和构建记录。通过后才读取 GitHub 差异。缺少记录、读取失败或不匹配时，工作台保留指标判断，并显示代码证据核验结果。映射的信任来源是发布流程和平台配置权限。需要签名制品时，应先由发布流程核验制品签名再写入映射。

### 从工作台发起发布

业务流水线先构建并推送镜像，再在目标的 `publish_images` 中登记「镜像引用 → 完整 Git SHA」。远程镜像使用 `registry/repository@sha256:<摘要>`。`imagePullPolicy: Never` 的本地演练可登记已导入节点的镜像标签。目标需允许执行，并给操作人授予该服务的 `read` 和 `publish`。Helm 会为启用此功能的目标授予 API 账号对指定 Rollout 的更新权限。处置灰度仍由独立的 `approve` 权限管理。

在「发起发布」选择服务和候选镜像，核对稳定版、候选版和 Git 提交，再确认。现有灰度结束且路由归稳后，平台才接受下一次发布。平台登记发布请求，更新 Rollout 的镜像和 Git 注解，再由 Argo 按业务配置启动灰度。「发布记录」显示操作人及提交结果，发现新灰度后可以跳转到指标评估。

### 关键接口灰度门槛

在目标的 `policy.endpoint_gates` 中按接口名称配置独立阈值，也可通过策略发布 API 新建策略版本。采集端需在请求计数器和延迟直方图上使用同一个 `endpoint` 标签，值采用固定路由名或路由模板。两版都需要暴露该接口的错误计数序列，即使错误数为零。

```yaml
endpoint_gates:
  priority:
    minimum_requests: 3
    max_error_rate: 5
    max_error_delta: 5
    max_latency_ratio: 2
```

Worker 使用同一采样窗口和两版标签计算服务与接口指标。任一门槛退化会进入中止审批。若没有已确认的退化，接口缺采或样本量不足会阻止放量。发布详情的策略检查标明触发规则的接口，历史试算继续使用该发布冻结的接口门槛。

## 追踪与指标

    docker compose -f compose.yaml -f compose.observe.yaml build api web
    docker compose -f compose.yaml -f compose.observe.yaml up -d --wait

在 Grafana Explore 中选择 Preflight traces，填入发布详情里的 Trace ID。链路覆盖 LangGraph 调查、A2A 调用、历史检索、可选模型和 Argo 执行。Argo 动作的 trace_id 保存于确认事件。Preflight metrics 提供 preflight_jobs、preflight_oldest_ready_job_seconds 和 preflight_expired_leases。Helm 可将 otlpEndpoint 指向自有 OTLP HTTP Collector，并让现有 Prometheus 抓取内部 API Service 的 /metrics。[本地 Grafana](http://127.0.0.1:3000/explore)

## 模型与代码差异

工作台的「事故知识库」支持查看报告及版本、上传 UTF-8 Markdown、预览、试搜和删除。上传报告沿用 [事故文档格式](../preflight/investigation/corpus/checkout-client-timeout.md)，其中 `service` 须和选中的目标服务一致。上传和删除使用目标的 `review` 权限，共享报告的删除需要全局 `read` 和 `review`。删除会让该范围内同一报告的所有版本退出后续检索，并记录操作人及时间。历史引用仍可读取旧版本原文。

Worker 支持 OpenAI 兼容的 /chat/completions。默认 Base URL 是 https://ai.weiloo.com/v1。设置 PREFLIGHT_MODEL_NAME 启用模型，联调使用 gpt-5.6-sol。通过环境变量或 Secret 提供 WEILOO_API_KEY。本地与 Compose 可参考 [.env.example](../.env.example)，PREFLIGHT_MODEL_URL 和 PREFLIGHT_MODEL_TIMEOUT_SECONDS 可覆盖地址和超时。兼容已有的 PREFLIGHT_MODEL_TOKEN。

Helm 使用 model.baseUrl、model.name、model.timeoutSeconds、model.existingSecret 和 model.secretKey。预先创建 Secret 并通过 model.existingSecret 引用。默认键为 WEILOO_API_KEY，Helm 将其只注入 Worker。

模型可使用 Agent 证据摘要。每个服务的 model_diff_enabled 默认关闭，开启后，该服务的部署代码差异也可发送到模型端点。Worker 根据保存的两版 Git SHA 取代码差异，最多送入 8 个片段、共 8,000 字符。模型结果的引用编号由 Worker 校验，代码引用指向部署提交及文件行段。超时或格式错误时，工作台保留规则结论和 Agent 证据。

### 遥测补查

为服务配置 `targets[].error_breakdown_metric`，填入计数器名称。该计数器需覆盖两版的全部请求，提供 `status_code` 和有限取值的 `error_reason` 标签，并使用与评估指标相同的 `job`、`namespace`、`rollout_hash`。如果已有请求计数器包含这些标签，可以复用它。库存示例使用 `inventory_requests_total`。

当模型提出验证请求时，LangGraph 最多通过 A2A 调用一次遥测 Agent。遥测 Agent 使用预定义 PromQL，比对本次观察快照中两版的错误分布。模型可给出响应码或原因标识，版本、时间窗口和指标名由平台绑定。分组计数须与原观察快照的请求量相符。若两版覆盖不足，页面会标记缺少分组指标。结果、查询范围、耗时和 A2A 任务 ID 随调查记录保存。

## 数据库主备参考

CloudNativePG 示例配置三个跨节点实例及一个同步备库。安装 operator 并提供三台满足反亲和调度条件的节点后，使用 preflight-business-rw Service 连接当前主库。按业务需要另外配置备份、恢复和知识库可用性。切换耗时和数据保留需要通过目标环境演练确认。[CloudNativePG 示例](../deploy/cloudnativepg/primary.example.yaml)
