import { Workflow } from "lucide-react";
import { useMutation } from "@tanstack/react-query";
import { api } from "./api";
import type { Investigation } from "./api";

const names = { telemetry: "遥测 Agent", changes: "变更 Agent", history: "历史案例 Agent" };
const toolStatuses = {
  supports: "数据支持假设", not_supported: "数据未支持假设", missing: "缺少分组指标",
  unavailable: "补查暂不可用", observed: "已取得错误分布",
};

export function InvestigationPanel({ result, release, observation, canReadOriginal }: {
  result: Investigation; release: string; observation: string; canReadOriginal: boolean;
}) {
  const original = useMutation({ mutationFn: (reference: string) => api.citation(release, observation, reference) });
  return (
    <section className="panel evidence investigation-panel">
      <div className="section-heading"><h3><Workflow size={16} />异常发布调查</h3></div>
      <p>{result.assessment}</p>
      {result.model_status === "generated" && <div className="investigation-follow-up">
        <h4>模型提出的待验证假设</h4><p>{result.synthesis}</p>
        <ul>{result.synthesis_citations?.map((item) => <li key={item.title + item.reference}>
          {item.reference.startsWith("https://github.com/") ?
            <a href={item.reference} target="_blank" rel="noreferrer">{item.title}</a> : item.title}
        </li>)}</ul>
        {result.model_next_check && <p><strong>建议验证</strong> · {result.model_next_check}</p>}
      </div>}
      {result.model_diff_status === "missing" &&
        <p className="muted">本次发布缺少可定位的代码差异，模型可使用已有证据。</p>}
      {result.model_diff_status === "unavailable" &&
        <p className="muted">GitHub 代码差异暂时无法读取，调查继续使用已有证据。</p>}
      {result.model_status === "unavailable" && <p className="muted">模型暂不可用，已保留 Agent 调查证据。</p>}
      {result.tool_result && <div className="investigation-follow-up">
        <h4>Prometheus 补查 · {toolStatuses[result.tool_result.status]}</h4>
        <p>{result.tool_result.summary}</p>
        {(result.tool_result.request.status_code || result.tool_result.request.error_reason) && <p>
          {result.tool_result.request.status_code && "HTTP " + result.tool_result.request.status_code}{" "}
          {result.tool_result.request.error_reason && <code>{result.tool_result.request.error_reason}</code>}
        </p>}
        {result.tool_result.stable_requests != null && <p>
          稳定版 {result.tool_result.stable_requests} 个请求 · 灰度版 {result.tool_result.canary_requests} 个请求
        </p>}
        {result.tool_result.rows.length > 0 && <table>
          <thead><tr><th scope="col">响应码</th><th scope="col">失败原因</th>
            <th scope="col">稳定版</th><th scope="col">灰度版</th></tr></thead>
          <tbody>{result.tool_result.rows.map((row) =>
            <tr key={row.status_code + "/" + row.error_reason}><td>{row.status_code}</td>
              <td><code>{row.error_reason}</code></td><td>{row.stable}</td><td>{row.canary}</td></tr>)}</tbody>
        </table>}
        {result.tool_result.scope && <p><small>{new Date(result.tool_result.scope.start).toLocaleTimeString()} –
          {" "}{new Date(result.tool_result.scope.end).toLocaleTimeString()} · <code>{result.tool_result.scope.metric}</code>
          {result.tool_result.elapsed_ms != null && " · " + result.tool_result.elapsed_ms + " ms"}</small></p>}
      </div>}
      <div className="investigation-findings">
        {result.findings.map((finding) => (
          <article key={finding.role}>
            <h4>{names[finding.role]}{finding.state === "unavailable" ? " · 暂不可用" : finding.degraded ? " · 降级" : ""}</h4>
            <p>{finding.summary}</p>
            {finding.citations.map((citation) => (
              <details key={citation.title + citation.reference}>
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
            {finding.task_id && <small title={finding.task_id}>A2A 任务 {finding.task_id.slice(0, 8)} · {finding.elapsed_ms} ms</small>}
          </article>
        ))}
      </div>
      {result.verification && (
        <div className="investigation-follow-up">
          <h4>已补查的指标</h4>
          <p>{result.verification.summary}</p>
          {result.verification.task_id && <small>A2A 任务 {result.verification.task_id.slice(0, 8)}</small>}
        </div>
      )}
      {result.follow_up.length > 0 && (
        <div className="investigation-follow-up">
          <h4>建议补查</h4>
          <ul>{result.follow_up.map((step) => <li key={step}>{step}</li>)}</ul>
        </div>
      )}
      <footer>Trace <code>{result.trace_id}</code></footer>
    </section>
  );
}
