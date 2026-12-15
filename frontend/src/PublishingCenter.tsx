import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type MediaJob } from "./api";
import PublishStudio, { PublishBulkAction, type PublishInitialMetadata } from "./PublishStudio";
import PublishAccountLogin from "./PublishAccountLogin";
import PublishAccountRecovery from "./PublishAccountRecovery";
import ManualPublishAccounts from "./ManualPublishAccounts";
import PublishAccountGroup from "./PublishAccountGroup";
import { AITOEARN_UI_ENABLED } from "./publishing-features";
import "./publishing-center.css";
import type { WorkflowLocation } from "./task-records";

export type PublishingSection = "accounts" | "videos" | "history";
export type PublishingIntent = { token: string; userId: string } & (
  { kind: "prepare"; job: MediaJob; metadata?: PublishInitialMetadata; allowedPlatform?: string }
  | ({ kind: "history"; batchId: string } & WorkflowLocation)
);
type Account = { id: string; platform: string; nickname: string; group?: string; status: string; selectable: boolean; reason?: string };
type Catalog = { configured: boolean; accounts: Account[]; platforms: { id: string; name: string; authorization_supported?: boolean; video_supported: boolean; reason?: string }[]; runtime?: { message?: string } };
const sectionNames: Record<PublishingSection, string> = { accounts: "平台账号", videos: "发布视频", history: "发布记录" };
const readableTime = (value: string) => new Date(value).toLocaleString("zh-CN", { hour12: false });

