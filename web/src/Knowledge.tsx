import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, can } from "./api";
import type { Identity, KnowledgeEntry } from "./api";
import { dateTime } from "./presentation";

const sections: Record<string, string> = {
  symptoms: "故障现象",
  cause: "根因",
  verification: "验证方法",
  resolution: "处置结果",
};

export function Knowledge({ identity }: { identity?: Identity }) {
  const cache = useQueryClient();
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<KnowledgeEntry | null>(null);
  const [deleting, setDeleting] = useState<KnowledgeEntry | null>(null);
  const [scope, setScope] = useState("");
  const [markdown, setMarkdown] = useState("");
  const [fileError, setFileError] = useState("");
  const [query, setQuery] = useState("");
  const [notice, setNotice] = useState("");
  const targets = useQuery({ queryKey: ["knowledge-targets"], queryFn: api.knowledgeTargets });
  const documents = useQuery({ queryKey: ["knowledge", offset], queryFn: () => api.knowledgeDocuments(offset) });
  const original = useQuery({
    queryKey: ["knowledge-original", selected?.source, selected?.version],
    queryFn: () => api.knowledgeOriginal(selected!.source, selected!.version),
    enabled: Boolean(selected),
  });
  const activeTarget = targets.data?.find((item) => item.scope === scope) ?? targets.data?.[0];
  const activeScope = activeTarget?.scope ?? "";
  const preview = useMutation({
    mutationFn: ({ scope, markdown }: { scope: string; markdown: string }) => api.knowledgePreview(scope, markdown),
  });
  const search = useMutation({
    mutationFn: ({ scope, query }: { scope: string; query: string }) => api.knowledgeSearch(scope, query),
  });
  const uploaded = useMutation({
    mutationFn: ({ scope, markdown }: { scope: string; markdown: string }) => api.knowledgeUpload(scope, markdown),
    onSuccess: ({ created }) => {
      setNotice(created ? "报告已入库。" : "这个版本已存在。");
      setOffset(0);
      search.reset();
      void cache.invalidateQueries({ queryKey: ["knowledge"] });
    },
  });
  const removed = useMutation({
    mutationFn: (entry: KnowledgeEntry) => api.knowledgeDelete(entry.source, entry.version),
    onSuccess: () => {
      setDeleting(null);
      setNotice("文档已从后续检索中移除。");
      setOffset(0);
      search.reset();
      void cache.invalidateQueries({ queryKey: ["knowledge"] });
    },
  });
  const canDelete = (entry: KnowledgeEntry) => !entry.deleted_at && (
    entry.scope ? can(identity, "review", entry.scope.split("/")[0] ?? "", entry.service) :
      identity?.grants.read?.includes("*") && identity.grants.review?.includes("*")
  );
  const fileBusy = preview.isPending || uploaded.isPending;
  const error = targets.error || documents.error || original.error || preview.error ||
    uploaded.error || removed.error || search.error;

  return <div className="knowledge-layout">
    <section className="panel audit-panel" aria-label="文档列表">
      <h2>文档与版本</h2>
      {notice && <p role="status">{notice}</p>}
      {error && <p className="inline-error" role="alert">{error.message}</p>}
      {documents.isPending && <p>正在读取知识库…</p>}
      {documents.data?.length === 0 && <p className="muted">这一页没有文档。</p>}
      <ul className="knowledge-list">
        {documents.data?.map((entry) => (
          <li key={entry.source + "@" + entry.version}>
            <div><strong>{entry.title}</strong>
              <small>{entry.source} · v{entry.version} · {entry.scope || `共享 · ${entry.service}`}</small>
              <small>{entry.deleted_at ? `已删除 · ${dateTime(entry.deleted_at)}` :
                `生效时间 ${dateTime(entry.available_at)}${entry.expires_at ? " · 到期 " + dateTime(entry.expires_at) : ""}`}</small>
            </div>
            <div className="knowledge-actions">
              <button type="button" className="button outline" onClick={() => setSelected(entry)}>查看原文</button>
              {canDelete(entry) && <button type="button" className="button outline" onClick={() => {
                removed.reset(); setDeleting(entry);
              }}>删除</button>}
            </div>
          </li>
        ))}
      </ul>
      {(offset > 0 || documents.data?.length === 25) && <div className="knowledge-actions">
        <button className="button outline" type="button" disabled={!offset || documents.isFetching}
          onClick={() => setOffset(offset - 25)}>上一页</button>
        <button className="button outline" type="button" disabled={documents.data?.length !== 25 || documents.isFetching}
          onClick={() => setOffset(offset + 25)}>下一页</button>
      </div>}
      {selected && <div className="change">
        <div className="section-heading"><h3>{selected.title} · v{selected.version}</h3>
          <button type="button" className="button outline" onClick={() => setSelected(null)}>关闭原文</button>
        </div>
        {original.isPending && <p>正在读取原文…</p>}
        {original.data && <pre className="knowledge-original">{original.data.markdown}</pre>}
      </div>}
      {deleting && <div className="change" role="group" aria-label="确认删除文档">
        <p>删除「{deleting.title}」在此范围内的全部版本？已有调查仍可打开原文。</p>
        <div className="knowledge-actions">
          <button type="button" className="button outline" disabled={removed.isPending} onClick={() => setDeleting(null)}>取消</button>
          <button type="button" className="button danger" disabled={removed.isPending} onClick={() => removed.mutate(deleting)}>确认删除</button>
        </div>
      </div>}
    </section>
    <section className="panel audit-panel knowledge-tools">
      <label>目标服务
        <select value={activeScope} disabled={fileBusy || !targets.data?.length} onChange={(event) => {
          setScope(event.target.value); preview.reset(); search.reset(); uploaded.reset();
        }}>
          {!targets.data?.length && <option value="">暂无可选服务</option>}
          {targets.data?.map((item) => <option key={item.scope} value={item.scope}>{item.scope}</option>)}
        </select>
      </label>
      {activeTarget?.writable && <div>
        <h2>上传 Markdown</h2>
        <p className="muted">报告需包含 YAML 元数据和四个章节。每份最多 50,000 字符。</p>
        <label>选择报告
          <input type="file" accept=".md,.markdown,text/markdown" disabled={fileBusy}
            onChange={async (event) => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              preview.reset(); uploaded.reset(); setMarkdown(""); setFileError("");
              if (!file) return;
              try {
                if (file.size > 200_000) throw new Error("文件超过上传大小限制。");
                const content = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
                if (content.length > 50_000) throw new Error("报告超过 50,000 字符。");
                setMarkdown(content);
              } catch (error) {
                setFileError(error instanceof Error ? error.message : "无法读取文件。");
              }
            }} />
        </label>
        {fileError && <p role="alert" className="inline-error">{fileError}</p>}
        <div className="knowledge-actions">
          <button type="button" className="button outline" disabled={!markdown || fileBusy}
            onClick={() => preview.mutate({ scope: activeScope, markdown })}>预览报告</button>
          <button type="button" className="button primary" disabled={!preview.data || fileBusy}
            onClick={() => uploaded.mutate({ scope: activeScope, markdown })}>确认入库</button>
        </div>
        {preview.data && <div>
          <h3>{preview.data.metadata.title} · v{preview.data.metadata.version}</h3>
          {preview.data.sections.map((part) => <details key={part.kind}><summary>{sections[part.kind]}</summary>
            <pre className="knowledge-original">{part.body}</pre>
          </details>)}
        </div>}
      </div>}
      {activeScope && <form onSubmit={(event) => {
        event.preventDefault();
        if (query.trim()) search.mutate({ scope: activeScope, query: query.trim() });
      }}>
        <h2>检索测试</h2>
        <label>故障线索<input value={query} maxLength={300} onChange={(event) => setQuery(event.target.value)} /></label>
        <button className="button outline" disabled={!query.trim() || search.isPending}>试搜</button>
        {search.data?.length === 0 && <p role="status">没有命中相关文档。</p>}
        {search.data?.map((hit) => <div key={hit.source + "@" + hit.version} className="change">
          <strong>{hit.title}</strong>
          <small>{hit.source} · v{hit.version} · 第 {hit.start_line}–{hit.end_line} 行</small>
          <pre className="knowledge-original">{hit.body}</pre>
        </div>)}
      </form>}
    </section>
  </div>;
}
