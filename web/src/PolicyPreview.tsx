import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Policy, type Thresholds } from "./api";

const labels = {
  pass: "达标",
  regression: "指标退化",
  insufficient: "证据不足",
};

const fields = [
  { name: "minimum_requests", label: "每版最少请求数", min: 1, step: 1 },
  { name: "max_error_rate", label: "灰度版错误率上限（%）", min: 0, max: 100, step: "any" },
  { name: "max_error_delta", label: "错误率差上限（百分点）", min: 0, max: 100, step: "any" },
  { name: "max_latency_ratio", label: "P95 延迟倍数上限", min: 1, step: "any" },
] as const;

export function PolicyPreview({ release, observation, policy }: {
  release: string;
  observation: string;
  policy: Policy;
}) {
  const [draft, setDraft] = useState<Thresholds>(() => ({
    minimum_requests: policy.minimum_requests,
    max_error_rate: policy.max_error_rate,
    max_error_delta: policy.max_error_delta,
    max_latency_ratio: policy.max_latency_ratio,
  }));
  const preview = useMutation({
    mutationFn: (thresholds: Thresholds) => api.previewPolicy(release, observation, thresholds),
  });

  return <details className="change">
    <summary>用此快照试算阈值</summary>
    <p className="muted">试算复用此窗口的采样数据，评估单窗口指标。</p>
    <form
      className="policy-form"
      onSubmit={(event) => {
        event.preventDefault();
        preview.mutate(draft);
      }}
    >
      {fields.map((field) => <label key={field.name}>{field.label}
        <input type="number" required value={Number.isNaN(draft[field.name]) ? "" : draft[field.name]}
          min={field.min} max={"max" in field ? field.max : undefined} step={field.step}
          disabled={preview.isPending}
          onChange={(event) => {
            setDraft({ ...draft, [field.name]: event.currentTarget.valueAsNumber });
            preview.reset();
          }} />
      </label>)}
      <button className="button outline" disabled={preview.isPending}>
        {preview.isPending ? "试算中…" : "试算"}
      </button>
    </form>
    <div aria-live="polite">
      {preview.error && <p role="alert">{preview.error.message}</p>}
      {preview.data && <>
        <p>原策略 {preview.data.recorded_policy} · {labels[preview.data.recorded_outcome]}</p>
        <p><strong>试算结果 · {labels[preview.data.candidate.outcome]}</strong></p>
        <p>{preview.data.candidate.reason}</p>
        <ul className="checks">{preview.data.candidate.checks.map((check) => <li key={check}>{check}</li>)}</ul>
      </>}
    </div>
  </details>;
}