function PlatformAccounts({ active, onAuthError, onSettings }: {
  active: boolean; onAuthError: (error: unknown) => void; onSettings: () => void;
}) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useScopedError();
  const [checking, setChecking] = useState("");
  const [query, setQuery] = useState("");
  const [platform, setPlatform] = useState("");
  const [group, setGroup] = useState("");
  const generation = useRef(0);
  const checkingRef = useRef(false);
  const reportError = useCallback((reason: unknown) => {
    if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
    else setError(reason instanceof Error ? reason : "暂时无法读取平台账号，请重试。");
  }, [onAuthError]);
  const load = useCallback(async () => {
    const request = ++generation.current;
    setLoading(true); setError("");
    try {
      const result = await api<Catalog>("/publishing/browser/catalog");
      if (!Array.isArray(result.accounts) || !Array.isArray(result.platforms)) throw new Error("平台账号数据不完整，请重试。");
      if (generation.current === request) setCatalog(result);
    } catch (reason) { if (generation.current === request) reportError(reason); }
    finally { if (generation.current === request) setLoading(false); }
  }, [reportError]);
  useEffect(() => {
    if (active) void load();
    return () => { generation.current++; };
  }, [active, load]);
  const check = async (account: Account) => {
    if (checkingRef.current) return;
    checkingRef.current = true; setChecking(account.id); setError("");
    try {
      const result = await api<Account>(`/publishing/browser/accounts/${encodeURIComponent(account.id)}/check`, { method: "POST" });
      setCatalog(previous => previous && { ...previous, accounts: previous.accounts.map(item => item.id === result.id ? result : item) });
    } catch (reason) { reportError(reason); }
    finally { checkingRef.current = false; setChecking(""); }
  };
  const groups = useMemo(() => Array.from(new Set(catalog?.accounts.map(account => account.group || "").filter(Boolean))).sort(), [catalog]);
  const accounts = catalog?.accounts.filter(account => (!platform || account.platform === platform) && (!group || account.group === group)
    && `${account.nickname} ${account.group || ""}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())) || [];
  const names = Object.fromEntries(catalog?.platforms.map(item => [item.id, item.name]) || []);
  return <section className="publishing-accounts" aria-labelledby="publishing-accounts-title">
    <div className="publishing-section-heading"><div><h2 id="publishing-accounts-title">平台账号</h2><p>在官方窗口登录账号，集中查看授权状态和账号分组。</p></div>
      <button type="button" className="secondary" disabled={loading || Boolean(checking)} onClick={() => void load()}>{loading ? "正在读取…" : "刷新账号"}</button></div>
    <div className="panel publishing-connect"><div><h3>添加平台账号</h3></div>
      {catalog?.configured && <PublishAccountLogin active={active} platforms={catalog.platforms.filter(item => item.authorization_supported ?? item.video_supported)} onConnected={() => void load()} onAuthError={onAuthError} />}
      {catalog && !catalog.configured && <p role="status">{catalog.runtime?.message || "当前无法打开平台登录窗口，请稍后刷新。"}</p>}
      {AITOEARN_UI_ENABLED && <details><summary>其他发布服务</summary><p>使用 AiToEarn 时，可在设置中心维护连接信息。</p><button type="button" className="text-button" onClick={onSettings}>设置发布服务</button></details>}
    </div>
    {error && <div className="alert error" role="alert">{error}<button type="button" className="text-button" onClick={() => void load()}>重试</button></div>}
    <div className="publishing-account-filters">
      <label>平台<select aria-label="平台" value={platform} onChange={event => setPlatform(event.target.value)}><option value="">全部平台</option>{catalog?.platforms.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label>账号分组<select aria-label="筛选账号分组" value={group} onChange={event => setGroup(event.target.value)}><option value="">全部分组</option>{groups.map(item => <option key={item} value={item}>{item}</option>)}</select></label>
      <label>搜索账号<input type="search" value={query} placeholder="账号昵称或分组" onChange={event => setQuery(event.target.value)} /></label>
      <span className="publishing-result-count">{accounts.length} 个账号</span>
    </div>
    {loading && !catalog ? <p role="status">正在读取平台账号…</p> : !error && !accounts.length ? <div className="panel publishing-empty"><h3>{query || platform || group ? "没有符合条件的账号" : "还没有连接平台账号"}</h3><p>{query || platform || group ? "调整筛选条件，查看其他账号。" : "先在上方选择平台并完成登录，再准备发布视频。"}</p></div> : null}
    <div className="publishing-account-list">{accounts.map(account => <article className="panel publishing-account-card" key={account.id}>
      <header><span className="publishing-platform-name">{names[account.platform] || account.platform}</span><span className={`publishing-account-status ${account.selectable ? "is-connected" : "is-attention"}`}>{account.selectable ? "已授权" : "需检查登录"}</span></header>
      <h3>{account.nickname || "未命名账号"}</h3>{account.reason && <p>{account.reason}</p>}
      <PublishAccountGroup account={account} onSaved={value => setCatalog(previous => previous && { ...previous, accounts: previous.accounts.map(item => item.id === account.id ? { ...item, group: value } : item) })} onError={reportError} />
      <footer><button type="button" className="text-button" disabled={Boolean(checking)} onClick={() => void check(account)}>{checking === account.id ? "正在检查…" : "检查登录状态"}</button>
        <PublishAccountRecovery active={active} target={{ platform: account.platform, account_id: account.id, account_name: account.nickname, error: { code: "account_unavailable" } }} onChanged={() => void load()} onError={reportError} /></footer>
    </article>)}</div>
  </section>;
}

function VideoPicker({ active, onChoose, onCreateVideo, onAuthError }: {
  active: boolean; onChoose: (job: MediaJob) => void; onCreateVideo: () => void; onAuthError: (error: unknown) => void;
}) {
  const [jobs, setJobs] = useState<MediaJob[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useScopedError();
  const [query, setQuery] = useState("");
  const generation = useRef(0);
  const load = useCallback(async () => {
    const request = ++generation.current;
    setLoading(true); setError("");
    try {
      const result = await api<{ items: MediaJob[] }>("/media/jobs");
      if (!Array.isArray(result.items)) throw new Error("成片列表不完整，请重试。");
      if (generation.current === request) { setJobs(result.items.filter(job => job.status === "succeeded")); setLoaded(true); }
    } catch (reason) {
      if (generation.current !== request) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setError(reason instanceof Error ? reason : "暂时无法读取成片，请重试。");
    } finally { if (generation.current === request) setLoading(false); }
  }, [onAuthError]);
  useEffect(() => { if (active) void load(); return () => { generation.current++; }; }, [active, load]);
  const visible = jobs.filter(job => (job.title || job.script).toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  return <section aria-labelledby="publishing-picker-title"><div className="publishing-section-heading"><div><h2 id="publishing-picker-title">选择要发布的视频</h2><p>从已完成的成片开始，核对封面、文案和目标账号。</p></div>
    <button type="button" className="secondary" disabled={loading} onClick={() => void load()}>{loading ? "正在读取…" : "刷新成片"}</button></div>
    <div className="publishing-video-search"><label>搜索成片<input type="search" value={query} placeholder="视频标题或口播稿" onChange={event => setQuery(event.target.value)} /></label><span>{visible.length} 条成片</span></div>
    {error && <p className="alert error" role="alert">{error}<button type="button" className="text-button" onClick={() => void load()}>重试</button></p>}
    {!loaded && loading ? <p role="status">正在读取已完成的成片…</p> : loaded && !visible.length ? <div className="panel publishing-empty"><h3>{query ? "没有符合条件的成片" : "还没有可发布的成片"}</h3><p>{query ? "换个关键词，查找其他视频。" : "先完成视频制作，成片会出现在这里。"}</p>{!query && <button type="button" className="primary" onClick={onCreateVideo}>去制作视频</button>}</div> : null}
    <div className="publishing-video-grid">{visible.map(job => <button type="button" className="publishing-video-card" key={job.id} onClick={() => onChoose(job)}>
      <span className="publishing-video-symbol" aria-hidden="true">▶</span><span className="publishing-video-info"><strong>{job.title || job.script.slice(0, 60) || "未命名视频"}</strong><small>{readableTime(job.created_at)}</small><span>{job.origin === "workbuddy_skill" ? "WorkBuddy 制作" : "已完成成片"}</span></span><span className="publishing-video-next">准备发布 →</span>
    </button>)}</div>
  </section>;
}

export default function PublishingCenter({ active, userId, section, onSectionChange, intent, onIntentHandled, onAuthError, onSettings, onCreateVideo, onViewAccountData }: {
  active: boolean; userId: string; section: PublishingSection; onSectionChange: (section: PublishingSection) => void;
  intent: PublishingIntent | null; onIntentHandled: (token: string) => void; onAuthError: (error: unknown) => void;
  onSettings: () => void; onCreateVideo: () => void; onViewAccountData: (accountId:string) => void;
}) {
  const [selection, setSelection] = useState<Extract<PublishingIntent, { kind: "prepare" }> | null>(null);
  const [choosing, setChoosing] = useState(true);
  const [batchId, setBatchId] = useState("");
  const [historyTarget, setHistoryTarget] = useState<WorkflowLocation | undefined>();
  const [opened, setOpened] = useState(false);
  const seen = useRef("");
  useEffect(() => { if (active) setOpened(true); }, [active]);
  useEffect(() => {
    if (!active || !intent || intent.userId !== userId || seen.current === intent.token) return;
    seen.current = intent.token;
    if (intent.kind === "prepare") { setSelection(intent); setChoosing(false); onSectionChange("videos"); }
    else { setBatchId(intent.batchId); setHistoryTarget(intent); onSectionChange("history"); }
    onIntentHandled(intent.token);
  }, [active, intent, userId, onSectionChange, onIntentHandled]);
  const submitted = (id: string) => { setBatchId(id); onSectionChange("history"); };
  if (!opened && !active) return null;
  return <section className="publishing-center" aria-labelledby="publishing-center-title">
    <header className="publishing-center-heading" hidden={section === "videos" && !choosing}><div><h1 id="publishing-center-title">多渠道发布</h1></div></header>
    <nav className="publishing-tabs" aria-label="多渠道发布分类">{(Object.keys(sectionNames) as PublishingSection[]).map(id => <button type="button" key={id} aria-current={section === id ? "page" : undefined} className={section === id ? "is-active" : ""} onClick={() => onSectionChange(id)}>{sectionNames[id]}</button>)}</nav>
    <div hidden={section !== "accounts"}><ManualPublishAccounts active={active && section === "accounts"} onError={onAuthError} onViewAccountData={onViewAccountData}/></div>
    <div hidden={section !== "videos"}>
      {choosing && <div className="publishing-video-actions"><button type="button" className="secondary" onClick={() => onSectionChange("accounts")}>管理平台账号资料</button></div>}
      <div hidden={!choosing}><VideoPicker active={active && section === "videos" && choosing} onAuthError={onAuthError} onCreateVideo={onCreateVideo} onChoose={job => { setSelection({ kind: "prepare", token: crypto.randomUUID(), userId, job }); setChoosing(false); }} /></div>
      {selection && <div hidden={choosing}>
        {selection.metadata && <button type="button" className="text-button publishing-choose-again" onClick={() => setChoosing(true)}>← 选择其他视频</button>}
        <PublishStudio key={selection.token} userId={userId} active={active && section === "videos" && !choosing} mode="prepare" job={selection.job} initialMetadata={selection.metadata} allowedPlatform={selection.allowedPlatform} onBack={() => setChoosing(true)} onSubmitted={submitted} onAuthError={onAuthError} onSettings={() => onSectionChange("accounts")} />
      </div>}
    </div>
    <div hidden={section !== "history"}><PublishStudio userId={userId} active={active && section === "history"} mode="history" initialTarget={historyTarget} initialBatchId={batchId} onBack={() => onSectionChange("videos")} onSubmitted={submitted} onAuthError={onAuthError} onSettings={() => onSectionChange("accounts")} /></div>
  </section>;
}
