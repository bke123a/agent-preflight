import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity, ArrowUpRight, Box, ChevronRight, CircleAlert, ClipboardCheck, FlaskConical,
  BookOpen, GitBranch, History, LayoutGrid, ListFilter, Play, ShieldCheck, X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api, can } from "./api";
import type { Decision, Release, ReleaseDetail as ReleaseRecord } from "./api";
import { dateTime } from "./presentation";
import { ReleaseDetail, StatusBadge } from "./ReleaseDetail";
import { Policies } from "./Policies";
import { Knowledge } from "./Knowledge";
import { Publishing } from "./Publishing";

type View = "releases" | "approvals" | "audit" | "policies" | "knowledge" | "publishing";
type Filter = "all" | "active" | "finished";
const viewInfo = {
  releases: { label: "发布总览", description: "查看灰度进度、版本指标与发布决策。" },
  approvals: { label: "审批收件箱", description: "复核证据并处理等待确认的灰度发布。" },
  audit: { label: "审计记录", description: "查看最近的发布、审批与执行记录。" },
  policies: { label: "灰度策略", description: "为各服务发布新策略版本，策略从下一次灰度开始生效。" },
  knowledge: { label: "事故知识库", description: "管理事故报告，并验证历史 Agent 能检索到哪些证据。" },
  publishing: { label: "发起发布", description: "选择已有镜像并启动灰度。" },
};
const navigation = [
  { view: "releases", icon: LayoutGrid },
  { view: "approvals", icon: ClipboardCheck },
  { view: "audit", icon: History },
  { view: "policies", icon: ShieldCheck },
  { view: "knowledge", icon: BookOpen },
  { view: "publishing", icon: Play },
] as const;
const filters = [
  ["all", "全部"], ["active", "进行中"], ["finished", "已结束"],
] as const;
const terminal = (release: Release) => ["aborted", "promoted", "superseded"].includes(release.status);
const errorMessage = (error: unknown) => error instanceof Error ? error.message : "请求未完成，请重试。";

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return (
    <dialog ref={dialog} className="dialog" aria-label={title} onCancel={(event) => { event.preventDefault(); onClose(); }}>
      <div className="dialog-heading"><h2>{title}</h2>
        <button type="button" className="icon-button" aria-label="关闭" onClick={onClose}><X size={19} /></button>
      </div>
      {children}
    </dialog>
  );
}

function ApprovalDialog({
  release, decision, onClose, onSuccess,
}: { release: ReleaseRecord; decision: Decision; onClose: () => void; onSuccess: () => void }) {
  const [note, setNote] = useState("");
  const mutation = useMutation({
    mutationFn: () => api.decide(release.id, release.action!, decision, note, release.observation?.evidence_version),
    onSuccess,
  });
  const approving = decision === "approve";
  const promoting = release.action?.kind === "promote";
  return (
    <Modal title={approving ? (promoting ? "批准继续放量" : "批准中止灰度") : "维持当前灰度"} onClose={onClose}>
      <form onSubmit={(event) => { event.preventDefault(); mutation.mutate(); }}>
        <p className="muted">{release.service} · {release.weight}% 灰度 · 证据 {release.observation?.id.slice(0, 8)}</p>
        <p>{approving ? (promoting ? "批准后将推进一个灰度阶段。" : release.source === "kubernetes" ? "批准后，Argo 将中止灰度并恢复稳定版流量。" :
          "批准后，沙箱流量将回到稳定版。") : "流量将维持在当前阶段，可以稍后重新采样。"}</p>
        <label className="note-label">审批备注（可选）
          <textarea value={note} maxLength={500} onChange={(event) => setNote(event.target.value)} rows={3} />
        </label>
        {mutation.isError && <p className="inline-error" role="alert">{errorMessage(mutation.error)}</p>}
        <div className="dialog-actions">
          <button type="button" className="button outline" onClick={onClose}>取消</button>
          <button className={"button " + (approving ? "danger" : "primary")} disabled={mutation.isPending}>
            {mutation.isPending ? "提交中" : "确认" }
          </button>
        </div>
      </form>
    </Modal>
  );
}

