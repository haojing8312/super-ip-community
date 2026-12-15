import { isAuthenticationError } from "./feedback-policy";
import { accountReconnect } from "./account-reconnect";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { FileActions } from "./LocalFileActions";
import MediaPreview from "./MediaPreview";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type MediaJob } from "./api";
import MediaDialog from "./MediaDialog";
import { useConfirmDialog } from "./ConfirmDialog";
import { useLocalDraft } from "./localDraft";
import { AITOEARN_UI_ENABLED } from "./publishing-features";
import PublishAccountLogin from "./PublishAccountLogin";
import PublishAccountGroup from "./PublishAccountGroup";
import PublishBulkDialog from "./PublishBulkDialog";
import PlatformPublishSettings from "./PlatformPublishSettings";
import { bodyLength, composeTopics } from "./channel-copy";
import { biliOptions, biliTagIssue } from "./bilibili-publish-options";
import PublishDraftEditor from "./PublishDraftEditor";
import PublishAccountRecovery from "./PublishAccountRecovery";
import PublishConflictNotice, { conflictsFromError, type PublishConflict } from "./PublishConflictNotice";
import PublishPendingReview from "./PublishPendingReview";
import PublishConnectionUpdates from "./PublishConnectionUpdates";
import PublishAccountPicker from "./PublishAccountPicker";
import PublishOfficialHandoff, { PublishModeration, type Handoff, type Moderation } from "./PublishOfficialHandoff";
import { resolvePublishContent, resolvePublishCover } from "./publish-content";
import { isPublishCoverReference, localScheduleValue, readPublishCover, savePublishCover, type PublishCoverReference } from "./publish-draft-assets";
import "./publish-composer.css";
import { LocalScheduleInput, PublishQueueControls } from "./PublishQueueControls";
import "./publish.css";
import ManualPublishPlan from "./ManualPublishPlan";
import { notifyFailure } from "./Notifications";

export type PublishInitialMetadata = { title: string; body: string; tags?: string[]; coverDataUrl?: string; sourceKey?: string; copySource?: import('./manual-publishing-api').ManualCopySource; channelCovers?: Record<string, string>; channelCoverVariants?: Record<string,{usage:string;data_url:string}[]>; channels?: string[]; channelMetadata?: Record<string, { title: string; description: string; short_title: string; tags?: string[] }> };

type BatchStatus = "scheduled" | "paused" | "cancelled" | "draft" | "queued" | "paused_auth" | "uploading" | "creating_flow" | "submitted" | "unknown" | "failed";
type TargetStatus = "draft" | "queued" | "submitted" | "processing" | "needs_user_action" | "published" | "failed" | "unknown" | "cancelled";
type OptionValue = string | number | boolean;
type PublishIssue = { message: string; pending?: boolean; targetKey?: string; focus?: "title" | "body" | "schedule" | "accounts" | "cover" };
type OptionField = {
  name: string;
  label: string;
  required: boolean;
  value_type: "list" | "tree" | "text" | "number" | "boolean";
  choices?: OptionChoice[];
  min_length?: number;
  max_length?: number; pattern?: string;
};
type OptionChoice = { value: string | number; label: string; disabled?: boolean; children?: OptionChoice[] };
type PublishAccount = { group?: string; id: string; platform: string; nickname: string; avatar?: string; status: string; selectable: boolean; reason?: string };
type PublishPlatform = { id: string; name: string; authorization_supported?: boolean; video_supported: boolean; reason?: string; content_limits?: { title_max?: number; body_max?: number; title_field?: boolean; length_unit?: string; body_length_unit?: string }; media_rules?: unknown };
type Catalog = { configured: boolean; region: string | null; accounts: PublishAccount[]; platforms: PublishPlatform[]; runtime?: { available: boolean; message: string } };
type PublishCheck = { target_id?: string; level: "error" | "warning"; code: string; message: string };
type PublishTarget = {
  id: string; platform: string; platform_name?: string; account_id: string; account_name: string; title: string; body: string;
  option: Record<string, OptionValue>; option_labels?: Record<string, string>; cover_url?: string; status: TargetStatus; task_id?: string; record_id?: string;
  work_id?: string; work_url?: string; action_url?: string; action_expires_at?: string;
  progress_message?: string; message?: string; upload_progress?: number | null;
  handoff?: Handoff; moderation?: Moderation; manual_record?: {plan_id:string;state:string;confirmed_at?:string};
  error?: string | { code?: string; message?: string };
};
type PublishBatch = {
  id: string; request_id: string; media_job_id: string; status: BatchStatus; version: number; snapshot_hash: string;
  title: string; body: string; created_at: string; updated_at: string; preview_url?: string; cover_url?: string;
  checks: PublishCheck[]; targets: PublishTarget[]; flow_id?: string;
  media_released?: boolean;
  provider?: "browser" | "aitoearn";
  publish_at?: string;
  error?: string | { code?: string; message?: string };
  counts?: Partial<Record<TargetStatus, number>>; target_counts?: Partial<Record<TargetStatus, number>>;
  display_counts?: Record<string, number>;
};
type TargetEdit = { contentSource?: "shared" | "channel"; customized?: boolean; override: boolean; title: string; body: string; option: Record<string, OptionValue> };
type CoverSelection = { dataUrl: string; name: string };
type PublishFormDraft = { selected: string[]; edits: Record<string, TargetEdit>; title: string; body: string;
  provider?: "browser" | "aitoearn"; publishAt?: string; timeZone?: string; sharedCover?: PublishCoverReference | null; targetCoverRefs?: Record<string, PublishCoverReference> };
type OptionState = { status: "loading" | "loaded" | "error"; fields: OptionField[]; error?: string; code?: string };
type DraftPayload = {
  workflow_run_id?: string;
  request_id: string; media_job_id: string; title: string; body: string; cover_data_url?: string;
  targets: { platform: string; account_id: string; title?: string; body?: string; cover_data_url?: string; option: Record<string, OptionValue> }[];
};

const batchLabels: Record<BatchStatus, string> = {
  scheduled: "等待定时提交", paused: "已暂停", cancelled: "未提交账号已取消",
  draft: "待确认", queued: "等待提交", paused_auth: "等待重新登录", uploading: "上传素材中",
  creating_flow: "正在提交平台任务", submitted: "平台任务已提交", unknown: "提交结果待确认", failed: "提交失败",
};
const targetLabels: Record<TargetStatus, string> = {
  draft: "待确认", queued: "等待提交", submitted: "已提交平台任务", processing: "平台处理中", needs_user_action: "需你完成操作",
  published: "已发布", failed: "发布失败", unknown: "结果待确认", cancelled: "已取消",
};
const accountKey = (platform: string, accountId: string) => `${platform}\u0000${accountId}`;
const hasBlockingCheck = (checks: PublishCheck[] | undefined) => (checks || []).some(check => check.level === "error");
const formatTime = (value?: string) => {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
};
const errorMessage = (error: unknown) => error instanceof Error ? error.message : "操作未完成，请重试。";
const targetError = (error?: PublishTarget["error"]) => typeof error === "string" ? error : error?.message || "";
const platformNames: Record<string, string> = { douyin: "抖音", kuaishou: "快手", xhs: "小红书", wxSph: "视频号", bilibili: "B站", xiaohongshu: "小红书", wechat_channels: "微信视频号" };
const platformLabel = (target: PublishTarget) => target.platform_name || platformNames[target.platform] || target.platform;
const batchLabel = (batch: PublishBatch) => {
  if (batch.display_counts?.moderation_rejected || batch.display_counts?.moderation_restricted || batch.display_counts?.moderation_removed) return "有作品审核未通过或展示受限";
  if (batch.status === "submitted") {
    const counts = batch.counts || batch.target_counts || batch.targets?.reduce<Partial<Record<TargetStatus, number>>>((result, target) => {
      result[target.status] = (result[target.status] || 0) + 1;
      return result;
    }, {});
    const total = counts ? Object.values(counts).reduce((sum, count) => sum + (count || 0), 0) : 0;
    if (total > 0) {
      if (counts?.published === total) return "全部已发布";
      if (counts?.needs_user_action === total) return "待官方页面确认";
      const terminal = (counts?.published || 0) + (counts?.failed || 0) + (counts?.cancelled || 0);
      if (terminal === total) {
        if (counts?.published) return "部分已发布";
        return counts?.failed === total ? "全部失败" : "均未发布";
      }
    }
  }
  return batchLabels[batch.status] || batch.status;
};
function selectableChoice(choices: OptionChoice[], value: OptionValue): boolean {
  for (const choice of choices) {
    if (choice.value === value) return !choice.disabled && !choice.children?.length;
    if (choice.children?.length && selectableChoice(choice.children, value)) return true;
  }
  return false;
}
function isPublishFormDraft(value: unknown): value is PublishFormDraft {
  if (!value || typeof value !== "object") return false;
  const draft = value as Partial<PublishFormDraft>;
  if (typeof draft.title !== "string" || typeof draft.body !== "string" || !Array.isArray(draft.selected)
      || !draft.selected.every(item => typeof item === "string") || !draft.edits || typeof draft.edits !== "object") return false;
  if (draft.provider !== undefined && !["browser", "aitoearn"].includes(draft.provider)
      || draft.publishAt !== undefined && (typeof draft.publishAt !== "string" || !Number.isFinite(Date.parse(draft.publishAt)))
      || draft.timeZone !== undefined && typeof draft.timeZone !== "string"
      || draft.sharedCover != null && !isPublishCoverReference(draft.sharedCover)
      || draft.targetCoverRefs !== undefined && (!draft.targetCoverRefs || typeof draft.targetCoverRefs !== "object" || !Object.values(draft.targetCoverRefs).every(isPublishCoverReference))) return false;
  return Object.values(draft.edits).every(edit => !!edit && typeof edit === "object" && typeof edit.override === "boolean"
    && typeof edit.title === "string" && typeof edit.body === "string" && !!edit.option && typeof edit.option === "object"
    && Object.values(edit.option).every(option => ["string", "number", "boolean"].includes(typeof option)));
}
const validExternalUrl = (value?: string) => {
  if (!value) return "";
  try { const url = new URL(value); return url.protocol === "https:" ? url.href : ""; }
  catch { return ""; }
};
const validMediaUrl = (value?: string) => {
  if (!value) return "";
  try { const url = new URL(value, window.location.origin); return url.origin === window.location.origin && url.pathname.startsWith("/api/") ? url.href : ""; }
  catch { return ""; }
};
const frozenTargetCoverUrl = (batchId: string, target: PublishTarget) => validMediaUrl(target.cover_url)
  || `/api/publishing/batches/${encodeURIComponent(batchId)}/targets/${encodeURIComponent(target.id)}/cover`;

async function readCoverFile(file: File): Promise<CoverSelection> {
  if (!["image/png", "image/jpeg"].includes(file.type)) throw new Error("封面只支持 JPG 或 PNG 图片。");
  if (file.size === 0) throw new Error("封面图片为空，请重新选择。");
  if (file.size > 10 * 1024 * 1024) throw new Error("封面不能超过 10 MiB，请压缩后重试。");
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("封面读取失败，请重新选择。"));
    reader.readAsDataURL(file);
  });
  if (!/^data:image\/(png|jpeg);base64,/.test(dataUrl)) throw new Error("封面图片格式无法识别，请重新选择。");
  return { dataUrl, name: file.name };
}

function reportError(error: unknown, onAuthError: (error: unknown) => void, setError: (message: unknown) => void) {
  if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error);
  else setError(error);
}

