# 部署与运维

Docker Compose 运行三个内置发布案例和三个 A2A Agent，默认只监听本机。kind 用 Argo Rollouts、Istio、Prometheus 和真实 HTTP 请求复现结账灰度。Helm 将工作台接入已有集群和数据源。

## Helm 接入现有集群

准备 Kubernetes、Argo Rollouts、Istio，以及能够采集稳定版和灰度版的 Prometheus。目标在每次 setWeight 后使用无时限暂停，Istio VirtualService 的路由名称为 primary。Prometheus 通过 job、namespace 和 rollout_hash 区分服务及副本。每个服务在同一命名空间使用独立的抓取 job，计数器通过 result="error" 标注失败，延迟用以秒为单位的直方图。将构建传来的完整 Git SHA 写入 Pod 模板注解 preflight.io/git-sha。

用 [values.example.yaml](../deploy/helm/values.example.yaml) 填写目标及 OIDC 配置。OIDC 客户端启用授权码流程、PKCE S256，登记 https://<工作台域名>/auth/callback。接入方签发 RS256 JWT access token，iss 和 aud 分别匹配 issuer 和 API audience，groups 为字符串数组。权限按命名空间/服务名、命名空间/* 或 * 授权，写权限同时需要 read。

| 权限 | 操作 |
| --- | --- |
| read | 查看发布、审计、策略和引用 |
| operate | 发起采样、提交事故复盘 |
| approve | 批准或驳回当前动作 |
| review | 复核事故案例并发布到知识库 |
| configure | 发布新策略版本 |

在应用命名空间预先创建两个 Secret。连接串使用 postgresql+psycopg://，仓库中的示例密码仅用于本地环境。

| Secret | 键 |
| --- | --- |
| preflight-database | PREFLIGHT_DATABASE_URL |
| preflight-knowledge | PREFLIGHT_KNOWLEDGE_URL |

业务库用于迁移、队列和工作流检查点。知识库需要 pgvector，初始化账号需要创建表、索引及扩展的权限。可以由 DBA 预先创建扩展。已有知识库的行会被保留，历史服务会补齐新字段及复核表。需要私有 GitHub 读取凭据或模型时，用 secrets.worker 指定额外 Secret，键为 PREFLIGHT_GITHUB_TOKEN、PREFLIGHT_MODEL_URL、PREFLIGHT_MODEL_NAME、PREFLIGHT_MODEL_TOKEN。镜像访问凭据通过 images.pullSecrets 配置，也可改为自建镜像地址。

    helm upgrade --install release deploy/helm/agent-preflight --namespace preflight --create-namespace -f preflight-values.yaml --wait --timeout 8m
    kubectl -n preflight port-forward svc/release-preflight-web 8080:80

由集群 HTTPS Ingress 或 Gateway 将工作台域名转给 Web Service。Agent Service 供集群内 Worker 调用，Helm 包含依赖 CNI 支持的入站 NetworkPolicy。API 账号读取工作负载，Worker 账号额外获得配置目标的 Rollout 状态更新权限。相同命名空间的 ReplicaSet 元数据可按名读取。

下一次发现新修订时复制最新策略。已进入灰度的修订继续使用发现时的策略。kind 默认允许自动放量，Helm 接入示例要求每次放量经过人工批准。

## 追踪与指标

    docker compose -f compose.yaml -f compose.observe.yaml up -d --wait

在 Grafana Explore 中选择 Preflight traces，填入发布详情里的 Trace ID。链路覆盖 LangGraph 调查、A2A 调用、历史检索、可选模型和 Argo 执行。Argo 动作的 trace_id 保存于确认事件。Preflight metrics 提供 preflight_jobs、preflight_oldest_ready_job_seconds 和 preflight_expired_leases。Helm 可将 otlpEndpoint 指向自有 OTLP HTTP Collector，并让现有 Prometheus 抓取内部 API Service 的 /metrics。[本地 Grafana](http://127.0.0.1:3000/explore)

模型使用 OpenAI 兼容的 /chat/completions 接口和 JSON 返回。设置 PREFLIGHT_MODEL_URL 为包含 /v1 的服务地址。启用后，Worker 将限定数量的证据摘要发送给配置的推理服务。Worker 校验模型返回的证据编号，超时或格式错误时保留规则和 Agent 证据。

## 数据库主备参考

CloudNativePG 示例配置三个跨节点实例及一个同步备库。安装 operator 并提供三台满足反亲和调度条件的节点后，使用 preflight-business-rw Service 连接当前主库。按业务需要另外配置备份、恢复和知识库可用性。切换耗时和数据保留需要通过目标环境演练确认。[CloudNativePG 示例](../deploy/cloudnativepg/primary.example.yaml)
