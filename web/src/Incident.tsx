import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "./api";
import type { IncidentDraft } from "./api";

const fields = [
  ["symptoms", "现场症状"], ["cause", "已确认的根因"],
  ["verification", "验证方法"], ["resolution", "处置及结果"],
] as const;
const signals = [
  ["canary_errors", "新版错误率升高"], ["canary_latency", "新版延迟升高"],
  ["payment_timeout", "支付超时"], ["shared_dependency", "共享依赖异常"],
] as const;
const empty: IncidentDraft = { title: "", symptoms: "", cause: "", verification: "", resolution: "", signals: [] };

export function IncidentPanel({ release, canOperate, canReview }: {
  release: string; canOperate: boolean; canReview: boolean;
}) {
  const key = ["incident", release];
  const cache = useQueryClient();
  const review = useQuery({ queryKey: key, queryFn: () => api.incident(release) });
  const [draft, setDraft] = useState<IncidentDraft | null>(null);
  const save = useMutation({
    mutationFn: () => api.submitIncident(release, draft!),
    onSuccess: (record) => { cache.setQueryData(key, record); setDraft(null); },
  });
  const publish = useMutation({
    mutationFn: (revision: number) => api.publishIncident(release, revision),
    onSuccess: (record) => cache.setQueryData(key, record),
  });
  const current = review.data;
  const failure = review.error ?? save.error ?? publish.error;
  return <section className="panel evidence">
    <h3>事故复盘</h3>
    {current && <div>
      <p>{current.draft.title} · v{current.revision} · {current.published_at ? "已入库" : "待复核"}</p>
      <p className="muted">提交人 {current.author}{current.reviewer && " · 复核人 " + current.reviewer}</p>
      <details><summary>查看复盘内容</summary>
        {fields.map(([field, label]) => <div key={field}><h4>{label}</h4><p>{current.draft[field]}</p></div>)}
      </details>
      {canReview && !current.published_at && <button className="button primary" disabled={publish.isPending}
        onClick={() => publish.mutate(current.revision)}>复核通过并入库</button>}
    </div>}
    {canOperate && !draft && !review.isPending && <button className="button outline"
      onClick={() => setDraft(current?.draft ?? empty)}>{current ? "提交更正" : "填写事故复盘"}</button>}
    {draft && <form className="incident-form" onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
      <label>标题<input value={draft.title} maxLength={160} required onChange={(event) =>
        setDraft({ ...draft, title: event.target.value })} /></label>
      {fields.map(([field, label]) => <label key={field}>{label}
        <textarea value={draft[field]} maxLength={4000} required rows={3} onChange={(event) =>
          setDraft({ ...draft, [field]: event.target.value })} />
      </label>)}
      <fieldset><legend>检索信号</legend>{signals.map(([signal, label]) => <label key={signal}>
        <input type="checkbox" checked={draft.signals.includes(signal)} onChange={(event) => {
          const selected = event.target.checked ? [...draft.signals, signal] : draft.signals.filter((item) => item !== signal);
          setDraft({ ...draft, signals: selected });
        }} /> {label}
      </label>)}</fieldset>
      <div className="dialog-actions">
        <button type="button" className="button outline" onClick={() => setDraft(null)}>取消</button>
        <button className="button primary" disabled={!draft.signals.length || save.isPending}>提交复核</button>
      </div>
    </form>}
    {failure && <p role="alert" className="inline-error">{failure.message}</p>}
  </section>;
}
