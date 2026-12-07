import {
  Activity, ArrowDownRight, ArrowUpRight, Check, CircleAlert, Clock3, CodeXml, FileText,
  GitCommitHorizontal, GitPullRequest, Layers, ListChecks, RefreshCw, ShieldAlert, ShieldCheck,
} from "lucide-react";
import { lazy, Suspense, useState } from "react";
import type { AuditEvent, Decision, Observation, ReleaseDetail as ReleaseRecord } from "./api";
import { clock, count, dateTime, percent, statuses } from "./presentation";
import { SourceChanges } from "./SourceChanges";
import { InvestigationPanel } from "./Investigation";
import { IncidentPanel } from "./Incident";
import { PolicyPreview } from "./PolicyPreview";

const ErrorChart = lazy(() => import("./Chart").then(({ ErrorChart }) => ({ default: ErrorChart })));

export function StatusBadge({ status }: { status: ReleaseRecord["status"] }) {
  const { label, tone } = statuses[status];
  return <span className={"status " + tone}><i />{label}</span>;
}

function StageProgress({ weight, stopped }: { weight: number; stopped: boolean }) {
  const steps = [10, 50, 100];
  return (
    <div className="stage-track" aria-label={"当前灰度流量 " + weight + "%"}>
      {steps.map((step) => (
        <div key={step} className={"stage" + (weight > step ? " done" : "") + (weight === step ? " current" : "")}>
          <span className="stage-node">{weight >= step && !stopped ? <Check size={12} /> : null}</span>
          <span>{step}%{step === weight ? " · 当前" : ""}</span>
        </div>
      ))}
    </div>
  );
}

function MetricCards({ observation }: { observation: Observation }) {
  const { canary, stable } = observation.telemetry;
  const delta = canary.error_rate - stable.error_rate;
  return (
    <div className="metrics-grid">
      <section className="metric">
        <span className="metric-label"><Activity size={15} /> 灰度版错误率</span>
        <strong className={observation.outcome === "regression" ? "negative" : ""}>{percent(canary.error_rate)}</strong>
        <span className="metric-baseline">稳定版 {percent(stable.error_rate)}
          <span className={delta > 0 ? "negative delta" : "positive delta"}>
            {delta > 0 ? <ArrowUpRight size={13} /> : <ArrowDownRight size={13} />}{Math.abs(delta).toFixed(2)} pp
          </span>
        </span>
      </section>
      <section className="metric">
        <span className="metric-label"><Clock3 size={15} /> 灰度版 P95 延迟</span>
        <strong>{count(canary.p95_ms)}<small> ms</small></strong>
        <span className="metric-baseline">稳定版 {count(stable.p95_ms)} ms</span>
      </section>
      <section className="metric">
        <span className="metric-label"><Layers size={15} /> 灰度版请求量</span>
        <strong>{count(canary.requests)}</strong>
        <span className="metric-baseline">稳定版 {count(stable.requests)} 次</span>
      </section>
    </div>
  );
}

export function Timeline({ events }: { events: AuditEvent[] }) {
  return (
    <ol className="timeline">
      {events.map((event) => (
        <li key={event.id}>
          <span className={"timeline-dot" + (event.kind === "action_confirmed" ? " success-dot" : "")} />
          <div>
            <strong>{event.message}</strong>
            <small>{event.actor === "system" ? "系统" : event.actor} · {clock(event.created_at)}</small>
            {typeof event.details.note === "string" && event.details.note && <p>{event.details.note}</p>}
          </div>
        </li>
      ))}
    </ol>
  );
}

interface DetailProps {
  release: ReleaseRecord;
  canApprove: boolean;
  canOperate: boolean;
  canReview: boolean;
  incidentReviews: boolean;
  onDecision: (decision: Decision) => void;
  onReassess: () => void;
  reassessing: boolean;
  error: string | null;
}