function ConfirmBatchDialog({ batch, busy, error, conflicts = [], onOpenRecord, closeLabel = "返回修改", onClose, onConfirm }: {
  batch: PublishBatch; busy: boolean; error: string; closeLabel?: string; onClose: () => void; onConfirm: () => void;
  conflicts?: PublishConflict[]; onOpenRecord?: (id: string) => void;
}) {
  const coverUrl = validMediaUrl(batch.cover_url) || `/api/publishing/batches/${encodeURIComponent(batch.id)}/cover`;
  return <MediaDialog title="核对发布内容" onClose={onClose}>
    <div className="publish-confirm">
      <p className="publish-notice">{batch.provider === "browser" ? "将直接发布到以下" : AITOEARN_UI_ENABLED ? "将通过 AiToEarn 发布到以下" : "将通过原发布服务发布到以下"} <strong>{batch.targets.filter(target => ["draft", "queued"].includes(target.status)).length}</strong> 个未提交账号，请确认内容。{batch.publish_at && `定时提交：${formatTime(batch.publish_at)}。`}</p>
      {batch.publish_at && <p className="publish-muted">到时需保持工作台运行、账号登录和网络连接；暂停后若已过约定时间，再次确认将立即提交。</p>}
      <div className="publish-confirm-media"><img src={coverUrl} alt="本次发布封面" /><div><strong>{batch.title || "未命名视频"}</strong></div></div>
      {batch.checks?.length > 0 && <CheckList checks={batch.checks} />}
      {batch.targets.some(target => target.option.publish_method === "official_page") && <p className="publish-notice">需要官方确认的账号会保留素材与文案，等待你打开官方页面核对版权、声明并点击发表；确认这里不会代替官方页面发表。</p>}
      <div className="publish-confirm-targets">{batch.targets.map(target => <article key={target.id}>
        <h3>{platformLabel(target)} · {target.account_name || target.account_id}</h3>
        <div className="publish-confirm-target-content"><img src={frozenTargetCoverUrl(batch.id, target)} alt={`${target.account_name || target.account_id}最终发布封面`} /><div>
          {target.platform !== "kuaishou" && <p><b>{target.platform === "wxSph" ? "短标题" : "标题"}</b>{target.platform === "wxSph" ? String(target.option.short_title ?? target.title ?? "（空）") : target.title || "（空）"}</p>}<p><b>正文</b>{target.body || "（空）"}</p>
          {target.platform === "bilibili" && <p className="publish-bili-confirm">版权：{String(target.option.copyright) === "1" ? "自制" : String(target.option.copyright) === "2" ? "转载" : "尚未选择"} · 创作声明：{String(target.option.creation_statement || "尚未选择")}</p>}
          {target.platform !== "bilibili" && <p className="publish-bili-confirm">版权：请确认素材授权与原创归属 · AI 声明：{({ai:"含 AI 生成合成内容",none:"不含需声明的 AI 内容",manual:"在官方页面核对"} as Record<string,string>)[String(target.option.creation_statement)] || "请核对本次作品"}</p>}
          {Object.keys(target.option || {}).length > 0 && <details className="publish-diagnostics"><summary>发布选项</summary><small>{Object.entries(target.option).map(([key, value]) => `${target.option_labels?.[key] || ({ short_title: "短标题" } as Record<string,string>)[key] || key}：${String(value)}`).join(" · ")}</small></details>}
        </div></div>
      </article>)}</div>
      {error && <p className="alert error" role="alert">{error}</p>}
      {conflicts.length > 0 && onOpenRecord && <PublishConflictNotice conflicts={conflicts} onOpenRecord={onOpenRecord} />}
      <div className="publish-confirm-actions"><button type="button" className="secondary" disabled={busy} onClick={onClose}>{closeLabel}</button><button type="button" className="primary" disabled={busy || conflicts.length > 0 || hasBlockingCheck(batch.checks) || !batch.targets.length} onClick={onConfirm}>{busy ? "正在确认…" : `确认提交到 ${batch.targets.filter(target => ["draft", "queued"].includes(target.status)).length} 个账号`}</button></div>
    </div>
  </MediaDialog>;
}

function CheckList({ checks }: { checks: PublishCheck[] }) {
  return <ul className="publish-checks">{checks.map((check, index) => <li key={`${check.code}-${check.target_id || "batch"}-${index}`} className={`is-${check.level}`}><strong>{check.level === "error" ? "需修正" : "请留意"}</strong><span>{check.message}</span></li>)}</ul>;
}

function OptionInput({ id, field, value, onChange }: { id: string; field: OptionField; value: OptionValue | undefined; onChange: (value: OptionValue | undefined) => void }) {
  const [pasteError, setPasteError] = useScopedError();
  if (field.value_type === "list" || field.value_type === "tree") {
    if (!field.choices?.length) return <p className="publish-field-error" role="alert">{field.label}需要填写，但暂时无法获取选项。请刷新账号或联系管理员。</p>;
    const flattened: { choice: OptionChoice; depth: number }[] = [];
    const visit = (choices: OptionChoice[], depth: number) => { for (const choice of choices) { flattened.push({ choice, depth }); if (choice.children?.length) visit(choice.children, depth + 1); } };
    visit(field.choices, 0);
    const selectedIndex = flattened.findIndex(item => String(item.choice.value) === String(value));
    return <select id={id} value={selectedIndex < 0 ? "" : String(selectedIndex)} onChange={event => onChange(event.target.value === "" ? undefined : flattened[Number(event.target.value)]?.choice.value)}><option value="">请选择</option>{flattened.map(({ choice, depth }, index) => <option key={`${index}-${String(choice.value)}`} value={index} disabled={choice.disabled || Boolean(choice.children?.length)}>{`${"　".repeat(depth)}${choice.label}`}</option>)}</select>;
  }
  if (field.value_type === "boolean") return <select id={id} value={value === undefined ? "" : String(value)} onChange={event => onChange(event.target.value === "" ? undefined : event.target.value === "true")}><option value="">请选择</option><option value="true">是</option><option value="false">否</option></select>;
  if (field.value_type === "number") return <input id={id} type="number" value={value === undefined ? "" : String(value)} onChange={event => onChange(event.target.value === "" ? undefined : Number(event.target.value))} />;
  const text = value === undefined ? "" : String(value);
  const patternInvalid = Boolean(text && field.pattern && !new RegExp(field.pattern,"u").test(text));
  const limited = field.min_length !== undefined || field.max_length !== undefined;
  const invalid = patternInvalid || (text.length > 0 && field.min_length !== undefined && text.length < field.min_length) || (field.max_length !== undefined && text.length > field.max_length);
  return <><input id={id} type="text" value={text} minLength={field.min_length} maxLength={field.max_length} aria-invalid={invalid || undefined} aria-describedby={limited ? `${id}-length` : undefined} onChange={event => { setPasteError(""); onChange(event.target.value); }} onPaste={event => {
    const input = event.currentTarget;
    const length = input.value.length - ((input.selectionEnd ?? 0) - (input.selectionStart ?? 0)) + event.clipboardData.getData("text").length;
    if (field.max_length !== undefined && length > field.max_length) {
      event.preventDefault();
      setPasteError(`粘贴后超过${field.max_length}字，请缩短后再粘贴；原内容已保留。`);
    } else setPasteError("");
  }} />{limited && <small id={`${id}-length`} className={invalid ? "publish-field-error" : "publish-muted"} role="status" aria-live="polite">{field.min_length !== undefined && field.max_length !== undefined ? `${field.min_length}–${field.max_length}字` : field.max_length !== undefined ? `最多${field.max_length}字` : `至少${field.min_length}字`} · 当前{text.length}{field.max_length !== undefined ? ` / ${field.max_length}` : ""}字{invalid ? "，请调整后再提交" : ""}</small>}{pasteError && <small className="publish-field-error" role="alert">{pasteError}</small>}</>;
}

