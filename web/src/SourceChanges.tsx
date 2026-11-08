import { GitCommitHorizontal, GitPullRequest } from "lucide-react";
import type { GitComparison } from "./api";

const comparisonLabels: Record<GitComparison["state"], string> = {
  ready: "已获取",
  partial: "部分结果",
  unavailable: "暂时不可用",
  missing: "待补充构建记录",
  identical: "同一 Git 提交",
};

export function SourceChanges({ evidence }: { evidence: GitComparison }) {
  const repository = "https://github.com/" + evidence.repository;
  const compare = evidence.state === "ready" || evidence.state === "partial";
  return (
    <div className="change source-changes">
      <div className="evidence-meta">
        <span><GitPullRequest size={16} />GitHub 代码变更</span>
        <code>{comparisonLabels[evidence.state]}</code>
      </div>
      <p className="muted">{evidence.provenance?.detail ?? "此历史快照未记录运行镜像核验。"}</p>
      {evidence.provenance && Object.keys(evidence.provenance.images).length > 0 && (
        <details>
          <summary>运行镜像摘要</summary>
          {Object.entries(evidence.provenance.images).map(([role, digest]) => (
            <p key={role}>{role === "stable" ? "稳定版" : "灰度版"} · <code>{digest}</code></p>
          ))}
        </details>
      )}
      {compare && (
        <a className="source-range" href={repository + "/compare/" + evidence.base + "..." + evidence.head}
          target="_blank" rel="noreferrer">
          <GitCommitHorizontal size={14} />{evidence.base.slice(0, 8)} → {evidence.head.slice(0, 8)}
        </a>
      )}
      {evidence.notes.map((note) => <p className="muted" key={note}>{note}</p>)}
      {compare && (
        <>
          <details open>
            <summary>提交（{evidence.commits.length}/{evidence.total_commits}）</summary>
            {evidence.commits.length ? <ul>{evidence.commits.map((commit) => (
              <li key={commit.sha}><a href={repository + "/commit/" + commit.sha} target="_blank" rel="noreferrer">
                <code>{commit.sha.slice(0, 8)}</code> {commit.title}
              </a></li>
            ))}</ul> : <p className="muted">灰度版没有新增提交。</p>}
          </details>
          <details>
            <summary>关联 PR（{evidence.pulls.length}）</summary>
            {evidence.pulls.length ? <ul>{evidence.pulls.map((pull) => (
              <li key={pull.number}><a href={repository + "/pull/" + pull.number} target="_blank" rel="noreferrer">
                #{pull.number} {pull.title}
              </a></li>
            ))}</ul> : <p className="muted">已读取的提交没有关联 PR。</p>}
          </details>
          <details>
            <summary>修改文件（{evidence.files.length}）</summary>
            <ul>{evidence.files.map((file) => (
              <li key={file.filename}>
                <span>{file.previous_filename ? file.previous_filename + " → " : ""}{file.filename}</span>
                <small className="file-stats">{file.status} · +{file.additions} / −{file.deletions}</small>
              </li>
            ))}</ul>
          </details>
        </>
      )}
    </div>
  );
}
