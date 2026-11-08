import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Box, GitBranch, History } from "lucide-react";
import { useState } from "react";
import { api, type PublishTarget } from "./api";
import { dateTime } from "./presentation";

export function Publishing({ openRelease }: { openRelease: (id: string) => void }) {
  const targets = useQuery({ queryKey: ["publish-targets"], queryFn: api.publishTargets });
  const [scope, setScope] = useState("");
  const key = (target: PublishTarget) => `${target.namespace}/${target.service}`;
  const target = targets.data?.find((item) => key(item) === scope) ??
    targets.data?.find((item) => !item.unavailable) ?? targets.data?.[0];
  return <div className="publishing-workspace">
    <section className="panel audit-panel knowledge-tools publishing-target">
      {targets.isPending && <p>正在读取已接入服务…</p>}
      {targets.error && <p role="alert">{targets.error.message}</p>}
      {targets.data?.length === 0 && <p>当前没有可查看的已接入服务。</p>}
      {target && <label>目标服务
        <select value={key(target)} onChange={(event) => setScope(event.target.value)}>
          {targets.data?.map((item) => <option key={key(item)} value={key(item)}>
            {key(item)}{item.unavailable ? "（不可发布）" : ""}
          </option>)}
        </select>
      </label>}
      {target?.unavailable && <p className="muted" role="status">{target.unavailable}</p>}
    </section>
    {target && !target.unavailable && <PublishForm key={key(target)} target={target} openRelease={openRelease} />}
  </div>;
}

function PublishForm({ target, openRelease }: { target: PublishTarget; openRelease: (id: string) => void }) {
  const cache = useQueryClient();
  const [image, setImage] = useState("");
  const [confirmed, setConfirmed] = useState<{
    id: string; uid: string; generation: number; image: string;
  } | null>(null);
  const previewKey = ["publish-preview", target];
  const historyKey = ["publish-history", target];
  const preview = useQuery({ queryKey: previewKey, queryFn: () => api.publishPreview(target) });
  const history = useQuery({
    queryKey: historyKey, queryFn: () => api.publishHistory(target), refetchInterval: 3000,
  });
  const submit = useMutation({
    mutationFn: (payload: NonNullable<typeof confirmed>) => api.startPublish(target, payload),
    onSettled: () => {
      void cache.invalidateQueries({ queryKey: historyKey });
      void cache.invalidateQueries({ queryKey: previewKey });
    },
  });
  const data = preview.data;
  const candidate = data?.images.find((entry) => entry.image === image);
  return <div className="knowledge-layout">
    <section className="panel audit-panel knowledge-tools">
      <div className="panel-heading"><h2><GitBranch size={18} />核对版本</h2></div>
      {preview.error && <p className="inline-error" role="alert">{preview.error.message}</p>}
      {preview.isPending && <p>正在读取 Rollout…</p>}
      {data && <>
        <div className="stable-image">
          <span><Box size={16} />当前稳定版</span>
          <code>{data.stable?.image ?? "待确认"}</code>
          {data.stable?.commit && <small>Git {data.stable.commit}</small>}
        </div>
        <label>候选镜像
          <select value={image} disabled={submit.isPending} onChange={(event) => {
            setImage(event.target.value); setConfirmed(null); submit.reset();
          }}>
            <option value="">选择已登记的镜像</option>
            {data.images.map((entry) => <option key={entry.image}>{entry.image}</option>)}
          </select>
        </label>
        {candidate && <small>Git {candidate.commit}</small>}
        {data.blocked && <p className="muted">{data.blocked}</p>}
        <div className="knowledge-actions">
          <button type="button" className="button outline" disabled={preview.isFetching || submit.isPending}
            onClick={() => { setConfirmed(null); submit.reset(); void preview.refetch(); }}>刷新版本</button>
          {!confirmed && <button type="button" className="button primary"
            disabled={!candidate || Boolean(data.blocked) || preview.isFetching}
            onClick={() => setConfirmed({ id: crypto.randomUUID(), uid: data.uid, generation: data.generation, image })}>
            发起灰度
          </button>}
        </div>
      </>}
      {confirmed && !submit.isSuccess && <div className="change">
        <p>确认部署到 {target.namespace}/{target.service}？Argo 将按该服务的灰度步骤启动候选版。</p>
        <pre className="knowledge-original">{confirmed.image}</pre>
        <div className="knowledge-actions">
          <button type="button" className="button outline" disabled={submit.isPending}
            onClick={() => { setConfirmed(null); submit.reset(); }}>取消</button>
          <button type="button" className="button primary" disabled={submit.isPending}
            onClick={() => submit.mutate(confirmed)}>{submit.isPending ? "提交中…" : "确认发布"}</button>
        </div>
      </div>}
      {submit.error && <p className="inline-error" role="alert">{submit.error.message}</p>}
      {submit.isSuccess && <p role="status">Rollout 已更新。灰度进入采样后，可从发布记录打开评估。</p>}
    </section>
    <section className="panel audit-panel" aria-label="发布记录">
      <div className="panel-heading"><h2><History size={18} />发布记录</h2></div>
      {history.isPending && <p>正在读取记录…</p>}
      {history.error && <p className="inline-error" role="alert">{history.error.message}</p>}
      {history.data?.length === 0 && <p className="muted">暂无页面发布记录。</p>}
      <ul className="knowledge-list">
        {history.data?.map((item) => <li key={item.id}>
          <div><strong>{item.image}</strong>
            <small>{item.actor} · {dateTime(item.created_at)} · Git {item.commit.slice(0, 8)}</small>
            <small>{item.release_id ? "已发现灰度" : item.applied ? "已更新 Rollout" : "提交未确认"}</small>
          </div>
          {item.release_id && <button type="button" className="button outline"
            onClick={() => openRelease(item.release_id!)}>查看灰度评估</button>}
        </li>)}
      </ul>
    </section>
  </div>;
}
