import { Workflow } from "lucide-react";
import type { Investigation } from "./api";

const names = { telemetry: "遥测 Agent", changes: "变更 Agent", history: "历史案例 Agent" };

export function InvestigationPanel({ result }: { result: Investigation }) {
  return (
    <section className="panel evidence investigation-panel">
      <div className="section-heading"><h3><Workflow size={16} />异常发布调查</h3></div>
      <p>{result.assessment}</p>
      <div className="investigation-findings">
        {result.findings.map((finding) => (
          <article key={finding.role}>
            <h4>{names[finding.role]}</h4>
            <p>{finding.summary}</p>
            {finding.citations.map((citation) => (
              <details key={citation.title + citation.reference}>
                <summary>{citation.title}{citation.version ? " · v" + citation.version : ""}</summary>
                <p>{citation.excerpt}</p>
                {citation.reference.startsWith("https://github.com/") ?
                  <a href={citation.reference} target="_blank" rel="noreferrer">查看提交</a> :
                  <code>{citation.reference}</code>}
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
