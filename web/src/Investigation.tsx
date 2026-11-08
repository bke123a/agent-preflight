import { Activity, BookOpen, ChevronRight, ExternalLink, GitBranch, ListChecks, Workflow } from "lucide-react";
import { useMutation } from "@tanstack/react-query";
import { api } from "./api";
import type { Investigation } from "./api";

const agents = {
  telemetry: { name: "遥测 Agent", icon: Activity },
  changes: { name: "变更 Agent", icon: GitBranch },
  history: { name: "历史案例 Agent", icon: BookOpen },
};
const toolStatuses = {
  supports: "数据支持假设", not_supported: "数据未支持假设", missing: "缺少分组指标",
  unavailable: "补查暂不可用", observed: "已取得错误分布",
};

function PrometheusCheck({ check }: { check: NonNullable<Investigation["tool_result"]> }) {
  return (
    <div className="investigation-check">
      <div className="investigation-check-heading">
        <h4>Prometheus 补查</h4>
        <span className="investigation-check-status" data-status={check.status}>{toolStatuses[check.status]}</span>
      </div>
      <p>{check.summary}</p>
      {(check.request.status_code || check.request.error_reason) && <p>
        {check.request.status_code && "HTTP " + check.request.status_code}{" "}
        {check.request.error_reason && <code>{check.request.error_reason}</code>}
      </p>}
      {check.stable_requests != null && <p>
        稳定版 {check.stable_requests} 个请求 · 灰度版 {check.canary_requests} 个请求
      </p>}
      {check.rows.length > 0 && <div className="investigation-table-wrap" tabIndex={0} role="region" aria-label="错误分布">
        <table>
          <thead><tr><th scope="col">响应码</th><th scope="col">失败原因</th>
            <th scope="col">稳定版</th><th scope="col">灰度版</th></tr></thead>
          <tbody>{check.rows.map((row) =>
            <tr key={row.status_code + "/" + row.error_reason}><td>{row.status_code}</td>
              <td><code>{row.error_reason}</code></td><td>{row.stable}</td><td>{row.canary}</td></tr>)}</tbody>
        </table>
      </div>}
      {check.scope && <small>{new Date(check.scope.start).toLocaleTimeString()} –
        {" "}{new Date(check.scope.end).toLocaleTimeString()} · <code>{check.scope.metric}</code>
        {check.elapsed_ms != null && " · " + check.elapsed_ms + " ms"}</small>}
    </div>
  );
}

export function InvestigationPanel({ result, release, observation, canReadOriginal }: {
  result: Investigation; release: string; observation: string; canReadOriginal: boolean;
}) {
  const original = useMutation({ mutationFn: (reference: string) => api.citation(release, observation, reference) });
  const synthesis = result.model_status === "generated" ? result.synthesis : null;
  const paragraphs = synthesis?.split(/\n+|(?<=[。！？])\s*(?=[^。！？\s])/u).map((line) => line.trim()).filter(Boolean);
  const hasValidation = Boolean(result.model_next_check || result.tool_result || result.verification || result.follow_up.length);
  const limitations = [
    result.model_status === "unavailable" && "模型暂不可用，已保留 Agent 调查证据。",
    result.model_diff_status === "missing" && "本次发布缺少可定位的代码差异。",
    result.model_diff_status === "unavailable" && "GitHub 代码差异暂时无法读取。",
  ].filter(Boolean);

  return (
    <section className="panel investigation-panel">
      <header className="investigation-header">
        <span className="investigation-icon"><Workflow size={20} /></span>
        <div><h3>异常发布调查</h3><p>{result.assessment}</p></div>
      </header>

      {(synthesis || hasValidation) && <div className="investigation-overview">
        {synthesis && <div className="investigation-hypothesis">
          <h4>待验证假设</h4>
          <div className="investigation-narrative">
            {paragraphs?.map((paragraph, index) => <p key={index}>{paragraph}</p>)}
          </div>
          {Boolean(result.synthesis_citations?.length) && <ul className="investigation-references" aria-label="假设引用的证据">
            {result.synthesis_citations?.map((item) => <li key={item.title + item.reference}>
              {item.reference.startsWith("https://github.com/") ?
                <a href={item.reference} target="_blank" rel="noreferrer">{item.title}<ExternalLink size={12} /></a> :
                <span>{item.title}</span>}
            </li>)}
          </ul>}
        </div>}
        {hasValidation && <div className="investigation-validation">
          {result.model_next_check && <div className="investigation-next">
            <h4><ListChecks size={17} />下一步验证</h4>
            <p>{result.model_next_check}</p>
          </div>}
          {result.tool_result && <PrometheusCheck check={result.tool_result} />}
          {result.verification && <div className="investigation-check">
            <h4>已补查的指标</h4>
            <p>{result.verification.summary}</p>
            {result.verification.task_id && <small>A2A 任务 {result.verification.task_id.slice(0, 8)}</small>}
          </div>}
          {result.follow_up.length > 0 && <div className="investigation-check">
            <h4>建议补查</h4>
            <ul>{result.follow_up.map((step) => <li key={step}>{step}</li>)}</ul>
          </div>}
        </div>}
      </div>}
      {limitations.length > 0 && <ul className="investigation-limitations">
        {limitations.map((message) => <li key={String(message)}>{message}</li>)}
      </ul>}

      {result.findings.length > 0 && <div className="investigation-evidence">
        <h4>Agent 证据</h4>
        {result.findings.map((finding) => {
          const { name, icon: Icon } = agents[finding.role];
          const status = finding.state === "unavailable" ? "暂不可用" : finding.degraded ? "降级" : null;
          return <details className="investigation-agent" key={finding.role}>
            <summary>
              <span className="investigation-agent-icon"><Icon size={16} /></span>
              <span className="investigation-agent-copy"><strong>{name}</strong><span>{finding.summary}</span></span>
              {status && <span className="investigation-check-status">{status}</span>}
              <ChevronRight size={17} className="investigation-chevron" />
            </summary>
            <div className="investigation-agent-details">
              {finding.citations.map((citation) => (
                <details className="investigation-citation" key={citation.title + citation.reference}>
                  <summary>{citation.title}{citation.version ? " · v" + citation.version : ""}</summary>
                  <p>{citation.excerpt}</p>
                  {citation.reference.startsWith("https://github.com/") ?
                    <a href={citation.reference} target="_blank" rel="noreferrer">查看提交</a> :
                    <code>{citation.reference}</code>}
                  {canReadOriginal && citation.reference.startsWith("incident:") &&
                    <button className="button outline" disabled={original.isPending}
                      onClick={() => original.mutate(citation.reference)}>查看版本原文</button>}
                  {original.variables === citation.reference && original.isSuccess &&
                    <pre className="incident-original">{original.data}</pre>}
                  {original.variables === citation.reference && original.isError &&
                    <p className="inline-error" role="alert">{original.error.message}</p>}
                </details>
              ))}
              {finding.citations.length === 0 && <p className="muted">没有附加证据。</p>}
              {finding.task_id && <small title={finding.task_id}>A2A 任务 {finding.task_id.slice(0, 8)}
                {finding.elapsed_ms != null && " · " + finding.elapsed_ms + " ms"}</small>}
            </div>
          </details>;
        })}
      </div>}
      <footer className="investigation-trace"><span>Trace ID</span><code>{result.trace_id}</code></footer>
    </section>
  );
}