export function ReleaseDetail({
  release, canApprove, canOperate, canReview, incidentReviews, onDecision, onReassess, reassessing, error,
}: DetailProps) {
  const [snapshotId, setSnapshotId] = useState("");
  const { observation: latest, action, policy } = release;
  const snapshots = release.observations ?? [];
  const observation = snapshots.find((item) => item.id === snapshotId) ?? latest;
  const pending = action?.status === "pending" && release.status === "approval";
  const promoting = action?.kind === "promote";
  return (
    <div className="release-detail">
      <section className="release-overview panel">
        <div className="release-heading">
          <div className="release-symbol"><GitCommitHorizontal size={23} /></div>
          <div><h2>{release.service}</h2>
            <div className="revision-line"><span>{release.environment}</span><span aria-hidden="true">/</span>
              <code title="稳定版">{release.stable_revision}</code><span aria-hidden="true">→</span>
              <code title="灰度版">{release.canary_revision}</code>
            </div>
          </div>
          <StatusBadge status={release.status} />
        </div>
        <div className="progress-row"><div className="progress-meta"><span>灰度流量</span>
          <strong>{release.weight}<small>%</small></strong></div>
          <StageProgress weight={release.weight} stopped={release.status === "aborted"} />
        </div>
      </section>
      {pending && !release.observe_only && (
        <section className="approval-callout">
          <div className="callout-icon"><ShieldAlert size={21} /></div>
          <div className="callout-copy"><h3>{promoting ? "等待批准继续放量" : "建议中止灰度"}</h3><p>{latest?.checks[0] ?? latest?.reason} 当前流量保持在 {release.weight}%。</p></div>
          {canApprove && <div className="callout-actions">
            <button className="button subtle" onClick={() => onDecision("reject")}>维持当前</button>
            <button className={"button " + (promoting ? "primary" : "danger")} onClick={() => onDecision("approve")}>{promoting ? "批准放量" : "批准中止"}</button>
          </div>}
        </section>
      )}
      {release.status === "paused" && (
        <section className="approval-callout hold">
          <div className="callout-icon"><CircleAlert size={21} /></div>
          <div className="callout-copy"><h3>{release.observe_only ? "只读观察" : "维持当前灰度"}</h3>
            <p>{action?.status === "rejected" ? "发布负责人选择维持当前阶段。" : latest?.reason}</p>
          </div>
          {canOperate && <button className="button subtle" onClick={onReassess} disabled={reassessing}>
            <RefreshCw size={14} />{reassessing ? "提交中" : "重新采样"}
          </button>}
        </section>
      )}
      {release.observe_only && release.status !== "paused" && (
        <p className="muted">该目标处于只读观察模式。</p>
      )}
      {release.status === "superseded" && (
        <section className="approval-callout hold">
          <div className="callout-icon"><CircleAlert size={21} /></div>
          <div className="callout-copy"><h3>该发布已失效</h3><p>原证据和审批记录可在下方查看。</p></div>
        </section>
      )}
      {release.status === "needs_review" && (
        <section className="approval-callout">
          <div className="callout-icon"><ShieldAlert size={21} /></div>
          <div className="callout-copy"><h3>等待人工核实</h3><p>最近的动作和诊断信息可在下方时间线查看。</p></div>
        </section>
      )}
      {error && <p className="inline-error" role="alert">{error}</p>}
      {snapshots.length > 1 && (
        <label className="snapshot-picker">指标快照
          <select value={observation?.id === latest?.id ? "" : observation?.id ?? ""}
            onChange={(event) => setSnapshotId(event.target.value)}>
            <option value="">最新快照</option>
            {snapshots.slice(1).map((item) => (
              <option key={item.id} value={item.id}>{item.weight}% 灰度 · {dateTime(item.created_at)}</option>
            ))}
          </select>
        </label>
      )}
      {observation ? <>
        {observation.telemetry.promotion_progress && (
          <p className="muted">连续达标窗口 {observation.telemetry.promotion_progress.passed} / {observation.telemetry.promotion_progress.required}</p>
        )}
        {observation.telemetry.collection_issue ? <p className="inline-error">{observation.telemetry.collection_issue}</p> :
          <MetricCards observation={observation} />}
        <section className="panel chart-panel">
          <div className="section-heading">
            <div><h3>错误率趋势</h3><p>{observation.weight}% 灰度 · 最近 {observation.telemetry.window_minutes} 分钟 · {observation.telemetry.source}</p></div>
            <div className="chart-legend"><span><i />灰度版</span><span><i />稳定版</span></div>
          </div>
          {observation.telemetry.points.length > 0 ? <Suspense fallback={<div className="chart" aria-busy="true" />}>
            <ErrorChart telemetry={observation.telemetry} />
          </Suspense> : <p className="empty">此观察窗口暂无可绘制的指标。</p>}
        </section>
      </> : <div className="panel empty panel-loading"><Activity size={22} /><p>正在等待第一份指标快照</p></div>}
      {observation?.investigation && <InvestigationPanel result={observation.investigation}
        release={release.id} observation={observation.id} canReadOriginal={incidentReviews} />}
      <div className="detail-bottom">
        <section className="panel evidence">
          <div className="section-heading"><h3><ListChecks size={16} /> 发布证据</h3></div>
          {observation ? <>
            <div className="evidence-meta"><span><ShieldCheck size={16} /> 策略判断</span><code>{policy.version}</code></div>
            <ul className="checks">{observation.checks.map((check) => <li key={check}>{check}</li>)}</ul>
            <PolicyPreview key={observation.id} release={release.id} observation={observation.id} policy={policy} />
            {observation.changes.map((change) => (
              <div className="change" key={change.path}>
                <div className="evidence-meta"><span><GitPullRequest size={16} /> 版本变更</span>
                  {(change.pull_request || change.revision) && <code>{change.pull_request || change.revision.slice(0, 8)}</code>}
                </div>
                <p>{change.title}</p><small><CodeXml size={13} />{change.path}</small>
                {change.url && <p><a href={change.url} target="_blank" rel="noreferrer">比较 GitHub 提交</a></p>}
              </div>
            ))}
            {observation.git_comparison && <SourceChanges evidence={observation.git_comparison} />}
            <footer><FileText size={14} /> 快照 {observation.id.slice(0, 8)} · {dateTime(observation.created_at)}</footer>
          </> : <p className="muted">指标评估完成后在此显示。</p>}
        </section>
        <section className="panel timeline-panel">
          <div className="section-heading"><h3><Clock3 size={16} /> 执行时间线</h3></div>
          <Timeline events={release.events} />
        </section>
      </div>
      {incidentReviews && ["aborted", "promoted", "superseded"].includes(release.status) &&
        <IncidentPanel release={release.id} canOperate={canOperate} canReview={canReview} />}
    </div>
  );
}