function ReplayDialog({ onClose, onSuccess }: { onClose: () => void; onSuccess: (release: Release) => void }) {
  const scenarios = useQuery({ queryKey: ["scenarios"], queryFn: api.scenarios });
  const [selected, setSelected] = useState("");
  const choice = selected || scenarios.data?.[0]?.key || "";
  const mutation = useMutation({ mutationFn: () => api.replay(choice), onSuccess });
  return (
    <Modal title="回放发布场景" onClose={onClose}>
      <p className="muted">选择一个内置场景，创建一条独立的沙箱发布。</p>
      <form onSubmit={(event) => { event.preventDefault(); if (choice) mutation.mutate(); }}>
        <div className="scenario-options">
          {scenarios.data?.map((scenario) => (
            <label key={scenario.key} className={choice === scenario.key ? "chosen" : ""}>
              <input type="radio" name="scenario" value={scenario.key} checked={choice === scenario.key}
                onChange={() => setSelected(scenario.key)} />
              <span><strong>{scenario.title}</strong><small>{scenario.description} · {scenario.service}</small></span>
            </label>
          ))}
          {scenarios.isPending && <p className="muted">正在读取场景…</p>}
        </div>
        {(mutation.isError || scenarios.isError) &&
          <p className="inline-error" role="alert">{errorMessage(mutation.error || scenarios.error)}</p>}
        <div className="dialog-actions">
          <button type="button" className="button outline" onClick={onClose}>取消</button>
          <button className="button primary" disabled={!choice || mutation.isPending}><Play size={15} />开始回放</button>
        </div>
      </form>
    </Modal>
  );
}

