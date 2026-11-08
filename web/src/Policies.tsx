import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { api, can } from "./api";
import type { Identity, Policy, Target } from "./api";
import { dateTime } from "./presentation";

const thresholds = [
  ["window_minutes", "观察窗口（分钟）", 1, 1],
  ["minimum_observation_seconds", "最短观察时长（秒）", 1, 0],
  ["minimum_requests", "每个版本的最少请求量", 1],
  ["consecutive_passes", "连续达标窗口数", 1],
  ["max_error_rate", "新版最高错误率（%）", 0.01],
  ["max_error_delta", "新旧错误率最大差值（百分点）", 0.01],
  ["max_latency_ratio", "最大 P95 延迟倍数", 0.01],
] as const;

function PolicyEditor({ target, policy, editable }: { target: Target; policy: Policy; editable: boolean }) {
  const cache = useQueryClient();
  const [draft, setDraft] = useState({ ...policy, version: "" });
  const publish = useMutation({
    mutationFn: () => api.publishPolicy(target, draft),
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["policies", target.namespace, target.service] });
      void cache.invalidateQueries({ queryKey: ["targets"] });
    },
  });
  return <form className="policy-form" onSubmit={(event) => { event.preventDefault(); publish.mutate(); }}>
    {editable && <label>新策略版本<input value={draft.version} required maxLength={40} pattern="[a-zA-Z0-9][a-zA-Z0-9._\\-]*"
      onChange={(event) => setDraft({ ...draft, version: event.target.value })} /></label>}
    {thresholds.map(([field, label, step, minimum]) => <label key={field}>{label}
      <input type="number" step={step} min={minimum ?? step} required readOnly={!editable} value={draft[field]}
        onChange={(event) => setDraft({ ...draft, [field]: Number(event.target.value) })} />
    </label>)}
    <label className="policy-switch"><input type="checkbox" checked={draft.auto_promote} disabled={!editable}
      onChange={(event) => setDraft({ ...draft, auto_promote: event.target.checked })} />指标达标后自动放量</label>
    {editable && <button className="button primary" disabled={publish.isPending}>发布策略版本</button>}
    {publish.isError && <p role="alert" className="inline-error">{publish.error.message}</p>}
  </form>;
}

function TargetChecks({ target }: { target: Target }) {
  const checks = useQuery({
    queryKey: ["target-checks", target.namespace, target.service],
    queryFn: () => api.targetChecks(target),
    enabled: false,
    retry: false,
  });
  const labels = { passed: "通过", pending: "待检查", failed: "需处理" };
  return <section>
    <button className="button outline" disabled={checks.isFetching} onClick={() => void checks.refetch()}>
      {checks.isFetching ? "检查中…" : "检查接入"}
    </button>
    <div aria-live="polite">
      {checks.isError && <p role="alert">{checks.error.message}</p>}
      {checks.data && <ul className="checks">{checks.data.map((item) =>
        <li key={item.name}><strong>{item.name} · {labels[item.status]}</strong> {item.detail}</li>
      )}</ul>}
    </div>
  </section>;
}

export function Policies({ identity }: { identity?: Identity }) {
  const targets = useQuery({ queryKey: ["targets"], queryFn: api.targets });
  const [selection, setSelection] = useState("");
  const key = (target: Target) => target.namespace + "/" + target.service;
  const selected = targets.data?.find((target) => key(target) === selection) ?? targets.data?.[0];
  const history = useQuery({
    queryKey: ["policies", selected?.namespace, selected?.service],
    queryFn: () => api.policies(selected!),
    enabled: Boolean(selected),
  });
  return <section className="panel audit-panel">
    {targets.isError && <p role="alert">{targets.error.message}</p>}
    {targets.isPending && <p>正在读取灰度服务…</p>}
    {targets.data?.length === 0 && <p>当前账号没有可见的灰度服务。</p>}
    {selected && <>
      <div className="policy-heading">
        <h2><ShieldCheck size={18} />当前策略 <code>{selected.policy.version}</code></h2>
        <label className="snapshot-picker">灰度服务
          <select value={key(selected)} onChange={(event) => setSelection(event.target.value)}>
            {targets.data?.map((target) => <option key={key(target)}>{key(target)}</option>)}
          </select>
        </label>
      </div>
      {selected.observe_only && <p className="muted">该目标处于只读观察模式。</p>}
      <TargetChecks target={selected} />
      <PolicyEditor key={key(selected) + "/" + selected.policy.version} target={selected} policy={selected.policy}
        editable={can(identity, "configure", selected.namespace, selected.service)} />
      {history.isError && <p role="alert">{history.error.message}</p>}
      {history.data && <details>
        <summary>策略历史</summary>
        <ul className="checks">
          {history.data.revisions.map((revision) => <li key={revision.id}>
            {revision.policy.version} · {revision.actor} · {dateTime(revision.created_at)}
          </li>)}
          <li>{history.data.default.version} · 部署配置</li>
        </ul>
      </details>}
    </>}
  </section>;
}