function PreparePublish({ active, userId, job, onBack, onSubmitted, onAuthError, onSettings, initialMetadata, allowedPlatform, workflowRunId }: {
  active: boolean; userId: string; job: MediaJob; onBack: () => void; onSubmitted: (id: string) => void;
  onAuthError: (error: unknown) => void; onSettings: () => void;
  initialMetadata?: PublishInitialMetadata;
  allowedPlatform?: string;
  workflowRunId?: string;
}) {
  const [catalogState, setCatalogState] = useState<{ owner: string; value: Catalog } | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(true);
  const [catalogError, setCatalogError] = useScopedError();
  const [activeAccountKey, setActiveAccountKey] = useState("");
  const [accountsExpanded, setAccountsExpanded] = useState(true);
  const editorRef = useRef<HTMLElement | null>(null);
  const formDraft = useLocalDraft<PublishFormDraft>({ userId, kind: `publish-${job.id}${initialMetadata?.sourceKey ? ':' + initialMetadata.sourceKey : ''}`,
    initialValue: () => ({ selected: [], edits: {}, title: initialMetadata?.title || job.title?.trim() || "",
      body: [initialMetadata?.body || "", initialMetadata?.tags?.map(tag => '#' + tag.replace(/^#/, '')).join(' ') || ""].filter(Boolean).join('\n\n') }), validate: isPublishFormDraft });
  const { selected, edits, title, body } = formDraft.value;
  const provider = AITOEARN_UI_ENABLED ? formDraft.value.provider || "browser" : "browser";
  useEffect(() => {
    if (!AITOEARN_UI_ENABLED && formDraft.value.provider === "aitoearn") {
      // Preserve saved copy and covers, but require accounts to be selected again:
      // API account IDs must never become direct-publish targets.
      formDraft.update(previous => ({ ...previous, provider: "browser", selected: [] }));
    }
  }, [formDraft.value.provider, formDraft.update]);
  const catalogOwner = `${userId}\u0000${provider}`;
  const catalog = catalogState?.owner === catalogOwner ? catalogState.value : null;
  const setCatalog = useCallback((update: Catalog | null | ((previous: Catalog | null) => Catalog | null)) => {
    setCatalogState(previous => {
      const value = typeof update === "function" ? update(previous?.owner === catalogOwner ? previous.value : null) : update;
      return value ? { owner: catalogOwner, value } : null;
    });
  }, [catalogOwner]);
  const catalogScope = useRef({ owner: catalogOwner, active });
  catalogScope.current = { owner: catalogOwner, active };
  const catalogRequest = useRef<{ controller: AbortController } | null>(null);
  const setProvider = (value: "browser" | "aitoearn") => formDraft.update(previous => ({ ...previous, provider: value }));
  const coverScope = `publish-${job.id}:${initialMetadata?.sourceKey || ""}`;
  const setSelected = useCallback((change: string[] | ((previous: string[]) => string[])) => {
    formDraft.update(previous => ({ ...previous, selected: typeof change === "function" ? change(previous.selected) : change }));
  }, [formDraft.update]);
  const setEdits = useCallback((change: Record<string, TargetEdit> | ((previous: Record<string, TargetEdit>) => Record<string, TargetEdit>)) => {
    formDraft.update(previous => ({ ...previous, edits: typeof change === "function" ? change(previous.edits) : change }));
  }, [formDraft.update]);
  const setTitle = (value: string) => formDraft.update(previous => ({ ...previous, title: value }));
  const setBody = (value: string) => formDraft.update(previous => ({ ...previous, body: value }));
  const [options, setOptions] = useState<Record<string, OptionState>>({});
  const scheduleLocal = localScheduleValue(formDraft.value.publishAt);
  const setScheduleLocal = (value: string) => {
    if (value && !Number.isFinite(new Date(value).getTime())) return;
    formDraft.update(previous => ({ ...previous, publishAt: value ? new Date(value).toISOString() : undefined, timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone }));
  };
  const [coverDataUrl, setCoverDataUrl] = useState(initialMetadata?.coverDataUrl || "");
  const [coverName, setCoverName] = useState(initialMetadata?.coverDataUrl ? "工作流封面" : "");
  const [coverError, setCoverError] = useScopedError();
  const [targetCovers, setTargetCovers] = useState<Record<string, CoverSelection>>({});
  const [restoringCovers, setRestoringCovers] = useState(!!formDraft.value.sharedCover || !!Object.keys(formDraft.value.targetCoverRefs || {}).length);
  const [restoreCoverError, setRestoreCoverError] = useScopedError();
  const coverRefsKey = JSON.stringify({ shared: formDraft.value.sharedCover, targets: formDraft.value.targetCoverRefs });
  useEffect(() => {
    let cancelled = false;
    const saved = formDraft.value;
    setRestoringCovers(true); setRestoreCoverError("");
    void Promise.all([saved.sharedCover ? readPublishCover(userId, coverScope, saved.sharedCover) : Promise.resolve(null),
      Promise.all(Object.entries(saved.targetCoverRefs || {}).map(async ([key, ref]) => [key, await readPublishCover(userId, coverScope, ref)] as const))]).then(([shared, targets]) => {
      if (cancelled) return;
      setCoverDataUrl(shared?.dataUrl ?? (saved.sharedCover === null ? "" : initialMetadata?.coverDataUrl || ""));
      setCoverName(shared?.name ?? (saved.sharedCover === null ? "" : initialMetadata?.coverDataUrl ? "工作流封面" : ""));
      setTargetCovers(Object.fromEntries(targets));
    }).catch(reason => { if (!cancelled) setRestoreCoverError(reason); }).finally(() => { if (!cancelled) setRestoringCovers(false); });
    return () => { cancelled = true; };
  }, [userId, coverScope, coverRefsKey]);
  const [targetCoverErrors, setTargetCoverErrors] = useState<Record<string, string>>({});
  const [readingCovers, setReadingCovers] = useState<string[]>([]);
  const coverReadVersion = useRef<Record<string, number>>({});
  const [draft, setDraft] = useState<{ batch: PublishBatch; fingerprint: string } | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [busy, setBusy] = useState<"draft" | "confirm" | "">("");
  const [error, setError] = useScopedError();
  const [conflicts, setConflicts] = useState<PublishConflict[]>([]);
  const request = useRef<{ fingerprint: string; id: string } | null>(null);
  const submitting = useRef(false);

  const loadCatalog = useCallback(async (refreshAccounts = false) => {
    if (!catalogScope.current.active || catalogScope.current.owner !== catalogOwner) return;
    catalogRequest.current?.controller.abort();
    const current = { controller: new AbortController() };
    catalogRequest.current = current;
    const signal = AbortSignal.any([current.controller.signal, AbortSignal.timeout(20000)]);
    const currentScope = () => catalogRequest.current === current && catalogScope.current.active && catalogScope.current.owner === catalogOwner;
    setCatalogLoading(true); setCatalogError("");
    try {
      const applyCatalog = (result: Catalog, complete: boolean) => {
      if (!Array.isArray(result.accounts) || !Array.isArray(result.platforms)) throw new Error("发布账号数据格式不完整，请稍后重试。");
      const platformId = ({ xiaohongshu: "xhs", wechat_channels: "wxSph" } as Record<string, string>)[allowedPlatform || ""] || allowedPlatform;
      const visible = platformId ? { ...result,
        accounts: result.accounts.filter(account => account.platform === platformId),
        platforms: result.platforms.filter(item => item.id === platformId) } : result;
      if (initialMetadata?.channels?.length) {
        const permitted = new Set(initialMetadata.channels.flatMap(c => [c, ({ xiaohongshu: "xhs", wechat_channels: "wxSph" } as Record<string, string>)[c] || c]));
        visible.accounts = visible.accounts.filter(account => permitted.has(account.platform));
        visible.platforms = visible.platforms.filter(platform => permitted.has(platform.id));
      }
      if (!currentScope()) return;
      setCatalog(visible);
      if (!complete) return;
      const supported = new Set(result.platforms.filter(platform => platform.video_supported).map(platform => platform.id));
      setSelected(previous => previous.filter(key => visible.accounts.some(account => accountKey(account.platform, account.id) === key && supported.has(account.platform))));
      setOptions({});
      setDraft(null);
      request.current = null;
      };
      if (provider === "aitoearn" && !refreshAccounts) {
        const saved = await api<Partial<Catalog> & { cached?: boolean }>("/publishing/catalog?cached_only=true", { signal });
        if (!currentScope()) return;
        if (saved.cached) applyCatalog(saved as Catalog, false);
        else setCatalog(null);
      }
      const result = await api<Catalog>(provider === "browser" ? "/publishing/browser/catalog" : "/publishing/catalog", { signal });
      if (!currentScope()) return;
      if (provider === "browser" && refreshAccounts) {
        const checks = await Promise.allSettled(result.accounts.map(account => api<PublishAccount>(
          `/publishing/browser/accounts/${encodeURIComponent(account.id)}/check`, { method: "POST", signal })));
        result.accounts = checks.map((check, index) => check.status === "fulfilled" ? check.value : {
          ...result.accounts[index], selectable: false, reason: "暂时无法核验登录，请重试授权或刷新", status: "unknown",
        });
      }
      applyCatalog(result, true);
    } catch (reason) {
      if (currentScope()) {
        if (reason instanceof ApiError && (isAuthenticationError(reason) || reason.code === "connection_changed" || reason.code === "session_changed")) {
          setCatalog(null); setOptions({}); setDraft(null);
        }
        reportError(reason, onAuthError, setCatalogError);
      }
    }
    finally { if (currentScope()) setCatalogLoading(false); }
  }, [onAuthError, setSelected, setCatalog, catalogOwner, allowedPlatform, provider, initialMetadata?.channels?.join(",")]);
  useEffect(() => {
    if (active) void loadCatalog();
    return () => { catalogRequest.current?.controller.abort(); catalogRequest.current = null; };
  }, [active, loadCatalog]);

  const loadOptions = useCallback(async (account: PublishAccount) => {
    const key = accountKey(account.platform, account.id);
    const owner = catalogOwner;
    const currentScope = () => catalogScope.current.active && catalogScope.current.owner === owner;
    setOptions(previous => ({ ...previous, [key]: { status: "loading", fields: [] } }));
    try {
      const official = account.id.startsWith("browser:") && ["douyin", "wxSph", "xhs", "kuaishou"].includes(account.platform);
      const result = await api<{ fields: OptionField[] }>(`/publishing/options?platform=${encodeURIComponent(account.platform)}&account_id=${encodeURIComponent(account.id)}${official ? "&mode=official_page" : ""}`);
      if (!currentScope()) return;
      if (!Array.isArray(result.fields)) throw new Error("平台发布选项格式不完整，请刷新后重试。");
      setOptions(previous => ({ ...previous, [key]: { status: "loaded", fields: result.fields.filter(field => field.name !== "publish_method") } }));
    } catch (reason) {
      if (!currentScope()) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      setOptions(previous => ({ ...previous, [key]: { status: "error", fields: [], error: errorMessage(reason), code: reason instanceof ApiError ? reason.code : undefined } }));
    }
  }, [onAuthError, catalogOwner]);
  useEffect(() => accountReconnect.onRecovered(session => {
    if (session.status !== "authenticated" || String(session.user?.id) !== String(userId)) return;
    // Only retry failed reads. Existing manuscript, selections and submissions stay intact.
    setOptions(previous => Object.fromEntries(Object.entries(previous).filter(([, state]) =>
      state.status !== "error" || !["control_unavailable", "service_unavailable"].includes(state.code || ""))));
  }), [userId]);
  useEffect(() => {
    const returned = () => setOptions(previous => Object.fromEntries(Object.entries(previous).filter(([, state]) =>
      state.status !== "error" || state.code !== "browser_account_in_use")));
    window.addEventListener('superip-platform-returned', returned);
    return () => window.removeEventListener('superip-platform-returned', returned);
  }, [catalogOwner]);
  useEffect(() => {
    if (!active || !catalog) return;
    for (const account of catalog.accounts) {
      const key = accountKey(account.platform, account.id);
      if (selected.includes(key) && !options[key]) void loadOptions(account);
    }
  }, [active, catalog, selected, options, loadOptions]);

  const changeEdit = (key: string, change: Partial<TargetEdit>) => {
    setEdits(previous => ({ ...previous, [key]: { ...(previous[key] ?? { override: false, title, body, option: {} }), ...change } }));
  };
  const selectedAccounts = useMemo(() => catalog?.accounts.filter(account => selected.includes(accountKey(account.platform, account.id))) || [], [catalog, selected]);
  const platformById = useMemo(() => new Map(catalog?.platforms.map(platform => [platform.id, platform]) || []), [catalog]);
  const effectiveContents = useMemo(() => new Map(selectedAccounts.map(account => {
    const key = accountKey(account.platform, account.id);
    const content = resolvePublishContent({ platform: account.platform, title, body, edit: edits[key], metadata: initialMetadata });
    content.option = biliOptions(account.platform, account.id, content.option, content.body);
    const limits = platformById.get(account.platform)?.content_limits;
    return [key, limits?.title_field === false || limits?.title_max === 0 ? { ...content, title: "" } : content];
  })), [selectedAccounts, title, body, edits, initialMetadata, platformById]);
  const sharedAccounts = selectedAccounts.filter(account => effectiveContents.get(accountKey(account.platform, account.id))?.source === "shared");
  const commonTitleMax = Math.min(500, ...sharedAccounts.filter(account => platformById.get(account.platform)?.content_limits?.title_field !== false).map(account => platformById.get(account.platform)?.content_limits?.title_max || 500));
  const commonBodyMax = Math.min(20000, ...sharedAccounts.map(account => (platformById.get(account.platform)?.content_limits?.body_max || 20000) * (platformById.get(account.platform)?.content_limits?.body_length_unit === "wechat-weighted" ? 2 : 1)));
  const weightedSharedBody = sharedAccounts.length>0&&sharedAccounts.every(account=>platformById.get(account.platform)?.content_limits?.body_length_unit==="wechat-weighted");
  const commonBodyCount = bodyLength(body,weightedSharedBody?{body_length_unit:"wechat-weighted"}:undefined);
  const commonBodyDisplayMax = weightedSharedBody?commonBodyMax/2:commonBodyMax;
  const editingAccountKey = selected.includes(activeAccountKey) ? activeAccountKey : selectedAccounts[0] ? accountKey(selectedAccounts[0].platform, selectedAccounts[0].id) : "";
  const payloadWithoutId = useMemo(() => ({
    ...(workflowRunId ? { workflow_run_id: workflowRunId } : {}),
    media_job_id: job.id, title: title.trim(), body: body.trim(), ...(coverDataUrl ? { cover_data_url: coverDataUrl } : {}),
    ...(scheduleLocal && Number.isFinite(new Date(scheduleLocal).getTime()) ? { publish_at: new Date(scheduleLocal).toISOString() } : {}),
    targets: selectedAccounts.map(account => {
      const key = accountKey(account.platform, account.id);
      const content = effectiveContents.get(key)!;
      const cover = resolvePublishCover({ platform: account.platform, individualCover: targetCovers[key]?.dataUrl, sharedCover: coverDataUrl, metadata: initialMetadata });
      return { platform: account.platform, account_id: account.id, title: content.title, body: content.body,
        option: account.id.startsWith("browser:") && (["xhs","kuaishou"].includes(account.platform) || ["douyin","wxSph"].includes(account.platform) && content.option.creation_statement !== "none") ? { ...content.option, publish_method: "official_page" } : content.option,
        ...(cover.url ? { cover_data_url: cover.url } : {}) };
    }),
  }), [job.id, title, body, coverDataUrl, scheduleLocal, selectedAccounts, effectiveContents, targetCovers, initialMetadata, workflowRunId]);
  const fingerprint = useMemo(() => JSON.stringify(payloadWithoutId), [payloadWithoutId]);
  useEffect(() => { setConflicts([]); }, [fingerprint]);
  const prepared = draft?.fingerprint === fingerprint ? draft.batch : null;
  const validationIssues = useMemo(() => {
    const issues: PublishIssue[] = [];
    const add = (message: string, targetKey?: string, focus?: PublishIssue["focus"], pending = false) => issues.push({ message, targetKey, focus, pending });
    if (!selectedAccounts.length) add("请至少选择一个具体平台账号。", undefined, "accounts");
    if (selectedAccounts.length > 20) add("单次最多发布到 20 个账号，请取消部分选择。", undefined, "accounts");
    if (!title.trim()) add("请填写标题。", undefined, "title");
    if (scheduleLocal) {
      const timestamp = new Date(scheduleLocal).getTime();
      if (!Number.isFinite(timestamp) || timestamp < Date.now() + 60000) add("定时提交至少需要提前一分钟，请重新选择时间。", undefined, "schedule");
      else if (timestamp > Date.now() + 30 * 86400000) add("定时提交最多提前30天，请重新选择时间。", undefined, "schedule");
    }
    if (readingCovers.length) add("正在读取所选封面，请稍候再检查。", undefined, undefined, true);
    if (restoringCovers) add("正在读取已保存的封面，请稍候。", undefined, undefined, true);
    if (restoreCoverError) add(restoreCoverError, undefined, "cover");
    if (coverError) add(`统一封面：${coverError}`, undefined, "cover");
    for (const account of selectedAccounts) {
      const key = accountKey(account.platform, account.id);
      const label = `${platformById.get(account.platform)?.name || account.platform} · ${account.nickname || account.id}`;
      const limits = platformById.get(account.platform)?.content_limits;
      const content = effectiveContents.get(key)!;
      const hasTitle = limits?.title_field !== false && limits?.title_max !== 0;
      if (account.platform === "bilibili" && account.id.startsWith("browser:") && biliTagIssue(content.option)) add(`${label}：${biliTagIssue(content.option)}`, key);
      if (!account.selectable) add(`${label}：${account.reason || "账号暂不可选择，请刷新或重新授权。"}`, key);
      if (hasTitle && !content.title.trim()) add(`${label}：请填写发布标题。`, key, content.source === "shared" ? "title" : undefined);
      if (hasTitle && limits?.title_max !== undefined && content.title.length > limits.title_max) add(`${label}：标题最多${limits.title_max}字，当前${content.title.length}字。`, key, content.source === "shared" ? "title" : undefined);
      if (limits?.body_max !== undefined && bodyLength(content.body, limits) > limits.body_max) add(`${label}：正文最多${limits.body_max}字，当前${bodyLength(content.body, limits)}字。`, key, content.source === "shared" ? "body" : undefined);
      if (targetCoverErrors[key]) add(`${label}封面：${targetCoverErrors[key]}`, key);
      const state = options[key];
      if (!state || state.status === "loading") { add(`${label}：正在读取发布选项。`, key, undefined, true); continue; }
      if (state.status === "error") { add(`${label}：发布选项读取失败。`, key); continue; }
      for (const field of state.fields) {
        if (field.required && !(["list", "tree", "text", "number", "boolean"] as string[]).includes(field.value_type)) { add(`${label}：必填项“${field.label}”暂不支持填写。`, key); continue; }
        if (field.required && (field.value_type === "list" || field.value_type === "tree") && !field.choices?.length) { add(`${label}：必填项“${field.label}”没有可选值。`, key); continue; }
        const value = content.option[field.name];
        if (field.required && (value === undefined || value === null || value === "")) add(`${label}：请选择或填写“${field.label}”。`, key);
        else if (value !== undefined && (field.value_type === "list" || field.value_type === "tree") && field.choices?.length && !selectableChoice(field.choices, value)) add(`${label}：“${field.label}”的选项已失效，请重新选择。`, key);
        else if (typeof value === "string" && value.length > 0 && field.value_type === "text") {
          if (field.pattern && !new RegExp(field.pattern,"u").test(value)) add(`${label}：“${field.label}”包含平台不支持的字符，请调整。`, key);
          if (field.min_length !== undefined && value.length < field.min_length) add(`${label}：“${field.label}”至少需要${field.min_length}字，当前${value.length}字。`, key);
          if (field.max_length !== undefined && value.length > field.max_length) add(`${label}：“${field.label}”最多${field.max_length}字，当前${value.length}字，请缩短后再提交。`, key);
        }
      }
    }
    return issues;
  }, [selectedAccounts, title, scheduleLocal, platformById, effectiveContents, options, readingCovers, coverError, targetCoverErrors, restoringCovers, restoreCoverError]);
  const localIssues = validationIssues.map(issue => issue.message);
  const actionIssueCount = validationIssues.filter(issue => !issue.pending).length;
  const goToIssue = (issue: PublishIssue) => {
    if (issue.targetKey) setActiveAccountKey(issue.targetKey);
    if (issue.focus === "accounts") setAccountsExpanded(true);
    requestAnimationFrame(() => {
      const container = editorRef.current;
      const field = issue.focus === "title" ? container?.querySelector<HTMLElement>('[aria-label="标题"]')
        : issue.focus === "body" ? container?.querySelector<HTMLElement>('[aria-label="简介"]')
        : issue.focus === "accounts" ? container?.querySelector<HTMLElement>('.publish-account-picker input')
        : issue.focus === "cover" ? container?.querySelector<HTMLElement>('.publish-source .publish-cover')
        : issue.focus === "schedule" ? container?.querySelector<HTMLElement>('input[type="datetime-local"]')
        : container?.querySelector<HTMLElement>('.publish-target-edit:not([hidden])');
      field?.scrollIntoView({ behavior: "smooth", block: "center" }); field?.focus({ preventScroll: true });
    });
  };

  const chooseCover = async (file?: File) => {
    if (!file) return;
    const version = (coverReadVersion.current.shared || 0) + 1;
    coverReadVersion.current.shared = version;
    setReadingCovers(previous => previous.includes("shared") ? previous : [...previous, "shared"]);
    setCoverError("");
    try { const cover = await readCoverFile(file); const reference = await savePublishCover(userId, coverScope, cover); if (coverReadVersion.current.shared === version && formDraft.update(previous => ({ ...previous, sharedCover: reference }))) { setCoverDataUrl(cover.dataUrl); setCoverName(cover.name); } }
    catch (reason) { if (coverReadVersion.current.shared === version) setCoverError(reason); }
    finally { if (coverReadVersion.current.shared === version) setReadingCovers(previous => previous.filter(key => key !== "shared")); }
  };
  const chooseTargetCover = async (key: string, file?: File) => {
    if (!file) return;
    const version = (coverReadVersion.current[key] || 0) + 1;
    coverReadVersion.current[key] = version;
    setReadingCovers(previous => previous.includes(key) ? previous : [...previous, key]);
    setTargetCoverErrors(previous => ({ ...previous, [key]: "" }));
    try {
      const cover = await readCoverFile(file);
      const reference = await savePublishCover(userId, coverScope, cover);
      if (coverReadVersion.current[key] === version && formDraft.update(previous => ({ ...previous, targetCoverRefs: { ...previous.targetCoverRefs, [key]: reference } }))) setTargetCovers(previous => ({ ...previous, [key]: cover }));
    } catch (reason) { if (coverReadVersion.current[key] === version) setTargetCoverErrors(previous => ({ ...previous, [key]: errorMessage(reason) })); }
    finally { if (coverReadVersion.current[key] === version) setReadingCovers(previous => previous.filter(item => item !== key)); }
  };
  const clearCover = () => {
    if (!formDraft.update(previous => ({ ...previous, sharedCover: null }))) return;
    coverReadVersion.current.shared = (coverReadVersion.current.shared || 0) + 1;
    setReadingCovers(previous => previous.filter(key => key !== "shared"));
    setCoverDataUrl(""); setCoverName(""); setCoverError("");
  };
  const clearTargetCover = (key: string) => {
    if (!formDraft.update(previous => { const refs = { ...previous.targetCoverRefs }; delete refs[key]; return { ...previous, targetCoverRefs: refs }; })) return;
    coverReadVersion.current[key] = (coverReadVersion.current[key] || 0) + 1;
    setReadingCovers(previous => previous.filter(item => item !== key));
    setTargetCovers(previous => { const next = { ...previous }; delete next[key]; return next; });
    setTargetCoverErrors(previous => ({ ...previous, [key]: "" }));
  };

  const createDraft = async () => {
    if (submitting.current || localIssues.length || catalogLoading || !catalog?.configured) return;
    submitting.current = true; setBusy("draft"); setError("");
    try {
      const id = request.current?.fingerprint === fingerprint ? request.current.id : crypto.randomUUID();
      request.current = { fingerprint, id };
      const payload: DraftPayload = { request_id: id, ...payloadWithoutId };
      const result = await api<{ batch: PublishBatch }>("/publishing/batches", {
        method: "POST", body: JSON.stringify(payload), signal: AbortSignal.timeout(660000),
      });
      if (!result.batch?.id || !Array.isArray(result.batch.targets)) throw new Error("发布检查结果不完整，请重试。");
      setDraft({ batch: result.batch, fingerprint });
      if (!hasBlockingCheck(result.batch.checks)) setConfirmOpen(true);
    } catch (reason) { reportError(reason, onAuthError, setError); }
    finally { submitting.current = false; setBusy(""); }
  };
  const confirmDraft = async () => {
    if (submitting.current || !prepared) return;
    submitting.current = true; setBusy("confirm"); setError(""); setConflicts([]);
    try {
      const result = await api<{ batch: PublishBatch }>(`/publishing/batches/${encodeURIComponent(prepared.id)}/confirm`, {
        method: "POST", body: JSON.stringify({ expected_version: prepared.version, snapshot_hash: prepared.snapshot_hash, confirm: true }),
        signal: AbortSignal.timeout(660000),
      });
      if (!result.batch?.id) throw new Error("发布任务响应不完整，请到发布记录核对。");
      formDraft.discard("发布已提交，准备表单已清空。");
      setConfirmOpen(false); onSubmitted(result.batch.id);
    } catch (reason) { setConflicts(conflictsFromError(reason)); reportError(reason, onAuthError, setError); }
    finally { submitting.current = false; setBusy(""); }
  };

  const workflow = Boolean(initialMetadata);
  const titleLimits = sharedAccounts.filter(account => platformById.get(account.platform)?.content_limits?.title_field !== false)
    .map(account => ({ name: platformById.get(account.platform)?.name || platformNames[account.platform] || account.platform, max: platformById.get(account.platform)?.content_limits?.title_max })).filter(item => item.max !== undefined && item.max !== 0);
  const titleRequirements = [...new Set(titleLimits.map(item => `${item.name}标题最多 ${item.max} 字`))].join("；");
  const contentFields = <div className="publish-fields"><label>标题<input type="text" aria-label="标题" value={title} onChange={event => setTitle(event.target.value)} maxLength={commonTitleMax} aria-invalid={title.length > commonTitleMax || undefined} aria-describedby="publish-title-requirements" placeholder="填写发布标题" /><small id="publish-title-requirements" className={title.length > commonTitleMax ? "publish-field-error" : "publish-muted"} role="status">{titleRequirements && `${titleRequirements}。`}当前 {title.length}/{commonTitleMax} 字{title.length > commonTitleMax ? "，请缩短统一标题或为对应账号单独设置。" : ""}</small></label><label>简介<textarea aria-label="简介" value={body} onChange={event => setBody(event.target.value)} rows={7} maxLength={commonBodyMax} placeholder="填写视频说明、话题等内容" /><small className="publish-muted">{commonBodyCount}/{commonBodyDisplayMax}字</small></label></div>;
  return <section ref={editorRef} className={`publish-studio publish-simple publish-composer${workflow ? " publish-workflow" : ""}`} aria-label="发布视频">
    <div className="publish-heading"><div>{!workflow && <button type="button" className="text-button" onClick={onBack}>← 选择其他视频</button>}<h2>发布视频</h2></div><span className="publish-selection-total">已选 <strong>{selectedAccounts.length}</strong> 个账号</span></div>
    {["error", "conflict"].includes(formDraft.status.state) && <p className={`publish-local-save is-${formDraft.status.state}`} role="alert">{formDraft.status.message}</p>}
    <div className="publish-layout">
      <section className="publish-source panel"><h3>统一发布内容</h3>
        <div className="publish-media-strip"><div className="publish-video-preview"><MediaPreview controls preload="metadata" src={`/api/media/jobs/${encodeURIComponent(job.id)}/file`} /></div><div className="publish-media-meta"><strong>{job.title || "待发布视频"}</strong><FileActions fileUrl={`/api/media/jobs/${encodeURIComponent(job.id)}/file`} />
          <div className="publish-cover" tabIndex={-1}><h4>统一封面 <small>可选</small></h4>{coverDataUrl ? <img src={coverDataUrl} alt="选中的统一发布封面" /> : prepared ? <img src={validMediaUrl(prepared.cover_url) || `/api/publishing/batches/${encodeURIComponent(prepared.id)}/cover`} alt="从成片提取的统一发布封面" /> : <p>未选封面时使用视频画面。</p>}
            <label className="secondary publish-file-button">更换封面<input type="file" accept="image/jpeg,image/png" onChange={event => { void chooseCover(event.target.files?.[0]); event.currentTarget.value = ""; }} /></label>{(coverName || coverError || readingCovers.includes("shared")) && <small>{coverName}{coverName && " · "}<button type="button" className="text-button" onClick={clearCover}>使用成片画面</button></small>}{readingCovers.includes("shared") && <p role="status">正在读取统一封面…</p>}{coverError && <p className="publish-field-error" role="alert">{coverError}</p>}
          </div></div></div>
        <div className="publish-source-content">{contentFields}</div>
      </section>
      <div className="publish-form">
        <section className="panel publish-panel publish-account-section"><div className="publish-section-heading"><h3>发布账号 <small>{selectedAccounts.length}/20</small></h3><div><button type="button" className="text-button" disabled={catalogLoading} onClick={() => void loadCatalog(true)}>刷新账号</button><button type="button" className="text-button" aria-expanded={accountsExpanded} onClick={() => setAccountsExpanded(previous => !previous)}>{accountsExpanded ? "收起选择" : "调整账号"}</button></div></div>
          {catalogError && <div className="alert error" role="alert">{catalogError}<button type="button" className="text-button" onClick={() => void loadCatalog()}>重试</button></div>}
          {!catalogLoading && catalog && !catalog.configured && <div className="publish-empty"><p>{provider === "browser" ? catalog.runtime?.message || "本机发布浏览器尚未就绪" : "尚未连接 AiToEarn 发布平台。"}</p>{AITOEARN_UI_ENABLED && provider === "aitoearn" && <button type="button" className="secondary" onClick={onSettings}>去设置发布平台</button>}</div>}
          <div className="publish-account-selection" hidden={!accountsExpanded}><PublishAccountPicker accounts={catalog?.accounts || []} platforms={catalog?.platforms || []} selected={selected} onSelectionChange={setSelected} loading={catalogLoading} />
            {provider === "browser" && catalog?.accounts.filter(account => !account.selectable && platformById.get(account.platform)?.video_supported).map(account => <div className="publish-account-repair" key={account.id}><strong>{platformById.get(account.platform)?.name || account.platform} · {account.nickname || account.id}</strong><PublishAccountRecovery target={{ platform: account.platform, account_id: account.id, account_name: account.nickname || account.id, error: { code: "account_unavailable" } }} onChanged={() => void loadCatalog()} onError={reason => reportError(reason, onAuthError, setCatalogError)} /></div>)}
            {provider === "browser" && catalog?.configured && <PublishAccountLogin platforms={catalog.platforms.filter(item => item.authorization_supported ?? item.video_supported)} onConnected={() => void loadCatalog()} onAuthError={onAuthError} />}
            {selectedAccounts.length > 0 && <button type="button" className="secondary publish-finish-selection" onClick={() => setAccountsExpanded(false)}>完成选择 · {selectedAccounts.length} 个账号</button>}
          </div>
          {!accountsExpanded && <div className="publish-selected-summary">{selectedAccounts.length ? [...new Set(selectedAccounts.map(account => account.platform))].map(platform => <span key={platform}>{platformById.get(platform)?.name || platform} · {selectedAccounts.filter(account => account.platform === platform).length}</span>) : <button type="button" className="text-button" onClick={() => setAccountsExpanded(true)}>选择发布账号</button>}</div>}
          <details className="publish-more"><summary>连接与账号设置</summary>{provider === "browser" && <PublishConnectionUpdates />}{AITOEARN_UI_ENABLED && <label>发布通道 <select aria-label="发布通道" value={provider} disabled={Boolean(busy) || catalogLoading} onChange={event => { setSelected([]); setDraft(null); setAccountsExpanded(true); setProvider(event.target.value as "browser" | "aitoearn"); }}><option value="browser">本机直接发布</option><option value="aitoearn">AiToEarn API（兼容已有账号）</option></select></label>}</details>
        </section>
        {selectedAccounts.length > 0 && <section className="panel publish-settings publish-account-editor" aria-label="账号设置">
          <div className="publish-section-heading"><h3>各账号发布内容</h3></div>
          <div className="publish-account-tabs" role="tablist" aria-label="切换发布账号">{selectedAccounts.map(account => {
            const key = accountKey(account.platform, account.id), issueCount = validationIssues.filter(issue => issue.targetKey === key && !issue.pending).length;
            return <button type="button" role="tab" id={`publish-tab-${encodeURIComponent(key)}`} aria-controls={`publish-editor-${encodeURIComponent(key)}`} aria-selected={editingAccountKey === key} tabIndex={editingAccountKey === key ? 0 : -1} key={key} onClick={() => setActiveAccountKey(key)} onKeyDown={event => {
              if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
              event.preventDefault();
              const index = selectedAccounts.findIndex(item => accountKey(item.platform, item.id) === key);
              const next = event.key === "Home" ? 0 : event.key === "End" ? selectedAccounts.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + selectedAccounts.length) % selectedAccounts.length;
              const item = selectedAccounts[next], nextKey = accountKey(item.platform, item.id);
              setActiveAccountKey(nextKey); requestAnimationFrame(() => document.getElementById(`publish-tab-${encodeURIComponent(nextKey)}`)?.focus());
            }}><strong>{platformById.get(account.platform)?.name || account.platform}</strong><span>{account.nickname || account.id}</span>{issueCount > 0 && <em aria-label={`${issueCount}项待调整`}>{issueCount}</em>}</button>;
          })}</div>
          {selectedAccounts.map(account => {
            const key = accountKey(account.platform, account.id), edit = edits[key], state = options[key], effective = effectiveContents.get(key)!;
            const limits = platformById.get(account.platform)?.content_limits;
            const omitsTitle = limits?.title_max === 0 || limits?.title_field === false;
            const inherited = resolvePublishContent({ platform: account.platform, title, body, metadata: initialMetadata });
            const individualCover = targetCovers[key];
            const frozenTarget = prepared?.targets.find(target => accountKey(target.platform, target.account_id) === key);
            const cover = resolvePublishCover({ platform: account.platform, individualCover: individualCover?.dataUrl, sharedCover: coverDataUrl, metadata: initialMetadata, fallback: frozenTarget && prepared ? frozenTargetCoverUrl(prepared.id, frozenTarget) : "" });
            const restoredCover = resolvePublishCover({ platform: account.platform, sharedCover: coverDataUrl, metadata: initialMetadata });
            const renderFields = (fields: OptionField[]) => <div className="publish-option-fields">{fields.map(field => { const fieldId = `publish-option-${encodeURIComponent(key)}-${encodeURIComponent(field.name)}`; return <label key={field.name} htmlFor={fieldId}>{field.label}{field.required && <em>必填</em>}<OptionInput id={fieldId} field={field} value={effective.option[field.name]} onChange={value => { const option = { ...(edit?.option || {}) }; if (value === undefined) delete option[field.name]; else option[field.name] = value; changeEdit(key, { option }); }} /></label>; })}</div>;
            return <div key={key} id={`publish-editor-${encodeURIComponent(key)}`} role="tabpanel" aria-labelledby={`publish-tab-${encodeURIComponent(key)}`} tabIndex={-1} hidden={editingAccountKey !== key} className="publish-target-edit">
              {state?.status === "loading" && <p role="status">正在读取发布设置…</p>}
              {state?.status === "error" && <p className="publish-field-error" role="alert">{state.error} <button type="button" className="text-button" onClick={() => void loadOptions(account)}>重新读取</button></p>}
              {account.id.startsWith('browser:') && <PublishAccountRecovery allowReauthorize target={{platform:account.platform,account_id:account.id,account_name:account.nickname||account.id,error:{code:state?.code}}} onChanged={()=>void loadCatalog()} onError={reason=>reportError(reason,onAuthError,setCatalogError)}/>}
              <label className="publish-content-source">文案来源<select aria-label="文案来源" value={effective.source} onChange={event => {
                if (event.target.value === "account") changeEdit(key, { override: true, customized: true, title: edit?.customized ? edit.title : effective.title, body: edit?.customized ? edit.body : effective.body });
                else changeEdit(key, { override: false, contentSource: event.target.value as "shared" | "channel", customized: Boolean(edit?.customized || edit?.override) });
              }}><option value="shared">使用统一文案</option>{inherited.source === "channel" && <option value="channel">沿用渠道文案</option>}<option value="account">单独编辑此账号</option></select></label>
              {edit?.override ? <div className="publish-fields">{!omitsTitle && <label>该账号标题<input type="text" aria-label="该账号标题" value={edit.title} onChange={event => changeEdit(key, { title: event.target.value })} maxLength={limits?.title_max || 500} /><small className={effective.title.length > (limits?.title_max || 500) ? "publish-field-error" : "publish-muted"}>{effective.title.length}/{limits?.title_max || 500}字</small></label>}<label>该账号正文<textarea aria-label="该账号正文" value={edit.body} onChange={event => changeEdit(key, { body: event.target.value })} rows={4} maxLength={(limits?.body_max || 20000) * (limits?.body_length_unit === "wechat-weighted" ? 2 : 1)} /><small className="publish-muted">{bodyLength(effective.body,limits)}/{limits?.body_max || 20000}字</small></label></div>
                : <div className="publish-effective-preview" aria-label="此账号实际发布文案">{!omitsTitle && <strong>{effective.title || "尚未填写标题"}</strong>}<p>{effective.body || "尚未填写简介"}</p><small>{!omitsTitle && `标题 ${effective.title.length}/${limits?.title_max || 500} 字 · `}正文 {bodyLength(effective.body,limits)}/{limits?.body_max || 20000} 字</small></div>}
              {state?.status === "loaded" && (account.id.startsWith("browser:") ? <PlatformPublishSettings platform={account.platform} onApplyTags={tags => changeEdit(key, {override:true, customized:true, title:effective.title, body:composeTopics(effective.body,tags)})} userId={userId} accountId={account.id} fields={state.fields} option={edit?.option || {}} bodies={[effective.body]} automaticOptions={[effective.option]} onChange={option => changeEdit(key, { option })} renderOption={(id, field, value, onChange) => <OptionInput id={id} field={field} value={value} onChange={onChange} />} /> : state.fields.some(field => field.required) && <div className="publish-required">{renderFields(state.fields.filter(field => field.required))}</div>)}
              <div className="publish-target-cover"><div className="publish-target-cover-copy"><strong>此账号封面</strong><small>{cover.source === "account" ? individualCover?.name || "单独封面" : cover.source === "channel" ? "沿用渠道封面" : cover.source === "shared" ? "沿用统一封面" : "使用视频画面"}</small></div>{cover.url ? <img src={cover.url} alt={`${account.nickname || account.id}当前选用的封面`} /> : <div className="publish-cover-placeholder" aria-label="使用视频画面"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><path d="m4 17 5-5 4 4 3-3 4 4"/><circle cx="16" cy="8" r="2"/></svg></div>}
                <div className="publish-target-cover-actions"><label className="secondary publish-file-button">为此账号选择封面<input type="file" accept="image/jpeg,image/png" onChange={event => { void chooseTargetCover(key, event.target.files?.[0]); event.currentTarget.value = ""; }} /></label>{(individualCover || targetCoverErrors[key] || readingCovers.includes(key)) && <button type="button" className="text-button" onClick={() => clearTargetCover(key)}>{restoredCover.source === "channel" ? "恢复渠道封面" : restoredCover.source === "video" ? "使用视频画面" : "恢复使用统一封面"}</button>}</div>
                {readingCovers.includes(key) && <p className="publish-cover-reading" role="status">正在读取此账号封面…</p>}{targetCoverErrors[key] && <p className="publish-field-error" role="alert">{targetCoverErrors[key]}</p>}
              </div>
              {(state?.fields.some(field => !field.required) || provider === "browser") && <details className="publish-more"><summary>更多发布选项</summary>{state?.status === "loaded" && !account.id.startsWith("browser:") && renderFields(state.fields.filter(field => !field.required))}{provider === "browser" && <PublishAccountGroup account={account} onSaved={group => setCatalog(previous => previous ? { ...previous, accounts: previous.accounts.map(item => item.id === account.id ? { ...item, group } : item) } : previous)} onError={reason => reportError(reason, onAuthError, setError)} />}</details>}
            </div>;
          })}
        </section>}
      </div>
    </div>
    <section className="publish-review publish-composer-footer" aria-label="发布操作">
      <div className="publish-submit-row"><LocalScheduleInput value={scheduleLocal} onChange={setScheduleLocal} /><div className="publish-actions"><span className="publish-muted">已选 {selectedAccounts.length} 个账号{actionIssueCount > 0 ? ` · 需调整 ${actionIssueCount} 项` : localIssues.length > 0 ? " · 正在读取设置…" : ""}</span><button type="button" className="primary" disabled={Boolean(busy) || localIssues.length > 0 || catalogLoading || !catalog?.configured} onClick={() => { if (prepared && !hasBlockingCheck(prepared.checks)) { setError(""); setConfirmOpen(true); } else void createDraft(); }}>{busy === "draft" ? "正在准备发布…" : "发布视频"}</button></div></div>
      {validationIssues.length > 0 && <details className={`publish-validation${actionIssueCount ? "" : " is-waiting"}`} open><summary>{actionIssueCount ? `发布前需要调整 ${actionIssueCount} 项` : "正在读取发布设置"}</summary><ul className="publish-local-issues">{validationIssues.map((issue, index) => <li key={index}>{!issue.pending && (issue.targetKey || issue.focus) ? <button type="button" onClick={() => goToIssue(issue)}><span>{issue.message}</span><b>去修改 ↗</b></button> : <span>{issue.message}</span>}</li>)}</ul></details>}
      {!!prepared?.checks?.length && <CheckList checks={prepared.checks} />}{error && <p className="alert error" role="alert">{error}</p>}
    </section>
    {confirmOpen && prepared && <ConfirmBatchDialog batch={prepared} busy={busy === "confirm"} error={error} conflicts={conflicts} onOpenRecord={id => { setConfirmOpen(false); onSubmitted(id); }} onClose={() => { if (!busy) { setConfirmOpen(false); setError(""); } }} onConfirm={() => void confirmDraft()} />}
  </section>;
}

function TargetReceipt({ batchId, version, snapshotHash, canReview, target, mediaReleased, onRetry, retrying, onChanged, onError }: { onChanged: () => void; onError: (error: unknown) => void; batchId: string; version: number; snapshotHash: string; canReview: boolean; target: PublishTarget; mediaReleased?: boolean; onRetry?: () => void; retrying?: boolean }) {
  const actionUrl = validExternalUrl(target.action_url);
  const workUrl = validExternalUrl(target.work_url);
  const moderationLabel = ({ rejected: "审核未通过", restricted: "展示受限", removed: "已移除" } as Record<string, string>)[target.moderation?.state || ""];
  const manualComplete = target.manual_record?.state === "confirmed_by_user";
  const statusLabel = moderationLabel || (manualComplete ? "用户确认已发布" : typeof target.error === "object" && target.error?.code === "user_confirmed_not_published" ? "已确认未发布" : target.status === "submitted" && !target.task_id ? "提交结果待确认" : targetLabels[target.status] || target.status);
  return <article className="publish-receipt" data-state={moderationLabel ? "failed" : target.status} data-publish-target-id={target.id} tabIndex={-1}><div className="publish-receipt-heading"><div><h4>{platformLabel(target)} · {target.account_name || target.account_id}</h4><span className={`publish-status is-${moderationLabel ? "failed" : target.status}`}>{statusLabel}</span></div></div>
    <div className="publish-receipt-cover">{mediaReleased ? <span>本机封面副本已清理</span> : <><img src={frozenTargetCoverUrl(batchId, target)} alt={`${target.account_name || target.account_id}最终发布封面`} loading="lazy" /><span>该账号最终封面</span></>}</div>
    <p><b>{target.platform === "wxSph" ? "短标题" : "标题"}</b>{target.platform === "wxSph" ? String(target.option.short_title ?? target.title ?? "（空）") : target.title || "（空）"}</p>
    {target.progress_message && typeof target.upload_progress === "number" && <progress className="publish-upload-progress" aria-label={`${target.account_name}视频上传进度`} max={100} value={target.upload_progress} />}
    {!manualComplete && (target.progress_message || target.message) && <p className="publish-muted" role="status">{target.progress_message || target.message}</p>}
    {target.status === "published" && (workUrl ? <a href={workUrl} target="_blank" rel="noreferrer">{moderationLabel ? "查看原作品 ↗" : "查看已发布作品 ↗"}</a> : <span className="publish-muted">{target.work_id ? `作品 ID：${target.work_id} · 可在官方记录核对` : "正在核对作品链接"}</span>)}
    <PublishModeration value={target.moderation} />
    {canReview && <PublishOfficialHandoff batchId={batchId} version={version} snapshotHash={snapshotHash} target={target} mediaReleased={mediaReleased} onChanged={onChanged} onError={onError} />}
    {target.status === "needs_user_action" && target.option.publish_method !== "official_page" && <div className="publish-action-required"><strong>请按平台要求完成最后一步</strong>{actionUrl ? <a href={actionUrl} target="_blank" rel="noreferrer">打开平台操作入口 ↗</a> : <p>操作入口暂未返回，请刷新核对。</p>}{target.action_expires_at && <small>入口有效期至 {formatTime(target.action_expires_at)}</small>}</div>}
    {targetError(target.error) && (manualComplete ? <details><summary>原记录提示</summary><p>{targetError(target.error)}</p></details> : <p className="publish-target-error" role="alert">{targetError(target.error)}</p>)}
    <PublishAccountRecovery target={target} onChanged={onChanged} onError={onError} />
    {!manualComplete && target.status === "failed" && !target.work_id && onRetry && <button type="button" className="secondary publish-retry" disabled={retrying} onClick={onRetry}>{retrying ? "正在核对并准备…" : "重新准备此账号"}</button>}
    {!manualComplete && target.status === "unknown" && <p className="publish-muted">结果尚不明确，请先在对应平台核对；核实之前禁止重复提交。</p>}
    {canReview && !manualComplete && <PublishPendingReview batchId={batchId} version={version} snapshotHash={snapshotHash} target={target} onChanged={onChanged} onError={onError} />}
    {(target.task_id || target.record_id) && <details className="publish-diagnostics"><summary>平台诊断信息</summary><small className="publish-receipt-ids">{target.task_id && `任务 ID ${target.task_id}`}{target.task_id && target.record_id && " · "}{target.record_id && `记录 ID ${target.record_id}`}</small></details>}
    <details className="publish-receipt-content"><summary>查看发布正文 · {target.body.length} 字</summary><p>{target.body || "（空）"}</p></details>
  </article>;
}

function BatchDetail({ batch, onError, onEditDraft, onRefresh, refreshing, onConfirmDraft, onDiscardDraft, discardingDraft, onReleaseMedia, releasingMedia, onRetry, retryingTarget }: { batch: PublishBatch; onError: (error: unknown) => void; onEditDraft: () => void; onRefresh: () => void; refreshing: boolean; onConfirmDraft: () => void; onDiscardDraft: () => void; discardingDraft: boolean; onReleaseMedia: () => void; releasingMedia: boolean; onRetry: (targetId: string) => void; retryingTarget: string }) {
  const previewUrl = `/api/publishing/batches/${encodeURIComponent(batch.id)}/video`;
  const coverUrl = validMediaUrl(batch.cover_url) || `/api/publishing/batches/${encodeURIComponent(batch.id)}/cover`;
  const counts = batch.display_counts || batch.targets.reduce<Partial<Record<TargetStatus, number>>>((current, target) => { current[target.status] = (current[target.status] || 0) + 1; return current; }, {});
  const canReleaseMedia = !batch.media_released && ["submitted", "failed", "cancelled"].includes(batch.status)
    && batch.targets.length > 0 && batch.targets.every(target => ["published", "failed", "cancelled"].includes(target.status));
  return <div className="publish-detail"><header><div><span className={`publish-status is-${batch.status}`}>{batchLabel(batch)}</span><h3>{batch.title || "未命名视频"}</h3><small>{formatTime(batch.created_at)}</small><details className="publish-diagnostics"><summary>发布诊断信息</summary><small>批次 ID {batch.id}{batch.flow_id && ` · Flow ID ${batch.flow_id}`}</small></details></div><button type="button" className="secondary" disabled={refreshing} onClick={onRefresh}>{refreshing ? "正在核对…" : "刷新核对"}</button></header>
    <div className="publish-summary">{batch.display_counts && <span>审核未通过或受限 <b>{(batch.display_counts.moderation_rejected || 0) + (batch.display_counts.moderation_restricted || 0) + (batch.display_counts.moderation_removed || 0)}</b></span>}<span>已发布 <b>{counts.published || 0}</b></span><span>需操作 <b>{counts.needs_user_action || 0}</b></span><span>失败 <b>{counts.failed || 0}</b></span><span>待提交 <b>{(counts.draft || 0) + (counts.queued || 0)}</b></span><span>处理中 <b>{(counts.submitted || 0) + (counts.processing || 0)}</b></span><span>待确认 <b>{counts.unknown || 0}</b></span></div>
    {batch.status === "unknown" && <p className="publish-unknown" role="alert">平台任务提交结果不明，已锁定自动重发。请到对应平台核对历史作品。</p>}
    {batch.status === "paused" && <p className="publish-unknown">未提交账号已暂停。核对后可继续，已提交账号不会重发。</p>}
    {batch.status === "paused_auth" && <p className="publish-unknown">登录或服务中断后，发布任务已暂停。请重新核对清单并明确确认，工作台才会继续未完成的外传和提交。</p>}
    {targetError(batch.error) && <p className="publish-unknown" role="alert">{targetError(batch.error)}</p>}
    {["draft", "paused_auth", "paused"].includes(batch.status) && <div className="publish-draft-actions"><p>{batch.status === "draft" ? "这份草稿保留了当时的成片与发布清单，尚未向第三方上传。" : "这份任务已暂停，恢复前需要再次确认。"}确认时会重新核验密钥和账号。</p><button type="button" className="primary" disabled={hasBlockingCheck(batch.checks) || !batch.targets.some(target => ["draft", "queued"].includes(target.status)) || discardingDraft} onClick={onConfirmDraft}>核对并确认提交</button>{batch.status === "draft" && <button type="button" className="secondary" disabled={discardingDraft} onClick={onEditDraft}>修改发布内容</button>}{batch.status === "draft" && <button type="button" className="secondary" disabled={discardingDraft} onClick={onDiscardDraft}>{discardingDraft ? "正在丢弃…" : "丢弃草稿并释放空间"}</button>}</div>}
    {!!batch.checks?.length && <CheckList checks={batch.checks} />}
    {batch.media_released ? <p className="publish-muted">本机发布视频与封面副本已清理；平台返回的发布结果和历史记录仍保留。</p> : <details className="publish-history-media" onToggle={event => { if (!event.currentTarget.open) event.currentTarget.querySelector("video")?.pause(); }}><summary>查看本次视频与统一封面</summary><div className="publish-detail-media"><MediaPreview controls preload="metadata" src={previewUrl} /><img src={coverUrl} alt="本次发布封面" /></div><FileActions fileUrl={previewUrl} /></details>}
    <div className="publish-receipts">{batch.targets.map(target => <TargetReceipt onChanged={onRefresh} onError={onError} key={target.id} batchId={batch.id} version={batch.version} snapshotHash={batch.snapshot_hash} canReview={batch.provider === "browser" && !["queued", "uploading", "creating_flow", "scheduled"].includes(batch.status)} target={target} mediaReleased={batch.media_released} retrying={retryingTarget === target.id} onRetry={!batch.media_released && (batch.status !== "unknown" || batch.provider === "browser") && !["queued", "uploading", "creating_flow", "scheduled"].includes(batch.status) ? () => onRetry(target.id) : undefined} />)}</div>
    {canReleaseMedia && <div className="publish-load-more"><button type="button" className="secondary" disabled={releasingMedia} onClick={onReleaseMedia}>{releasingMedia ? "正在清理…" : "清理本机发布副本，保留历史"}</button></div>}
    {batch.status === "submitted" && <p className="publish-muted">{batch.provider === "browser" ? "请查看各账号的发布结果。平台审核通过、作品状态确认后会显示“已发布”。" : "已提交到发布平台，尚未确认发布成功。请查看各账号的结果；部分平台还需在手机上继续操作。"}</p>}
  </div>;
}

function BatchCounts({ batch }: { batch: PublishBatch }) {
  const counts: Record<string, number | undefined> = batch.display_counts || batch.counts || batch.target_counts || batch.targets?.reduce<Partial<Record<TargetStatus, number>>>((current, target) => { current[target.status] = (current[target.status] || 0) + 1; return current; }, {}) || {};
  const labels = [["moderation_rejected", "审核未通过"], ["moderation_restricted", "展示受限"], ["moderation_removed", "已移除"], ["published", "已发布"], ["needs_user_action", "需操作"], ["failed", "失败"], ["queued", "待提交"], ["draft", "待确认"], ["submitted", "已提交"], ["processing", "处理中"], ["unknown", "待确认"]];
  return <span className="publish-counts">{labels.filter(([status]) => counts[status]).map(([status, label]) => <small key={status}>{label} {counts[status]}</small>)}</span>;
}

function PublishHistory({ active, userId, initialBatchId, onAuthError, initialTarget }: { active: boolean; userId: string; initialBatchId?: string; initialTarget?: import("./task-records").WorkflowLocation; onAuthError: (error: unknown) => void }) {
  const region = useRef<HTMLElement>(null);
  const focused = useRef("");
  const confirmDiscard = useConfirmDialog(active);
  const [items, setItems] = useState<PublishBatch[]>([]);
  const [total, setTotal] = useState(0);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [editingDraft, setEditingDraft] = useState(false);
  const [statusFilter, setStatusFilter] = useState("");
  const [searchText, setSearchText] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [platformFilter, setPlatformFilter] = useState("");
  const listRequest = useRef(0);
  const filterQuery = new URLSearchParams({ status: statusFilter, query: searchQuery, platform: platformFilter }).toString();
  useEffect(() => { const timer = window.setTimeout(() => setSearchQuery(searchText), 300); return () => window.clearTimeout(timer); }, [searchText]);
  const [selectedId, setSelectedId] = useState(initialBatchId || "");
  const appliedInitialBatch = useRef("");
  useEffect(() => {
    if (!initialBatchId || appliedInitialBatch.current === initialBatchId) return;
    appliedInitialBatch.current = initialBatchId;
    setStatusFilter(""); setSearchText(""); setSearchQuery(""); setPlatformFilter("");
    setSelectedId(initialBatchId);
  }, [initialBatchId]);
  const [detail, setDetail] = useState<PublishBatch | null>(null);
  useEffect(() => { focused.current = ""; }, [initialTarget]);
  useEffect(() => {
    if (!active || !detail || detail.id !== initialBatchId || !initialTarget || !region.current) return;
    const target = detail.targets.find(item => initialTarget.target_id ? item.id === initialTarget.target_id : item.account_id === initialTarget.account_id && item.platform === initialTarget.platform);
    if (!target || focused.current === `${detail.id}:${target.id}`) return;
    const node = Array.from(region.current.querySelectorAll<HTMLElement>("[data-publish-target-id]")).find(item => item.dataset.publishTargetId === target.id);
    if (node) { node.scrollIntoView({ block: "center" }); node.focus({ preventScroll: true }); focused.current = `${detail.id}:${target.id}`; }
  }, [active, detail, initialBatchId, initialTarget]);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useScopedError();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [confirmError, setConfirmError] = useScopedError();
  const [conflicts, setConflicts] = useState<PublishConflict[]>([]);
  const [retryingTarget, setRetryingTarget] = useState("");
  const [retryNotice, setRetryNotice] = useFeedbackNotice(active);
  const [discardingDraft, setDiscardingDraft] = useState(false);
  const [releasingMedia, setReleasingMedia] = useState(false);
  const requested = useRef("");
  const refreshInFlight = useRef(false);
  const confirmInFlight = useRef(false);
  const retryInFlight = useRef(false);
  const retryRequest = useRef<{ sourceId: string; targetId: string; id: string } | null>(null);

  const loadList = useCallback(async () => {
    const generation = ++listRequest.current;
    setLoading(true);
    try {
      const result = await api<{ items: PublishBatch[]; total?: number }>(`/publishing/batches?limit=50&offset=0&${filterQuery}`);
      if (generation !== listRequest.current) return;
      if (!Array.isArray(result.items)) throw new Error("发布记录格式不完整，请重试。");
      setItems(result.items);
      setTotal(typeof result.total === "number" ? result.total : result.items.length);
      setSelectedId(previous => (Boolean(previous) && !statusFilter && !searchQuery && !platformFilter && previous === initialBatchId) || result.items.some(item => item.id === previous) ? previous : (
        result.items.some(item => item.id === initialBatchId) ? initialBatchId || ""
          : result.items[0]?.id || ""));
      setError("");
    } catch (reason) { reportError(reason, onAuthError, setError); }
    finally { setLoading(false); }
  }, [initialBatchId, onAuthError, filterQuery]);
  const loadMore = async () => {
    if (loadingMore || loading || items.length >= total) return;
    const generation = listRequest.current;
    setLoadingMore(true);
    try {
      const result = await api<{ items: PublishBatch[]; total?: number }>(`/publishing/batches?limit=50&offset=${items.length}&${filterQuery}`);
      if (generation !== listRequest.current) return;
      if (!Array.isArray(result.items)) throw new Error("更多发布记录格式不完整，请重试。");
      setItems(previous => [...previous, ...result.items.filter(item => !previous.some(old => old.id === item.id))]);
      setTotal(typeof result.total === "number" ? result.total : total);
    } catch (reason) { reportError(reason, onAuthError, setError); }
    finally { setLoadingMore(false); }
  };
  const loadDetail = useCallback(async (id: string, showLoading = true) => {
    if (!id) return;
    requested.current = id;
    if (showLoading) setDetailLoading(true);
    try {
      const result = await api<{ batch: PublishBatch }>(`/publishing/batches/${encodeURIComponent(id)}`);
      if (!result.batch?.id) throw new Error("发布记录详情不完整，请重试。");
      if (requested.current === id) { setDetail(result.batch); setError(""); }
    } catch (reason) { if (requested.current === id) reportError(reason, onAuthError, setError); }
    finally { if (requested.current === id) setDetailLoading(false); }
  }, [onAuthError]);
  useEffect(() => { if (active) void loadList(); }, [active, loadList]);
  useEffect(() => { if (active && selectedId) { setDetail(null); void loadDetail(selectedId); } }, [active, selectedId, loadDetail]);
  useEffect(() => {
    if (!active || !selectedId || !detail || detail.id !== selectedId) return;
    const polling = ["scheduled", "queued", "uploading", "creating_flow", "submitted"].includes(detail.status) || detail.targets?.some(target => ["queued", "submitted", "processing", "needs_user_action"].includes(target.status));
    if (!polling) return;
    const timer = window.setInterval(() => void loadDetail(selectedId, false), 5000);
    return () => window.clearInterval(timer);
  }, [active, selectedId, detail?.id, detail?.status, detail?.targets, loadDetail]);

  const refresh = useCallback(async (silent = false) => {
    if (!selectedId || refreshInFlight.current) return;
    refreshInFlight.current = true;
    if (!silent) setRefreshing(true);
    try {
      const result = await api<{ batch: PublishBatch }>(`/publishing/batches/${encodeURIComponent(selectedId)}/refresh`, { method: "POST", signal: AbortSignal.timeout(180000) });
      if (result.batch?.id === selectedId) setDetail(result.batch);
      await loadList();
      if (!result.batch?.id) await loadDetail(selectedId, false);
    } catch (reason) { reportError(reason, onAuthError, setError); }
    finally { refreshInFlight.current = false; if (!silent) setRefreshing(false); }
  }, [selectedId, loadList, loadDetail, onAuthError]);
  useEffect(() => {
    if (!active || !detail || detail.id !== selectedId || detail.status !== "submitted") return;
    const timer = window.setInterval(() => void refresh(true), 30000);
    return () => window.clearInterval(timer);
  }, [active, detail?.id, detail?.status, selectedId, refresh]);

  const confirmDraft = async () => {
    if (!detail || !["draft", "paused_auth", "paused"].includes(detail.status) || confirmInFlight.current) return;
    confirmInFlight.current = true; setConfirmBusy(true); setConfirmError(""); setConflicts([]);
    try {
      const result = await api<{ batch: PublishBatch }>(`/publishing/batches/${encodeURIComponent(detail.id)}/confirm`, {
        method: "POST", body: JSON.stringify({ expected_version: detail.version, snapshot_hash: detail.snapshot_hash, confirm: true }),
        signal: AbortSignal.timeout(660000),
      });
      if (!result.batch?.id) throw new Error("发布任务响应不完整，请刷新记录核对。");
      setDetail(result.batch); setConfirmOpen(false); await loadList();
    } catch (reason) { setConflicts(conflictsFromError(reason)); reportError(reason, onAuthError, setConfirmError); }
    finally { confirmInFlight.current = false; setConfirmBusy(false); }
  };
  const retryTarget = async (targetId: string) => {
    if (!detail || (detail.status === "unknown" && detail.provider !== "browser") || retryInFlight.current) return;
    retryInFlight.current = true; setRetryingTarget(targetId); setRetryNotice(""); setError("");
    try {
      const id = retryRequest.current?.sourceId === detail.id && retryRequest.current.targetId === targetId
        ? retryRequest.current.id : crypto.randomUUID();
      retryRequest.current = { sourceId: detail.id, targetId, id };
      const result = await api<{ batch: PublishBatch }>(`/publishing/batches/${encodeURIComponent(detail.id)}/retry`, {
        method: "POST", body: JSON.stringify({ request_id: id, target_ids: [targetId] }), signal: AbortSignal.timeout(660000),
      });
      if (!result.batch?.id || result.batch.status !== "draft") throw new Error("新草稿响应不完整，请刷新发布记录核对。");
      setSelectedId(result.batch.id); setDetail(result.batch);
      setRetryNotice("已为这个账号创建新的发布草稿。请核对内容，再明确确认提交。");
      void loadList();
    } catch (reason) { reportError(reason, onAuthError, setError); }
    finally { retryInFlight.current = false; setRetryingTarget(""); }
  };

  const discardDraft = async () => {
    if (!detail || detail.status !== "draft" || discardingDraft) return;
    const id = detail.id;
    if (!await confirmDiscard({ title: "丢弃发布草稿？", message: "这会删除这份尚未提交的草稿和保存的视频副本，释放本机空间。", note: "原始作品不会删除；已提交的发布记录不会受影响。", cancelLabel: "保留草稿", confirmLabel: "丢弃草稿", tone: "danger" })) return;
    setDiscardingDraft(true); setError("");
    try {
      await api<{ removed: boolean }>(`/publishing/batches/${encodeURIComponent(id)}`, { method: "DELETE", body: JSON.stringify({ confirm: true }) });
      requested.current = "";
      setDetail(null);
      setItems(previous => previous.filter(item => item.id !== id));
      setSelectedId("");
      setConfirmOpen(false);
      await loadList();
    } catch (reason) { reportError(reason, onAuthError, setError); }
    finally { setDiscardingDraft(false); }
  };

  const releaseMedia = async () => {
    if (!detail || detail.media_released || releasingMedia) return;
    const id = detail.id;
    if (!await confirmDiscard({ title: "清理本机发布副本？", message: "保留这条发布历史和平台返回的结果，只清理本次发布保存的视频与封面副本。", note: "清理后此记录无法预览或重试；“我的作品”中的原视频不受影响。", cancelLabel: "保留副本", confirmLabel: "清理副本", tone: "danger" })) return;
    setReleasingMedia(true); setError("");
    try {
      await api<{ released: boolean }>(`/publishing/batches/${encodeURIComponent(id)}/release-media`, {
        method: "POST", body: JSON.stringify({ confirm: true }),
      });
      await loadDetail(id, false);
      await loadList();
    } catch (reason) { reportError(reason, onAuthError, setError); }
    finally { setReleasingMedia(false); }
  };

  return <section ref={region} className="publish-studio publish-history publish-history-refined" aria-labelledby="publish-history-title"><div className="publish-heading"><div><h2 id="publish-history-title">发布记录</h2></div><button type="button" className="text-button" disabled={loading} onClick={() => void loadList()}>刷新记录</button></div>
    {error && <p className="alert error" role="alert">{error}<button type="button" className="text-button" onClick={() => { void loadList(); if (selectedId) void loadDetail(selectedId); }}>重试</button></p>}
    {detail?.provider === "browser" && <PublishConnectionUpdates />}
    <div className="publish-history-filters">
      <button type="button" className="primary" onClick={() => setBulkOpen(true)}>新建批量发布</button>
      <label>状态<select value={statusFilter} onChange={event => setStatusFilter(event.target.value)}><option value="">全部状态</option>{Object.entries({ ...batchLabels, processing: "平台处理中", published: "已发布", needs_user_action: "需完成操作" }).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label>平台<select value={platformFilter} onChange={event => setPlatformFilter(event.target.value)}><option value="">全部平台</option><option value="douyin">抖音</option><option value="xhs">小红书</option><option value="wxSph">视频号</option><option value="bilibili">B站</option><option value="kuaishou">快手</option></select></label>
      <label>搜索<input type="search" placeholder="标题或账号昵称" maxLength={100} value={searchText} onChange={event => setSearchText(event.target.value)} /></label>
      <a className="secondary" href={`/api/publishing/records.csv?${filterQuery}`} download>导出筛选记录</a>
    </div>
    {detail && detail.id === selectedId && <PublishQueueControls batch={detail} onChanged={() => { void loadDetail(detail.id, false); void loadList(); }} onError={reason => reportError(reason, onAuthError, setError)} />}
    {retryNotice && <p className="publish-retry-notice" role="status">{retryNotice}</p>}
    {loading && !items.length ? <p role="status">正在读取发布记录…</p> : !items.length ? <div className="panel publish-empty"><h3>{statusFilter || searchQuery || platformFilter ? "没有符合条件的发布记录" : "还没有发布任务"}</h3><p>在“发布视频”中选择已完成的成片，即可准备发布。</p></div> : <div className="publish-history-layout"><nav className="publish-batches" aria-label="历史发布批次">{items.map(batch => <button type="button" key={batch.id} className={selectedId === batch.id ? "is-selected" : ""} aria-pressed={selectedId === batch.id} onClick={() => { setSelectedId(batch.id); setRetryNotice(""); setConfirmOpen(false); }}><strong>{batch.title || "未命名视频"}</strong><span className={`publish-status is-${batch.status}`}>{batchLabel(batch)}</span><BatchCounts batch={batch} /><small>{formatTime(batch.created_at)}</small></button>)}</nav><div className="panel publish-history-detail">{detailLoading && !detail ? <p role="status">正在读取任务详情…</p> : detail ? <BatchDetail batch={detail} onError={reason => reportError(reason, onAuthError, setError)} onEditDraft={() => setEditingDraft(true)} onRefresh={() => void refresh()} refreshing={refreshing} onConfirmDraft={() => { setConfirmError(""); setConfirmOpen(true); }} onDiscardDraft={() => void discardDraft()} discardingDraft={discardingDraft} onReleaseMedia={() => void releaseMedia()} releasingMedia={releasingMedia} onRetry={id => void retryTarget(id)} retryingTarget={retryingTarget} /> : <p>请选择一条发布记录。</p>}</div></div>}
    {items.length > 0 && items.length < total && <div className="publish-load-more"><button type="button" className="secondary" disabled={loadingMore} onClick={() => void loadMore()}>{loadingMore ? "正在加载…" : `加载更多（已显示 ${items.length}/${total}）`}</button></div>}
    {editingDraft && detail?.status === "draft" && <PublishDraftEditor key={detail.id} userId={userId} batch={detail} onClose={() => setEditingDraft(false)} onSaved={() => { void loadDetail(detail.id, false); void loadList(); }} onError={reason => reportError(reason, onAuthError, setError)} renderOption={(id, field, value, onChange) => <OptionInput id={id} field={field} value={value} onChange={onChange} />} />}
    {bulkOpen && <PublishBulkDialog key={userId} userId={userId} onClose={() => setBulkOpen(false)} onChanged={() => void loadList()} onError={reason => reportError(reason, onAuthError, setError)} renderOption={(id, field, value, onChange) => <OptionInput id={id} field={field} value={value} onChange={onChange} />} />}
    {confirmOpen && detail && ["draft", "paused_auth", "paused"].includes(detail.status) && <ConfirmBatchDialog batch={detail} busy={confirmBusy} error={confirmError} conflicts={conflicts} onOpenRecord={id => { setConfirmOpen(false); setSelectedId(id); setConflicts([]); }} closeLabel="暂不提交" onClose={() => { if (!confirmBusy) { setConfirmOpen(false); setConfirmError(""); setConflicts([]); } }} onConfirm={() => void confirmDraft()} />}
  </section>;
}

export function PublishBulkAction({ active, userId, onSubmitted, onAuthError }: {
  active: boolean; userId: string; onSubmitted: (id: string) => void; onAuthError: (error: unknown) => void;
}) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useScopedError();
  return <div><button type="button" className="primary" onClick={() => { setError(""); setOpen(true); }}>新建批量发布</button>
    {open && active && <PublishBulkDialog key={userId} userId={userId} onClose={() => setOpen(false)} onChanged={() => {}} onSubmitted={onSubmitted} onError={reason => reportError(reason, onAuthError, setError)}
      renderOption={(id, field, value, onChange) => <OptionInput id={id} field={field} value={value} onChange={onChange} />} />}
    {error && <p className="publish-field-error" role="alert">{error}</p>}
  </div>;
}

function PrepareWithSavedCopy(props: Parameters<typeof PreparePublish>[0]) {
  const loaded=useRef(false);
  const [saved,setSaved]=useState<{ready:boolean;metadata?:PublishInitialMetadata;error?:string}>(()=>({ready:Boolean(props.initialMetadata),metadata:props.initialMetadata}));
  useEffect(()=>{
    if(props.initialMetadata){setSaved({ready:true,metadata:props.initialMetadata});return;}
    if(!props.active||loaded.current)return;
    let active=true;
    void api<{metadata:PublishInitialMetadata|null}>(`/publishing/media/${encodeURIComponent(props.job.id)}/copy`).then(value=>{if(active){loaded.current=true;setSaved({ready:true,metadata:value.metadata||undefined});}})
      .catch(reason=>{if(active){loaded.current=true;setSaved({ready:true,error:"已有渠道文案暂未读取，可手动填写，原资料保留。"});if(reason instanceof ApiError&&isAuthenticationError(reason))props.onAuthError(reason);}});
    return()=>{active=false;};
  },[props.job.id,props.userId,props.initialMetadata,props.active]);
  if(!saved.ready)return <section className="panel publish-studio"><p role="status">正在读取这条成片已有的渠道文案…</p></section>;
  return <>{saved.error&&<p className="publish-muted" role="status">{saved.error}</p>}<PreparePublish {...props} initialMetadata={saved.metadata} /></>;
}

export default function PublishStudio({ active, userId, mode, job, initialBatchId, onBack, onSubmitted, onAuthError, onSettings, initialMetadata, allowedPlatform, initialTarget, workflowRunId }: {
  active: boolean; userId: string; mode: "prepare" | "history"; job?: MediaJob | null; initialBatchId?: string; initialTarget?: import("./task-records").WorkflowLocation;
  onBack: () => void; onSubmitted: (id: string) => void; onAuthError: (error: unknown) => void; onSettings: () => void;
  initialMetadata?: PublishInitialMetadata;
  allowedPlatform?: string;
  workflowRunId?: string;
}) {
  const [adopted,setAdopted]=useState('');
  const [legacy,setLegacy]=useState(false);
  useEffect(()=>{const receive=(event:Event)=>setAdopted((event as CustomEvent<string>).detail);window.addEventListener('superip-manual-open-plan',receive);return()=>window.removeEventListener('superip-manual-open-plan',receive);},[]);
  useEffect(()=>{setAdopted('');setLegacy(false);},[initialBatchId,userId]);
  const report=(reason:unknown)=>{if(reason instanceof ApiError&&isAuthenticationError(reason))onAuthError(reason);else notifyFailure(reason);};
  const planId=adopted||(initialBatchId?.startsWith('manual-')?initialBatchId:undefined);
  if(mode==='history'&&!planId&&(legacy||initialBatchId))return <><button type="button" className="text-button" onClick={()=>{setLegacy(false);onSubmitted('');}}>← 返回人工发布清单</button><p className="manual-muted">旧版记录仅用于核对。本版本不会自动发送旧队列或定时任务；请先暂停或取消原计划，再转入人工清单。</p><PublishHistory initialTarget={initialTarget} active={active} userId={userId} initialBatchId={initialBatchId} onAuthError={onAuthError}/></>;
  return <>{mode==='history'&&planId&&<button type="button" className="text-button" onClick={()=>{setAdopted('');onSubmitted('');}}>← 返回发布清单</button>}<ManualPublishPlan key={`${userId}:${planId||job?.id||'history'}:${mode==='prepare'?initialMetadata?.sourceKey||'':''}`} active={active} userId={userId} job={mode==='prepare'?job:undefined} initialMetadata={initialMetadata} initialPlanId={planId} allowedPlatform={allowedPlatform} workflowRunId={workflowRunId} onSubmitted={onSubmitted} onError={report}/>{mode==='history'&&!planId&&<button type="button" className="text-button" onClick={()=>setLegacy(true)}>查看旧版发布记录</button>}{mode==='prepare'&&<button type="button" className="text-button" onClick={onBack}>返回成片</button>}</>;
}
