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
  created_at: string;
}

export interface Investigation {
  trace_id: string;
  assessment: string;
  follow_up: string[];
  findings: InvestigationFinding[];
  verification?: InvestigationFinding | null;
}

export interface InvestigationFinding {
  role: "telemetry" | "changes" | "history";
  state: "done" | "unavailable";
  summary: string;
  task_id: string | null;
  elapsed_ms: number | null;
  citations: { title: string; reference: string; excerpt: string; version: string | null }[];
}

export interface GitComparison {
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
  version: string;
  window_minutes: number;
  minimum_requests: number;
  max_error_rate: number;
  max_error_delta: number;
  max_latency_ratio: number;
}

export interface ReleaseDetail extends Release {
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

async function request<T>(path: string, body?: object): Promise<T> {
  const response = await fetch("/api/v1" + path, body === undefined ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(typeof payload?.detail === "string" ? payload.detail : "请求未完成，请重试。");
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => fetch("/api/health").then((response) => {
    if (!response.ok) throw new Error("工作台暂时无法连接。");
    return response.json() as Promise<{ mode: "kubernetes" | "replay" }>;
  }),
  releases: (status?: ReleaseStatus) => request<Release[]>("/releases" + (status ? "?status=" + status : "")),
  release: (id: string) => request<ReleaseDetail>("/releases/" + id),
  audit: () => request<AuditEntry[]>("/audit"),
  scenarios: () => request<Scenario[]>("/scenarios"),
  replay: (scenario: string) => request<Release>("/releases", { scenario }),
  decide: (release: string, action: Action, decision: Decision, note: string) =>
    request<Action>("/releases/" + release + "/actions/" + action.id + "/decision", {
      observation_id: action.observation_id, decision, note,
    }),
  reassess: (id: string) => request<Release>("/releases/" + id + "/reassess", {}),
};
