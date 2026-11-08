export type ReleaseStatus =
  | "analyzing" | "approval" | "executing" | "paused" | "promoted" | "aborted" | "needs_review" | "superseded";

export interface Release {
  id: string;
  scenario: string;
  source: "replay" | "kubernetes";
  service: string;
  environment: string;
  stable_revision: string;
  canary_revision: string;
  status: ReleaseStatus;
  weight: number;
  created_at: string;
  updated_at: string;
}

export interface AuditEvent {
  id: number;
  release_id: string;
  kind: string;
  actor: string;
  message: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface AuditEntry extends AuditEvent { service: string }

export interface Cohort {
  requests: number;
  errors: number;
  p95_ms: number;
  error_rate: number;
}

export interface Telemetry {
  promotion_progress?: { passed: number; required: number };
  source: string;
  window_minutes: number;
  stable: Cohort;
  canary: Cohort;
  points: { minutes_ago: number; stable: number | null; canary: number | null }[];
  collection_issue?: string | null;
}

export interface Observation {
  id: string;
  weight: number;
  outcome: "pass" | "regression" | "insufficient";
  reason: string;
  checks: string[];
  telemetry: Telemetry;
  changes: { pull_request: string; title: string; path: string; revision: string; source: string; url?: string | null }[];
  git_comparison?: GitComparison | null;
  investigation?: Investigation | null;
  evidence_version: string | null;
  created_at: string;
}

export interface Investigation {
  trace_id: string;
  assessment: string;
  follow_up: string[];
  findings: InvestigationFinding[];
  verification?: InvestigationFinding | null;
  model_status?: "disabled" | "generated" | "unavailable";
  model_diff_status?: "disabled" | "available" | "missing" | "unavailable";
  model_next_check?: string | null;
  tool_result?: {
    request: { tool: string; status_code?: number | null; error_reason?: string | null };
    status: "supports" | "not_supported" | "missing" | "unavailable" | "observed";
    summary: string;
    scope?: { start: string; end: string; metric: string } | null;
    rows: { status_code: number; error_reason: string; stable: number; canary: number }[];
    stable_requests?: number | null;
    canary_requests?: number | null;
    elapsed_ms?: number | null;
    task_id?: string | null;
  } | null;
  synthesis?: string | null;
  synthesis_citations?: InvestigationFinding["citations"];
}

export interface InvestigationFinding {
  role: "telemetry" | "changes" | "history";
  state: "done" | "unavailable";
  summary: string;
  task_id: string | null;
  elapsed_ms: number | null;
  degraded?: boolean;
  citations: { title: string; reference: string; excerpt: string; version: string | null }[];
}

export interface GitComparison {
  provenance?: { state: "verified" | "unverified" | "mismatch"; detail: string; images: Record<string, string> } | null;
  state: "ready" | "partial" | "unavailable" | "missing" | "identical";
  repository: string;
  base: string;
  head: string;
  total_commits: number;
  commits: { sha: string; title: string }[];
  pulls: { number: number; title: string }[];
  files: {
    filename: string; status: string; previous_filename: string | null;
    additions: number; deletions: number;
  }[];
  notes: string[];
}

export interface Action {
  id: string;
  observation_id: string;
  kind: "promote" | "abort";
  status: string;
  revision: string;
  expected_weight: number;
  decided_by: string | null;
  decision_note: string | null;
}

export interface Policy {
  consecutive_passes: number;
  version: string;
  window_minutes: number;
  minimum_requests: number;
  minimum_observation_seconds: number;
  max_error_rate: number;
  max_error_delta: number;
  max_latency_ratio: number;
  auto_promote: boolean;
}

export interface Identity { actor: string; grants: Record<string, string[]> }
export function can(identity: Identity | undefined, permission: string, namespace: string, service: string) {
  const scopes = ["*", namespace + "/*", namespace + "/" + service];
  return identity?.grants[permission]?.some((scope) => scopes.includes(scope)) ?? false;
}
export type Thresholds = Pick<Policy, "minimum_requests" | "max_error_rate" | "max_error_delta" | "max_latency_ratio">;
export interface PolicyPreview {
  recorded_policy: string;
  recorded_outcome: Observation["outcome"];
  candidate: Pick<Observation, "outcome" | "reason" | "checks">;
}
export interface Target { namespace: string; service: string; policy: Policy; observe_only?: boolean }
export interface TargetCheck { name: string; status: "passed" | "pending" | "failed"; detail: string }
export interface PolicyRevision { id: number; policy: Policy; actor: string; created_at: string }
export interface IncidentDraft {
  title: string;
  symptoms: string;
  cause: string;
  verification: string;
  resolution: string;
  signals: string[];
}
export interface Incident {
  revision: number;
  author: string;
  draft: IncidentDraft;
  reviewer: string | null;
  published_at: string | null;
}

export interface ReleaseDetail extends Release {
  observe_only?: boolean;
  policy: Policy;
  observation: Observation | null;
  observations?: Observation[];
  action: Action | null;
  events: AuditEvent[];
}

export interface Scenario {
  key: string;
  service: string;
  title: string;
  description: string;
}

export type Decision = "approve" | "reject";
export interface PublishTarget { namespace: string; service: string; unavailable?: string | null }
interface PublishImage { image: string; commit: string }
export interface PublishPreview {
  uid: string;
  generation: number;
  stable: PublishImage | null;
  blocked: string | null;
  images: PublishImage[];
}
export interface PublishRecord extends PublishImage {
  id: string;
  actor: string;
  created_at: string;
  applied: boolean;
  release_id: string | null;
}

export interface KnowledgeEntry {
  source: string;
  version: string;
  title: string;
  service: string;
  scope: string;
  available_at: string;
  expires_at: string | null;
  deleted_at: string | null;
  deleted_by: string | null;
}
export interface KnowledgePreview {
  metadata: Pick<KnowledgeEntry, "source" | "version" | "title" | "service">;
  sections: { kind: string; body: string; start_line: number; end_line: number }[];
}
export interface KnowledgeHit {
  source: string;
  version: string;
  title: string;
  body: string;
  start_line: number;
  end_line: number;
}

let accessToken = "";
export const setAccessToken = (token: string) => { accessToken = token; };

async function request<T>(path: string, body?: object, plain = false, method = body === undefined ? "GET" : "POST"): Promise<T> {
  const headers = new Headers();
  if (accessToken) headers.set("Authorization", "Bearer " + accessToken);
  if (body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch("/api/v1" + path, {
    method, headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(typeof payload?.detail === "string" ? payload.detail : "请求未完成，请重试。");
  }
  return (plain ? response.text() : response.json()) as Promise<T>;
}

const knowledgePath = (source: string, version: string) =>
  `/knowledge/documents/${encodeURIComponent(source)}/${encodeURIComponent(version)}`;

export const api = {
  publishTargets: () => request<PublishTarget[]>("/publishing/targets"),
  publishPreview: (target: PublishTarget) =>
    request<PublishPreview>(`/publishing/targets/${target.namespace}/${target.service}`),
  publishHistory: (target: PublishTarget) =>
    request<PublishRecord[]>(`/publishing/targets/${target.namespace}/${target.service}/history`),
  startPublish: (target: PublishTarget, payload: { id: string; uid: string; generation: number; image: string }) =>
    request<{ id: string }>(`/publishing/targets/${target.namespace}/${target.service}`, payload),
  knowledgeTargets: () => request<{ scope: string; writable: boolean }[]>("/knowledge/targets"),
  knowledgeDocuments: (offset: number) => request<KnowledgeEntry[]>(`/knowledge/documents?offset=${offset}`),
  knowledgeOriginal: (source: string, version: string) =>
    request<{ markdown: string }>(knowledgePath(source, version)),
  knowledgePreview: (scope: string, markdown: string) =>
    request<KnowledgePreview>("/knowledge/preview", { scope, markdown }),
  knowledgeUpload: (scope: string, markdown: string) =>
    request<{ created: boolean }>("/knowledge/documents", { scope, markdown }),
  knowledgeDelete: (source: string, version: string) =>
    request(knowledgePath(source, version), undefined, false, "DELETE"),
  knowledgeSearch: (scope: string, query: string) =>
    request<KnowledgeHit[]>("/knowledge/search", { scope, query }),
  authConfig: async () => {
    const response = await fetch("/api/auth/config");
    if (!response.ok) throw new Error("无法读取登录配置。");
    return response.json() as Promise<{ enabled: boolean; issuer: string; client_id: string; scope: string; incident_reviews: boolean }>;
  },
  me: () => request<Identity>("/me"),
  targets: () => request<Target[]>("/targets"),
  targetChecks: (target: Target) => request<TargetCheck[]>(
    `/targets/${target.namespace}/${target.service}/checks`),
  policies: (target: Target) => request<{ default: Policy; revisions: PolicyRevision[] }>(
    `/targets/${target.namespace}/${target.service}/policies`),
  publishPolicy: (target: Target, policy: Policy) => request<PolicyRevision>(
    `/targets/${target.namespace}/${target.service}/policies`, policy),
  health: () => fetch("/api/health").then((response) => {
    if (!response.ok) throw new Error("工作台暂时无法连接。");
    return response.json() as Promise<{ mode: "kubernetes" | "replay" }>;
  }),
  releases: (status?: ReleaseStatus) => request<Release[]>("/releases" + (status ? "?status=" + status : "")),
  release: (id: string) => request<ReleaseDetail>("/releases/" + id),
  audit: () => request<AuditEntry[]>("/audit"),
  scenarios: () => request<Scenario[]>("/scenarios"),
  replay: (scenario: string) => request<Release>("/releases", { scenario }),
  decide: (release: string, action: Action, decision: Decision, note: string, evidenceVersion?: string | null) =>
    request<Action>("/releases/" + release + "/actions/" + action.id + "/decision", {
      observation_id: action.observation_id, evidence_version: evidenceVersion, decision, note,
    }),
  reassess: (id: string) => request<Release>("/releases/" + id + "/reassess", {}),
  previewPolicy: (release: string, observation: string, thresholds: Thresholds) =>
    request<PolicyPreview>(`/releases/${release}/observations/${observation}/policy-preview`, thresholds),
  citation: (release: string, observation: string, reference: string) => request<string>(
    `/releases/${release}/observations/${observation}/citation?reference=${encodeURIComponent(reference)}`, undefined, true),
  incident: (release: string) => request<Incident | null>(`/releases/${release}/incident`),
  submitIncident: (release: string, draft: IncidentDraft) => request<Incident>(`/releases/${release}/incident`, draft),
  publishIncident: (release: string, revision: number) => request<Incident>(
    `/releases/${release}/incident/${revision}/publish`, {}),
};