export function App({ signOut, incidentReviews }: { signOut?: () => Promise<void>; incidentReviews: boolean }) {
  const cache = useQueryClient();
  const [view, setView] = useState<View>("releases");
  const [filter, setFilter] = useState<Filter>("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [replayOpen, setReplayOpen] = useState(false);
  const [approval, setApproval] = useState<{ release: ReleaseRecord; decision: Decision } | null>(null);
  const health = useQuery({ queryKey: ["health"], queryFn: api.health });
  const live = health.data?.mode === "kubernetes";
  const identity = useQuery({ queryKey: ["identity"], queryFn: api.me });
  const recent = useQuery({ queryKey: ["releases"], queryFn: () => api.releases(), refetchInterval: 2500 });
  const inbox = useQuery({ queryKey: ["inbox"], queryFn: () => api.releases("approval"), refetchInterval: 2500 });
  const audit = useQuery({ queryKey: ["audit"], queryFn: api.audit, enabled: view === "audit", refetchInterval: 2500 });

  const releases = recent.data ?? [];
  const filtered = view === "approvals" ? inbox.data ?? [] : releases.filter((release) =>
    filter === "all" || (filter === "finished" ? terminal(release) : !terminal(release))
  );
  const selectedInView = view === "releases" && filter === "all" ||
    filtered.some((release) => release.id === selectedId);
  const focusedId = selectedId && selectedInView ? selectedId :
    (filtered.find((release) => release.status === "approval") || filtered[0])?.id ?? null;
  const detail = useQuery({
    queryKey: ["release", focusedId], queryFn: () => api.release(focusedId!),
    enabled: Boolean(focusedId) && (view === "releases" || view === "approvals"), refetchInterval: 1500,
  });

  function refreshData() {
    for (const key of ["releases", "inbox", "release", "audit"]) {
      void cache.invalidateQueries({ queryKey: [key] });
    }
  }

  const resample = useMutation({ mutationFn: api.reassess, onSuccess: refreshData });
  const currentQuery = view === "approvals" ? inbox : recent;
  const currentView = viewInfo[view];
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand"><div className="brand-mark"><GitBranch size={21} /></div><div>Agent Preflight<small>发布决策工作台</small></div></div>
        <div className="sidebar-body">
          <div className="nav-label">工作区</div>
          <nav aria-label="工作区">
            {navigation.filter(({ view: item }) =>
              ((item !== "policies" && item !== "publishing") || live) &&
              (item !== "knowledge" || incidentReviews)
            ).map(({ view: item, icon: Icon }) => (
              <button key={item} className={item === view ? "nav-item active" : "nav-item"}
                type="button" aria-current={item === view ? "page" : undefined} onClick={() => setView(item)}>
                <Icon size={18} /><span>{viewInfo[item].label}</span>
                {item === "approvals" && Boolean(inbox.data?.length) && <b>{inbox.data?.length}</b>}
              </button>
            ))}
          </nav>
        </div>
        <div className="sidebar-footer">
          <div className="sandbox-icon"><FlaskConical size={17} /></div>
          <div><strong>{live ? "Kubernetes" : "本地沙箱"}</strong>
            <small>{live ? "集群模式" : "回放模式"}</small></div>
        </div>
      </aside>

      <main>
        <header className="topbar">
          <div className="breadcrumbs"><span>工作区</span><ChevronRight size={14} /><strong>{currentView.label}</strong></div>
          <div className="topbar-end">
            <span className={"connection" + (recent.isError ? " disconnected" : "")}><i />
              {recent.isError ? "连接异常" : recent.isPending ? "正在连接" : "API 已连接"}
            </span>
            {signOut ? <button className="button outline" title={identity.data?.actor} onClick={() => void signOut()}>退出登录</button> :
              <span className="avatar" title={identity.data?.actor}>AP</span>}
          </div>
        </header>
        <div className="workspace">
          <div className="page-title">
            <div><h1>{currentView.label}</h1><p>{currentView.description}</p></div>
            {view === "releases" && live &&
              <button className="button primary" onClick={() => setView("publishing")}><Play size={15} />发布新版本</button>}
            {health.data?.mode === "replay" &&
              <button className="button primary" onClick={() => setReplayOpen(true)}><Play size={15} />回放场景</button>}
          </div>

          {view === "publishing" ? <Publishing openRelease={(id) => {
            setView("releases"); setFilter("all"); setSelectedId(id); refreshData();
          }} /> : view === "knowledge" ? <Knowledge identity={identity.data} /> :
           view === "policies" ? <Policies identity={identity.data} /> : view === "audit" ? (
            <section className="panel audit-panel">
              <div className="panel-heading"><h2><History size={18} />事件记录</h2></div>
              {audit.isError && <p className="inline-error" role="alert">{errorMessage(audit.error)}</p>}
              {audit.isPending && <p className="muted">正在读取审计记录…</p>}
              {audit.data?.length === 0 && <p className="empty">暂无审计记录</p>}
              {audit.data?.map((event) => (
                <button type="button" className="audit-row" key={event.id} onClick={() => {
                  setView("releases"); setFilter("all"); setSelectedId(event.release_id);
                }}>
                  <span><History size={16} /></span><div><strong>{event.message}</strong><small>{event.service} · {event.actor}</small></div>
                  <time>{dateTime(event.created_at)}</time><ArrowUpRight size={16} />
                </button>
              ))}
            </section>
          ) : (
            <div className="release-grid">
              <section className="panel release-list">
                <div className="list-heading"><h2><Activity size={17} />{view === "approvals" ? "等待审批" : "最近发布"}</h2><span>{filtered.length}</span></div>
                {view !== "approvals" && (
                  <div className="filters" aria-label="发布状态筛选">
                    <ListFilter size={14} />
                    {filters.map(([key, text]) => (
                      <button type="button" key={key} aria-pressed={key === filter} onClick={() => setFilter(key)}>{text}</button>
                    ))}
                  </div>
                )}
                {currentQuery.isError && <p role="alert" className="inline-error list-error">{errorMessage(currentQuery.error)}</p>}
                {currentQuery.isPending ? <div className="empty"><Activity size={20} />正在读取发布</div> :
                  filtered.length === 0 ? <div className="empty"><ShieldCheck size={22} />当前没有符合条件的发布</div> :
                    <div className="list-rows">
                      {filtered.map((release) => (
                        <button type="button" key={release.id} className={"release-row" + (release.id === focusedId ? " selected" : "")}
                          aria-pressed={release.id === focusedId} onClick={() => { setSelectedId(release.id); resample.reset(); }}>
                          <span className="row-icon"><Box size={16} /></span>
                          <span className="row-copy"><strong>{release.service}</strong>
                            <small>{release.canary_revision} · {dateTime(release.created_at)}</small>
                          </span>
                          <StatusBadge status={release.status} />
                        </button>
                      ))}
                    </div>
                }
              </section>
              {detail.isError && !detail.data ?
                <section className="panel empty" role="alert"><CircleAlert size={23} />{errorMessage(detail.error)}</section> :
                detail.data ? <ReleaseDetail key={detail.data.id} release={detail.data}
                  canApprove={can(identity.data, "approve", detail.data.environment, detail.data.service)}
                  canOperate={can(identity.data, "operate", detail.data.environment, detail.data.service)}
                  canReview={can(identity.data, "review", detail.data.environment, detail.data.service)}
                  incidentReviews={incidentReviews}
                  onDecision={(decision) => setApproval({ release: detail.data, decision })}
                  onReassess={() => resample.mutate(detail.data.id)}
                  reassessing={resample.isPending}
                  error={resample.isError ? errorMessage(resample.error) : null} /> :
                  <section className="panel empty"><GitBranch size={23} />{focusedId ? "正在读取发布详情" : "暂无发布详情"}</section>}
            </div>
          )}
        </div>
      </main>

      {replayOpen && <ReplayDialog onClose={() => setReplayOpen(false)} onSuccess={(release) => {
        cache.setQueryData<Release[]>(["releases"], (previous = []) => [release, ...previous].slice(0, 50));
        setFilter("all"); setView("releases"); setSelectedId(release.id); setReplayOpen(false); refreshData();
      }} />}
      {approval && <ApprovalDialog release={approval.release} decision={approval.decision}
        onClose={() => setApproval(null)} onSuccess={() => { setApproval(null); refreshData(); }} />}
    </div>
  );
}
