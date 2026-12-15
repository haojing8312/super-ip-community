import MediaPreview from "../MediaPreview";
import { mergeGeneratedCopies } from "../channel-copy";
import { isAuthenticationError } from "../feedback-policy";
import { useScopedError } from "../Notifications";
import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { api, ApiError } from "../api";
import { useConfirmDialog } from "../ConfirmDialog";
import { FileDownloadLink, outputFileAction } from "../LocalFileActions";
import { useLocalDraft } from "../localDraft";
import { productionApi, productionFile, productionAssetFile, importProductionAsset, type ProductionJob, type ProductionContext, type ProductionMetadata, type ProductionStartInput, type ProductionState } from "../production-api";
import { channelIcons, channelNames, titleCoverApi, type TitleCoverApi, type CoverBatchInput, type TitleCoverState, type ChannelCopy, type CoverSlot } from "../title-cover-api";
import { stableSignature } from "./types";
import "./title-cover.css";
import FinalVideoStudio from './FinalVideoStudio';
import type {VideoFrameAsset} from '../title-cover-api';

const activeStatus = (s: string) => ["queued", "running", "stopping"].includes(s);
type Draft = { copy_replace?: string[]; copy_channel_base?: Record<string, ChannelCopy>; undo_metadata?: ProductionMetadata | null; awaiting_copy?: string; copy_base?: ProductionMetadata; person_mode?: "auto" | "selected" | "none"; person_asset_id?: string; default_person?: boolean; metadata: ProductionMetadata; channels: string[]; follow_title: boolean; cover_text: string; instruction: string; base: ProductionMetadata; channel_metadata?: Record<string, ChannelCopy>; dismissed?: string[]; pending?: { kind: "copy"; payload: ProductionStartInput } | { kind: "cover"; payload: CoverBatchInput } };
const validDraft = (v: unknown): v is Draft => {
  const d = v as Draft;
  return !!d && typeof d === "object" && typeof d.metadata?.title === "string" && typeof d.metadata.description === "string"
    && Array.isArray(d.metadata.tags) && d.metadata.tags.every(t => typeof t === "string") && Array.isArray(d.metadata.cover_lines)
    && Array.isArray(d.channels) && d.channels.every(c => c in channelNames) && typeof d.follow_title === "boolean"
    && typeof d.cover_text === "string" && typeof d.instruction === "string" && typeof d.base?.title === "string"
    && (!d.undo_metadata || typeof d.undo_metadata.title === "string" && typeof d.undo_metadata.description === "string" && Array.isArray(d.undo_metadata.tags) && Array.isArray(d.undo_metadata.cover_lines))
    && (!d.copy_base || typeof d.copy_base.title === "string" && typeof d.copy_base.description === "string" && Array.isArray(d.copy_base.tags) && Array.isArray(d.copy_base.cover_lines))
    && (!d.person_mode || ["auto", "selected", "none"].includes(d.person_mode))
    && (!d.pending || ["copy", "cover"].includes(d.pending.kind) && !!d.pending.payload?.request_id);
};
const fieldValues = (d: Draft) => ({ metadata: d.metadata, channels: d.channels, follow_title: d.follow_title, cover_text: d.cover_text, instruction: d.instruction, channel_metadata: d.channel_metadata || {}, undo_metadata: d.undo_metadata || null, person_mode: d.person_mode || "auto", person_asset_id: d.person_asset_id, default_person: d.default_person });
export type TitleCoverDraftSnapshot = { user_id: string; project_id: string; source_job_id?: string; revision: number; fields: ReturnType<typeof fieldValues> };
function Icon({ channel }: { channel: string }) { return <img src={`/platform-icons/${channelIcons[channel]}.png`} alt="" aria-hidden="true" />; }
function Spark() { return <span aria-hidden="true" className="tc-spark">✧</span>; }

export default function TitleCoverWorkspace(props: { context: ProductionContext; userId: string; active: boolean; onAuthError: (e: unknown) => void; onState: (s: ProductionState) => void; onChanged: (metadata: ProductionMetadata) => void; onRefresh: () => Promise<void>; onContinue: () => void; existingResultReady?: boolean; onOpenSettings?: () => void; blocked?: boolean; restoredDraft?: TitleCoverDraftSnapshot; onDraftReady?: (capture: (() => TitleCoverDraftSnapshot) | null) => void; workspaceApi?: TitleCoverApi; jobsApi?: Pick<typeof productionApi, "start" | "cancel">; jobFile?: (job: ProductionJob) => string }) {
  const workspaceApi = props.workspaceApi || titleCoverApi;
  const [value, setValue] = useState<TitleCoverState | null>(null);
  const [owner, setOwner] = useState("");
  const [error, setError] = useScopedError();
  const callbacks = useRef(props); callbacks.current = props;
  useEffect(() => {
    if (props.active) void api('/local-agent/prepare-text', { method: 'POST', body: '{}' }).catch(() => {});
  }, [props.active, props.userId, props.context.project_id]);
  const refresh = useCallback(async () => {
    try { const v = await workspaceApi.get(props.context.project_id); const selected = callbacks.current.context.workspace.selected.edit; if (callbacks.current.context.project_id === props.context.project_id && callbacks.current.userId === props.userId && (!selected || selected === v.source_job_id)) { setValue(previous => previous?.source_key === v.source_key && previous.source_job_id === v.source_job_id && previous.version > v.version ? previous : v); setOwner(`${props.userId}:${props.context.project_id}`); } return v; }
    catch (e) { if (e instanceof ApiError && isAuthenticationError(e)) callbacks.current.onAuthError(e); throw e; }
  }, [props.context.project_id, props.userId, workspaceApi]);
  useEffect(() => {
    if (!props.active) return;
    let alive = true; let timer: ReturnType<typeof setTimeout>;
    async function poll() { try { await refresh(); if (alive) setError(""); } catch (e) { if (alive) setError(e instanceof Error ? e : "读取失败，请重试"); } if (alive) timer = setTimeout(() => void poll(), 2200); }
    void poll(); return () => { alive = false; clearTimeout(timer); };
  }, [props.active, refresh]);
  if (!value || owner !== `${props.userId}:${props.context.project_id}`) return <section className="pd-panel"><p role={error ? "alert" : "status"}>{error || "正在读取标题和封面…"}</p>{error && <button onClick={() => void refresh().catch(() => {})}>重新读取</button>}</section>;
  return <Editor key={`${props.userId}:${props.context.project_id}:${value.source_key}:${value.source_job_id}`} {...props} value={value} refresh={refresh} readError={error} />;
}

function Editor({ value, refresh, readError, ...props }: { value: TitleCoverState; refresh: () => Promise<TitleCoverState>; readError: string } & Parameters<typeof TitleCoverWorkspace>[0]) {
  const workspaceApi = props.workspaceApi || titleCoverApi;
  const jobsApi = props.jobsApi || productionApi;
  const serverInitial = (): Draft => ({ metadata: value.metadata, base: value.metadata, channels: value.channels, follow_title: value.follow_title, cover_text: value.cover_text, instruction: value.instruction, channel_metadata: value.channel_metadata || {}, undo_metadata: value.undo_metadata, person_mode: value.person_mode || "auto", person_asset_id: value.person_asset_id, default_person: value.person_asset_id ? value.default_person_asset_id === value.person_asset_id : undefined });
  const initial = (): Draft => {
    const server = serverInitial(), restored = props.restoredDraft;
    return restored?.user_id === props.userId && restored.project_id === props.context.project_id && restored.revision === value.revision && restored.source_job_id === value.source_job_id
      ? { ...server, ...structuredClone(restored.fields), base: server.metadata } : server;
  };
  const draft = useLocalDraft({ userId: props.userId, kind: `title-cover:${props.context.project_id}:${value.source_key}:${value.source_job_id}`, initialValue: initial, validate: validDraft });
  const form = draft.value; const formRef = useRef(form); formRef.current = form;
  useEffect(() => {
    const restored = props.restoredDraft;
    if (draft.status.state === "empty" && restored?.user_id === props.userId && restored.project_id === props.context.project_id && restored.revision === value.revision && restored.source_job_id === value.source_job_id)
      draft.update(previous => structuredClone(previous));
  }, [props.restoredDraft, props.userId, props.context.project_id, value.revision, value.source_job_id, draft.status.state, draft.update]);

  const confirm = useConfirmDialog(props.active);
  const [busy, setBusy] = useState(""); const [error, setError] = useScopedError(); const [notice, setNotice] = useState(""); const [tag, setTag] = useState("");
  const [finalBusy,setFinalBusy]=useState(false);
  const [platform, setPlatform] = useState(form.channels[0] || ""); const [slotIndex, setSlotIndex] = useState(0);
  const [editingCover, setEditingCover] = useState(false); const [channelInstruction, setChannelInstruction] = useState(""); const [channelText, setChannelText] = useState("");
  const [upload, setUpload] = useState<File | null>(null);
  const [uploadUrl, setUploadUrl] = useState(""); const [uploadReady, setUploadReady] = useState(false);
  const [uploadDimensions, setUploadDimensions] = useState<[number, number]>([0, 0]);
  const [uploadScope, setUploadScope] = useState<"all" | "current">("all");
  useEffect(() => {
    setUploadReady(false); setUploadDimensions([0, 0]);
    if (!upload) { setUploadUrl(""); return; }
    const url = URL.createObjectURL(upload); setUploadUrl(url);
    const image = new Image();
    image.onload = () => { setUploadDimensions([image.naturalWidth, image.naturalHeight]); setUploadReady(true); };
    image.onerror = () => { setUploadReady(false); setError("无法读取这张图片，请选择 PNG、JPG 或 WebP 图片。"); };
    image.src = url;
    return () => { image.onload = null; image.onerror = null; URL.revokeObjectURL(url); };
  }, [upload]);
  const [personAssets, setPersonAssets] = useState(props.context.assets.filter(a => ["image", "avatar_image"].includes(a.kind)));
  const [choosingPerson, setChoosingPerson] = useState(false); const [choosingFrame, setChoosingFrame] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const person = personAssets.find(a => a.id === (form.person_mode === "auto" ? value.linked_person_asset_id : form.person_asset_id));
  useEffect(() => { setPersonAssets(previous => [...new Map([...previous, ...props.context.assets.filter(a => ["image", "avatar_image"].includes(a.kind))].map(a => [a.id, a])).values()]); }, [props.context.assets]);
  const [clock, setClock] = useState(Date.now());
  const lock = useRef(false); const saved = useRef(stableSignature(fieldValues(serverInitial())));
  const applyingCopy = useRef("");
  const reconciledCopy = useRef("");
  const autosaveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const callbacks = useRef(props); callbacks.current = props;
  const metadataJobs = props.context.jobs.filter(j => j.kind === "metadata" && !j.stale && j.creation_id === value.creation_id && j.revision === value.revision && j.source_job_id === value.source_job_id && j.inputs.options?.auto_apply === false);
  const failedCopy = metadataJobs.find(j => ["failed", "interrupted"].includes(j.status));
  const copyJob = metadataJobs.find(j => ["queued", "running"].includes(j.status));
  const activeBatch = value.batches.find(b => activeStatus(b.status));
  const latestBatch = value.batches[0];
  const adapting = activeBatch?.operation === "adapt" || busy === "upload";
  const coverStatus = adapting ? "正在适配封面" : "正在生成封面";
  const manualSource = latestBatch?.operation === "adapt" ? latestBatch.background_asset_id : undefined;
  const anyAgentJob = props.context.jobs.some(j => ["queued", "running"].includes(j.status) && ["metadata", "cover"].includes(j.kind));
  const latestCopy = metadataJobs.find(j => j.status === "succeeded" && j.request_id === form.awaiting_copy);
  const signature = stableSignature(fieldValues(form)); const dirty = signature !== saved.current;
  const copyError = form.metadata.title.length > 200 ? "标题最多 200 字，请缩短后再继续。" : form.metadata.description.length > 10000 ? "简介最多 10000 字，请缩短后再继续。" : form.metadata.tags.length > 30 ? "基础话题最多保留 30 个，请删减后再继续。" : form.cover_text.length > 200 ? "封面文字最多 200 字，请缩短后再继续。" : "";
  const invalidDraft = ["conflict", "error"].includes(draft.status.state);
  const running = !!copyJob || !!activeBatch || anyAgentJob;
  const blocked = !!props.blocked || !props.active || !!busy || finalBusy || invalidDraft || !!form.pending || running;
  const copyReadOnly = !!props.blocked || !!copyJob || busy === "copy" || busy === "apply" || !!form.pending;
  const actualText = form.follow_title ? form.metadata.title : form.cover_text;
  const [instructionEdited, setInstructionEdited] = useState(false);
  const displayedInstruction = !instructionEdited && !form.instruction.trim() ? value.default_instruction || form.instruction : form.instruction;
  const previewCopy = form.metadata;
  const previewSlots = value.slots.filter(s => s.channel === platform);
  const preview = previewSlots[Math.min(slotIndex, Math.max(0, previewSlots.length - 1))];
  const layoutDirty = (form.channels.some(c => value.channel_texts?.[c] == null) && actualText !== (value.follow_title ? value.metadata.title : value.cover_text)) || (form.channels.some(c => value.channel_instructions?.[c] == null) && form.instruction !== value.instruction) || stableSignature([...form.channels].sort()) !== stableSignature([...value.channels].sort());
  const personDirty = (form.person_mode || "auto") !== (value.person_mode || "auto") || (form.person_asset_id || null) !== (value.person_asset_id || null);
  const channelsDirty = stableSignature([...form.channels].sort()) !== stableSignature([...value.channels].sort());
  const slotReady = (slot: CoverSlot) => slot.ready && (slot.uploaded || !layoutDirty && !personDirty);
  const allReady = value.ready && !channelsDirty && value.slots.every(slotReady);
  const existingCover = !value.channels.length && !form.channels.length
    ? props.context.jobs.find(job => job.id === props.context.workspace.selected.cover && job.status === "succeeded" && !job.stale && job.source_job_id===value.source_job_id && (props.existingResultReady || (job.inputs.options?.channel_slots as string[]|undefined)?.includes('general:final'))) : undefined;
  // Automatic generation already saved a general cover. Channel adaptation is optional;
  // edited drafts, pending requests and active work must still use the normal flow.
  const existingReady = Boolean(existingCover && !dirty && !blocked && !upload && !readError && !copyError);
  const missingChannels = form.channels.filter(c => !value.slots.some(s => s.channel === c) || value.slots.some(s => s.channel === c && !slotReady(s)));
  const uploadSlots = value.slots.filter(s => form.channels.includes(s.channel) && (uploadScope === "all" || s.channel === platform)
    && uploadDimensions[0] > 0 && Math.abs(uploadDimensions[0] * s.height - uploadDimensions[1] * s.width) <= Math.max(...uploadDimensions) * 2);
  const channelStatus = (channel: string) => {
    const items = latestBatch?.items.filter(item => item.slots.some(s => s.startsWith(channel + ":"))) || [];
    if (activeBatch?.id === latestBatch?.id && items.some(item => ["queued", "running"].includes(item.status))) return adapting ? "适配中" : "生成中";
    if (items.some(item => item.status === "failed")) return "处理失败";
    return missingChannels.includes(channel) ? "缺少封面" : "已完成";
  };
  const copyJobRef = useRef(copyJob); copyJobRef.current = copyJob;

  useEffect(() => { if (!notice) return; const timer = setTimeout(() => setNotice(""), 4000); return () => clearTimeout(timer); }, [notice]);
  const fail = useCallback((e: unknown) => { const message = e instanceof Error ? e.message : "操作未完成，请重试"; setError(e); if (e instanceof ApiError && isAuthenticationError(e)) callbacks.current.onAuthError(e); }, []);
  const change = (next: Partial<Draft>) => { draft.update(previous => ({ ...previous, ...next })); setError(""); };
  const changeMetadata = (next: Partial<ProductionMetadata>) => { if (!copyReadOnly) change({ metadata: { ...formRef.current.metadata, ...next } }); };
  useEffect(() => {
    callbacks.current.onDraftReady?.(() => ({ user_id: props.userId, project_id: props.context.project_id, source_job_id: value.source_job_id, revision: value.revision, fields: structuredClone(fieldValues(formRef.current)) }));
    return () => callbacks.current.onDraftReady?.(null);
  }, [props.userId, props.context.project_id, value.source_job_id, value.revision]);
  useEffect(() => { const t = setInterval(() => setClock(Date.now()), 1000); return () => clearInterval(t); }, []);
  useEffect(() => { if (!form.channels.includes(platform)) { setPlatform(form.channels[0] || ""); setSlotIndex(0); } }, [form.channels.join(","), platform]);
  async function applyGeneratedCopy(job: ProductionJob) {
    await action("apply", async () => {
      const current = structuredClone(formRef.current);
      if (stableSignature(current.metadata) !== stableSignature(current.copy_base)) throw new Error("文案已有修改，请先核对已保存内容，再重新保存生成文案");
      const metadata: ProductionMetadata = { title: job.output!.title!, description: job.output!.description || "", tags: job.output!.tags || [], cover_lines: job.output!.cover_lines || [] };
      const next = { ...current, metadata, channel_metadata: mergeGeneratedCopies(current.channel_metadata || {}, job.output?.channel_metadata || {}, current.copy_replace || []), undo_metadata: current.copy_base || current.metadata, ...(!current.follow_title && !current.cover_text.trim() ? { cover_text: metadata.cover_lines.join("\n") } : {}) };
      const latest = await refresh();
      if (latest.source_key !== value.source_key || latest.source_job_id !== job.source_job_id) throw new Error("当前视频已有变化，原文案与生成结果均已保留");
      if (stableSignature(latest.metadata) !== stableSignature(current.base) && !(latest.adopted_candidates?.includes(job.id) && stableSignature(latest.metadata) === stableSignature(metadata))) throw new Error("另一窗口已更新文案，请先核对已保存内容，再重新保存生成文案");
      if (!latest.adopted_candidates?.includes(job.id) && current.copy_channel_base && (stableSignature(current.channel_metadata || {}) !== stableSignature(current.copy_channel_base) || stableSignature(latest.channel_metadata || {}) !== stableSignature(current.copy_channel_base))) throw new Error("渠道文案在生成期间已有修改，已有输入和生成结果均保留，请核对后再采用");
      if (latest.adopted_candidates?.includes(job.id)) next.channel_metadata = latest.channel_metadata || next.channel_metadata;
      const savedValue = latest.adopted_candidates?.includes(job.id) ? latest : await workspaceApi.save(props.context.project_id, { ...fieldValues(next), expected_version: latest.version, expected_metadata_version: latest.metadata_version, expected_source_job_id: value.source_job_id, creation_id: latest.creation_id, revision: latest.revision, candidate_job_id: job.id });
      if (!draft.update(previous => ({ ...previous, metadata, channel_metadata: next.channel_metadata, copy_replace: undefined, copy_channel_base: undefined, undo_metadata: next.undo_metadata, cover_text: previous.cover_text || next.cover_text, base: savedValue.metadata, awaiting_copy: undefined, copy_base: undefined }))) throw new Error("文案已保存，请重新读取当前内容");
      saved.current = stableSignature(fieldValues(next));
      callbacks.current.onChanged(savedValue.metadata);
      await refresh(); await callbacks.current.onRefresh();
    });
  }
  useEffect(() => {
    if (!latestCopy?.output?.title || lock.current || invalidDraft || !props.active) return;
    if (applyingCopy.current === latestCopy.id) {
      if (!value.adopted_candidates?.includes(latestCopy.id) || reconciledCopy.current === latestCopy.id) return;
      reconciledCopy.current = latestCopy.id;
    }
    applyingCopy.current = latestCopy.id;
    void applyGeneratedCopy(latestCopy);
  }, [latestCopy?.id, invalidDraft, props.active, busy, value.adopted_candidates?.join(",")]);

  async function persist(candidateId?: string) {
    if (copyError) throw new Error(copyError);
    if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
    const input = structuredClone(formRef.current);
    if (invalidDraft) throw new Error(draft.status.message);
    let latest = await refresh();
    if (latest.source_key !== value.source_key) throw new Error("稿件已变化，当前输入仍保留，请重新读取");
    if (stableSignature(latest.metadata) !== stableSignature(input.base) && stableSignature(latest.metadata) !== stableSignature(input.metadata)) throw new Error("另一窗口已更新文案，当前输入仍保留，请先载入或复制后核对");
    const saveSignature = stableSignature(fieldValues(input));
    latest = await workspaceApi.save(props.context.project_id, { ...fieldValues(input), expected_version: latest.version, expected_metadata_version: latest.metadata_version, expected_source_job_id: value.source_job_id, creation_id: latest.creation_id, revision: latest.revision, ...(candidateId ? { candidate_job_id: candidateId } : {}) });
    saved.current = saveSignature;
    draft.update(previous => ({ ...previous, base: latest.metadata }));
    callbacks.current.onChanged(latest.metadata); await refresh(); await callbacks.current.onRefresh();
    return latest;
  }
  useEffect(() => {
    if (!dirty || invalidDraft || busy || form.pending || copyJob || !!latestCopy) return;
    autosaveTimer.current = setTimeout(() => { if (!lock.current) { lock.current = true; setBusy("save"); void persist().catch(fail).finally(() => { lock.current = false; setBusy(""); }); } }, 900);
    return () => { if (autosaveTimer.current) clearTimeout(autosaveTimer.current); };
  }, [signature, dirty, invalidDraft, busy, !!form.pending, copyJob?.id, latestCopy?.id]);

  async function action(label: string, work: () => Promise<void>) {
    if (lock.current) return;
    if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
    lock.current = true; setBusy(label); setError("");
    try { await work(); } catch (e) { fail(e); } finally { lock.current = false; setBusy(""); }
  }
  async function externalConsent(object: string, details: string[]) {
    return confirm({ title: object, message: "本次使用 WorkBuddy 账号额度。", summary: [{ label: "费用与余额", value: "暂无法读取准确费用和余额，以 WorkBuddy 实际计费为准" }, { label: "预计耗时", value: "暂无可靠估计" }], details, confirmLabel: "确认生成", cancelLabel: "取消" });
  }
  async function generateCopy() {
    await action("copy", async () => {
      if (props.context.capabilities.metadata?.available === false) throw new Error(props.context.capabilities.metadata?.message || "请先在设置中连接 AI 工具，再生成标题与简介。");
      const remembered = formRef.current.pending;
      if (remembered?.kind === "cover") throw new Error("请先核对原封面提交");
      if (!remembered && !await externalConsent("生成标题与简介", ["完成后自动填入标题、简介和话题，可撤销恢复当前文案。"])) return;
      if (!remembered) await persist();
      const source = value.source_job_id;
      if (!source) throw new Error("请先选用当前稿件的剪辑成片");
      const payload = remembered?.kind === "copy" ? remembered.payload : { request_id: crypto.randomUUID(), project_id: props.context.project_id, kind: "metadata" as const, source_job_id: source, options: { auto_apply: false, unified_copy: true } };
      if (!draft.update(previous => ({ ...previous, pending: { kind: "copy", payload }, awaiting_copy: payload.request_id, copy_base: structuredClone(previous.metadata), copy_channel_base: structuredClone(previous.channel_metadata || {}), copy_replace: remembered?.kind === "copy" ? previous.copy_replace : [] }))) throw new Error("本机保存失败，尚未提交生成");
      try { await jobsApi.start(payload); draft.update(previous => ({ ...previous, pending: undefined })); }
      catch (e) { if (e instanceof ApiError && e.status > 0 && e.status < 500) draft.update(previous => ({ ...previous, pending: undefined, awaiting_copy: undefined, copy_base: undefined })); throw e; }
      await props.onRefresh();
    });
  }
  async function generateCovers(engine: "codebuddy" | "local", mode: "missing" | "regenerate" = "missing", reference = false, backgroundId?: string, channelInstruction?: string, channelText?: string, scope: "current" | "all" | string[] = "current", file?: File) {
    await action(file || backgroundId || formRef.current.pending?.kind === "cover" && formRef.current.pending.payload.background_asset_id ? "upload" : "cover", async () => {
      if (engine === "codebuddy" && props.context.capabilities.cover?.ai_available === false) throw new Error("请先在设置中连接 AI 工具并准备视频工具，再生成封面。");
      const remembered = formRef.current.pending;
      if (remembered?.kind === "copy") throw new Error("请先核对原文案提交");
      let payload: CoverBatchInput;
      if (remembered?.kind === "cover") payload = remembered.payload;
      else {
        if (engine === "codebuddy" && !reference && !formRef.current.instruction.trim() && value.default_instruction) {
          const next = { ...formRef.current, instruction: value.default_instruction };
          if (!draft.update(() => next)) throw new Error("封面要求暂未保存，请重试");
          formRef.current = next;
        }
        const latest = await persist();
        if (!latest.channels.length) throw new Error("请先选择发布渠道");
        if (!latest.source_job_id) throw new Error("请先选择当前稿件的剪辑成片");
        const slots = Array.isArray(scope) ? scope.filter(key => latest.slots.some(s => s.key === key)) : mode === "regenerate" ? latest.slots.filter(s => scope === "all" || s.channel === platform).map(s => s.key) : [];
        if ((mode === "regenerate" || Array.isArray(scope)) && !slots.length) throw new Error("所选平台已变化，请重新选择");
        if (file) backgroundId = (await importProductionAsset(file, "image", file.name)).asset.id;
        payload = { request_id: crypto.randomUUID(), expected_version: latest.version, source_job_id: latest.source_job_id, mode, engine, slots, reference, ...(backgroundId ? { background_asset_id: backgroundId } : {}), ...(channelInstruction !== undefined ? { channel_instruction: channelInstruction } : {}), ...(channelText !== undefined ? { channel_text: channelText } : {}) };
        const { plan } = await workspaceApi.plan(props.context.project_id, payload);
        if (engine === "codebuddy" && !await externalConsent(reference ? "修改封面" : "生成封面", [...plan.items.map(item => item.slots.map(key => latest.slots.find(s=>s.key===key)?.name || channelNames[key.split(":")[0]]).join("、")+` · ${item.width} × ${item.height}`), `本次计划 ${plan.calls} 次生图，相同尺寸与要求会合并生成；额外生成需要再次确认。`, ...(latest.batches.some(b => ["partial", "cancelled", "input_changed"].includes(b.status)) ? ["此前未完成的任务可能已产生 WorkBuddy 用量，本次将进行新的生成。"] : [])])) return;
        payload.confirmed_calls = plan.calls;
        if (!draft.update(previous => ({ ...previous, pending: { kind: "cover", payload } }))) throw new Error("本机保存失败，尚未提交生成");
      }
      try { await workspaceApi.batch(props.context.project_id, payload); draft.update(previous => ({ ...previous, pending: undefined })); if (payload.background_asset_id) setUpload(null); }
      catch (e) { if (e instanceof ApiError && e.status > 0 && e.status < 500) draft.update(previous => ({ ...previous, pending: undefined })); throw e; }
      await refresh(); await props.onRefresh();
    });
  }
  async function replaceCopy(metadata: ProductionMetadata, undo = false) {
    await action("save", async () => {
      const current = formRef.current;
      const next = { ...current, metadata, undo_metadata: undo ? null : structuredClone(current.metadata), awaiting_copy: undefined, copy_base: undefined };
      if (!draft.update(() => next)) throw new Error("文案暂未保存，请重试");
      formRef.current = next;
      await persist();
    });
  }
  const primary = async () => {
    if (existingReady) { props.onContinue(); return; }
    if (form.pending?.kind === "copy") return generateCopy();
    if (form.pending?.kind === "cover") return generateCovers(form.pending.payload.engine);
    if (!form.metadata.title.trim()) return generateCopy();
    if (!allReady) return manualSource ? generateCovers("local", "missing", false, manualSource) : generateCovers("codebuddy");
    if (!value.publish_channels.length) { await outputFileAction(workspaceApi.exportUrl(props.context.project_id), "save"); return; }
    await action("continue", async () => { await persist(); props.onContinue(); });
  };
  const primaryLabel = existingReady ? "发布" : form.pending ? "核对并恢复原提交" : busy === "copy" ? "正在提交标题与简介" : activeBatch || busy === "upload" ? coverStatus : busy === "cover" ? "正在提交封面" : busy === "save" ? "正在保存" : !form.metadata.title.trim() ? "生成标题与简介" : !allReady ? manualSource ? "补齐封面" : "生成封面" : value.publish_channels.length ? "下一步：发布" : "导出发布资料";
  const externalPrimary = useRef(primary); externalPrimary.current = primary;
  useEffect(() => {
    const working = copyJob || activeBatch;
    props.onState({ artifact: { label: copyJob ? "标题与简介" : "当前封面", state: working ? "running" : error || readError ? "failed" : (existingReady || allReady) ? "ready" : dirty ? "stale" : "empty", summary: copyJob?.stage || (activeBatch ? coverStatus : missingChannels.length ? `缺少封面：${missingChannels.map(c => channelNames[c]).join("、")}` : "") }, statusText: working ? copyJob ? "正在生成标题与简介" : coverStatus : primaryLabel, busy: !!busy, canNext: existingReady || !copyError && (!blocked && !upload || !!form.pending && !props.blocked && props.active && !busy && !invalidDraft && !running) && form.channels.length > 0 && !!value.source_job_id, nextLabel: primaryLabel, unlockedSteps: existingReady || allReady && !upload && value.publish_channels.length ? [3, 4, 5, 6, 7] : [3, 4, 5, 6], next: () => void externalPrimary.current() });
  }, [existingReady, copyError, copyJob?.id, copyJob?.stage, activeBatch?.updated_at, activeBatch?.status, error, readError, allReady, dirty, primaryLabel, busy, blocked, upload, missingChannels.join(",")]);
  const elapsed = (at: string) => { const seconds = Math.max(0, Math.floor((clock - Date.parse(at)) / 1000)); return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`; };
  const errorCopy = failedCopy;
  const copyFailure = errorCopy?.error?.message === "请先停止或完成当前对话"
    ? "AI 工具正在处理另一项任务，本次操作尚未开始。请等待它完成后再试，可在顶部“任务”查看进度。"
    : errorCopy?.error?.message || "标题与简介未能生成，原稿已保留";
  const onStopCopy = () => action("stop", async () => { if (copyJobRef.current) await jobsApi.cancel(copyJobRef.current.id); setNotice("标题与简介生成已停止，当前文案已保留。"); await props.onRefresh(); });
  return <div className="tc-workspace">
    {copyError && <div className="pd-alert error" role="alert">{copyError}</div>}
    {(error || readError) && <div role="alert" className="pd-alert error">{error || readError}<button className="pd-text-button" onClick={() => void action("reload", async () => { const latest = await refresh(); if (await confirm({ title: "载入已保存内容？", message: "当前输入会被替换，请先复制需要保留的内容。", confirmLabel: "载入", cancelLabel: "继续编辑" })) { draft.update(() => ({ ...formRef.current, metadata: latest.metadata, base: latest.metadata, ...(formRef.current.awaiting_copy ? { copy_base: latest.metadata } : {}) })); saved.current = stableSignature(fieldValues({ ...formRef.current, metadata: latest.metadata })); } })}>核对已保存内容</button></div>}
    {(props.context.capabilities.metadata?.available === false || props.context.capabilities.cover?.ai_available === false) && <div className="pd-alert warning">{props.context.capabilities.metadata?.message || "请先在设置中连接 AI 工具并完成视频工具准备。"}{props.onOpenSettings && <button className="pd-text-button" onClick={props.onOpenSettings}>打开设置</button>}</div>}
    {notice && <p role="status">{notice}</p>}
    {invalidDraft && <p role="alert" className="pd-error-text">{draft.status.message}</p>}
    {existingCover && props.existingResultReady && <p className="tc-notice" role="status">成片、标题和封面已生成，可点击“发布”选择账号并按现有流程发布。也可先选择渠道，制作对应尺寸的封面。</p>}
    <FinalVideoStudio context={props.context} value={value} userId={props.userId} workspaceApi={workspaceApi} jobsApi={jobsApi} jobFile={props.jobFile}
      blocked={!!props.blocked||!props.active||!!busy||invalidDraft||!!form.pending||running} coverText={actualText} onText={text=>change({cover_text:text,follow_title:false})}
      onBusy={setFinalBusy} onAuthError={props.onAuthError} onRefresh={async()=>{await refresh();await props.onRefresh();}}
      onPrepare={async(frame?:VideoFrameAsset,ai?:boolean)=>{if(stableSignature(fieldValues(serverInitial()))!==saved.current)throw new Error('另一窗口已更新封面设置，当前输入仍保留，请先核对已保存内容');if(frame){const next={...formRef.current,person_mode:'selected' as const,person_asset_id:frame.id,default_person:value.default_person_asset_id===frame.id,...(ai&&!formRef.current.instruction.trim()?{instruction:value.default_instruction||''}:{})};if(!draft.update(()=>next))throw new Error('人物参考暂未保存，请重试');formRef.current=next;}return persist();}} />
    <details className="tc-advanced"><summary>标题文案、上传封面与渠道设置</summary><div className="tc-columns"><div className="tc-editor">
      <section className="tc-panel"><div className="tc-heading"><h3><span>1</span>准备发布到哪里</h3><small>可多选</small></div><div className="tc-channels">{Object.keys(channelNames).map(c => <button key={c} type="button" className="tc-channel" data-tip={channelNames[c]} aria-label={channelNames[c]} aria-pressed={form.channels.includes(c)} onClick={() => change({ channels: form.channels.includes(c) ? form.channels.filter(v => v !== c) : [...form.channels, c] })}><Icon channel={c} /><span aria-hidden="true" className="tc-check">✓</span></button>)}</div><details className="tc-settings"><summary>适配设置</summary><p>抖音、小红书使用推荐竖版；视频号跟随视频方向。B站提供列表和播放页两版。实际展示以平台为准。</p><ul>{value.slots.map(s => <li key={s.key}>{s.name} · {s.width} × {s.height}</li>)}</ul></details></section>
      <section className="tc-panel"><div className="tc-heading"><h3><span>2</span>标题与简介</h3><div className="tc-actions tc-button-row tc-copy-actions"><button type="button" className="pd-secondary tc-control" disabled={blocked || !value.source_job_id} onClick={() => void generateCopy()}><Spark />{busy === "copy" ? "正在提交…" : "AI生成"}</button><button className="pd-text-button tc-control" disabled={blocked || !form.undo_metadata} onClick={() => form.undo_metadata && void replaceCopy(form.undo_metadata, true)}>撤销</button><button className="pd-text-button tc-control" disabled={blocked} onClick={() => void replaceCopy({ title: "", description: "", tags: [], cover_lines: [] })}>清空</button></div></div>
        {Array.isArray(latestCopy?.output?.warnings) && latestCopy.output.warnings.map((warning: string, index: number) => <p key={index} className="tc-notice" role="status">{warning}</p>)}
        {form.awaiting_copy && !copyJob && error && metadataJobs.some(j => j.request_id === form.awaiting_copy && j.status === "succeeded") && <button disabled={!!busy || invalidDraft} onClick={() => { const job = metadataJobs.find(j => j.request_id === form.awaiting_copy && j.status === "succeeded"); if (job) void applyGeneratedCopy(job); }}>重新保存生成文案</button>}
        {(copyJob || busy === "copy") && <div className="tc-job" role="status" aria-live="polite"><span className="tc-spinner" />{copyJob?.stage || "正在提交标题与简介生成"}{copyJob && <><small>已等待 {elapsed(copyJob.created_at)}</small><button type="button" onClick={() => void onStopCopy()}>停止</button></>}</div>}
        {!copyJob && errorCopy && <div className="tc-job tc-failed" role="alert"><span>{copyFailure}</span>{errorCopy.can_retry_save ? <button type="button" disabled={!!busy || running} onClick={() => void action("copy", async () => { draft.update(previous => ({ ...previous, awaiting_copy: errorCopy.request_id, copy_base: structuredClone(previous.metadata) })); await api(`/production/jobs/${encodeURIComponent(errorCopy.id)}/retry-save`, { method: "POST", body: "{}" }); await props.onRefresh(); })}>恢复保存已有文案</button> : <button disabled={blocked} onClick={() => void generateCopy()}>重试</button>}</div>}
        <label className="tc-field"><span>标题 <small>{form.metadata.title.length} 字</small></span><input aria-label="标题" readOnly={copyReadOnly} value={form.metadata.title} maxLength={200} onChange={e => changeMetadata({ title: e.target.value })} placeholder="写下这条视频最想表达的内容" /></label>
        <label className="tc-field"><span>简介 <small>选填</small></span><textarea aria-label="简介" readOnly={copyReadOnly} rows={4} value={form.metadata.description} maxLength={10000} onChange={e => changeMetadata({ description: e.target.value })} placeholder="向观众介绍这条视频" /></label>
        <div className="tc-field"><span>话题</span><div className="tc-topics">{form.metadata.tags.map((t, i) => <button key={i} aria-label={`移除话题${t}`} disabled={copyReadOnly} onClick={() => changeMetadata({ tags: form.metadata.tags.filter((_, index) => i !== index) })}>#{t}<span aria-hidden="true">×</span></button>)}<form onSubmit={e => { e.preventDefault(); if (copyReadOnly) return; const topic = tag.trim().replace(/^#+/, ""); if (topic && !form.metadata.tags.includes(topic)) changeMetadata({ tags: [...form.metadata.tags, topic].slice(0, 30) }); setTag(""); }}><input aria-label="添加话题" disabled={copyReadOnly} value={tag} maxLength={100} placeholder="＋添加话题" onChange={e => { if (!copyReadOnly) setTag(e.target.value); }} /></form></div></div>
        <p className="tc-copy-note">所有渠道使用这份文案，需要调整时可在官方发布页修改。</p>
        {metadataJobs.find(job=>job.status==="succeeded")?.output?.warnings?.map((warning,index)=><p key={index} className="pd-alert" role="status">{warning}</p>)}

      </section>
      <section className="tc-panel"><div className="tc-heading"><h3><span>3</span>封面</h3>{preview?.file_url && <button className="pd-secondary tc-control" disabled={blocked} onClick={() => { setChannelInstruction(value.channel_instructions?.[platform] || ""); setChannelText(value.channel_texts?.[platform] || actualText); setEditingCover(true); }}><Spark />按要求修改封面</button>}</div>
        <div className="tc-actions tc-button-row tc-cover-actions"><button className="pd-secondary tc-control" disabled={blocked || !form.metadata.title.trim()} onClick={() => void generateCovers("local")}>从视频取帧制作</button><label className="tc-upload tc-control" aria-disabled={blocked || !form.metadata.title.trim() || !form.channels.length}>上传已有封面<input aria-label="上传已有封面" type="file" accept="image/png,image/jpeg,image/webp" disabled={blocked || !form.metadata.title.trim() || !form.channels.length} onChange={e => { const file = e.target.files?.[0]; e.target.value = ""; if (file) { setUpload(file); setUploadReady(false); setUploadScope("all"); setError(""); } }} /></label>{preview?.file_url && <button className="pd-secondary tc-control" disabled={blocked} onClick={() => void generateCovers("codebuddy", "regenerate")}><Spark />为当前渠道再生成一版</button>}</div>
        {upload && <section className="tc-upload-review" aria-label="上传封面适配预览">
          <h4>适配预览</h4><div className="tc-upload-scope"><label><input type="radio" name="cover-upload-scope" checked={uploadScope === "all"} disabled={blocked} onChange={() => setUploadScope("all")} />所有已选平台</label><label><input type="radio" name="cover-upload-scope" checked={uploadScope === "current"} disabled={blocked} onChange={() => setUploadScope("current")} />仅替换当前平台（{channelNames[platform]}）</label></div>
          <p>完整图片仅用于相同比例的封面；其他比例请分别生成或上传，不使用模糊背景补齐。</p>
          <div className="tc-upload-previews">{uploadUrl && uploadSlots.map(s => <figure key={s.key}><div className="tc-upload-stage" style={{aspectRatio:`${s.width} / ${s.height}`,"--tc-upload-image":`url("${uploadUrl}")`} as CSSProperties}><img src={uploadUrl} alt={`${s.name}适配预览`} onLoad={() => setUploadReady(true)} onError={() => { setUploadReady(false); setError("无法读取这张图片，请选择 PNG、JPG 或 WebP 图片。"); }} /></div><figcaption>{s.name}<small>{s.width} × {s.height}</small></figcaption></figure>)}</div>
          {!uploadSlots.length && uploadReady && <p className="tc-warning">没有匹配此图比例的用途，请生成或上传所需比例。</p>}
          <div className="tc-actions"><button className="pd-primary" disabled={blocked || !uploadReady || !uploadSlots.length || channelsDirty} onClick={() => void generateCovers("local", "regenerate", false, undefined, undefined, undefined, uploadSlots.map(s => s.key), upload)}>应用到以上相同比例封面</button><button className="pd-secondary" disabled={!!busy || !!form.pending} onClick={() => setUpload(null)}>取消</button></div>
        </section>}
        <div className="tc-field"><span>封面人物</span>
          {form.person_mode !== "none" && person ? <div className="tc-person-current"><img src={productionAssetFile(person)} alt="已选人物照片" onError={() => setError("人物照片暂不可用，请更换照片")} /><span>{person.name}</span></div> : <p>{form.person_mode === "none" ? "当前未使用人物照片" : form.person_mode === "selected" ? "人物照片暂不可用，请更换" : "请选择人物照片"}</p>}
          <div className="tc-actions tc-button-row tc-person-actions"><button className="pd-secondary tc-control" disabled={blocked} onClick={() => setChoosingPerson(v => !v)}>从形象库选择</button><label className="tc-upload tc-control" aria-disabled={blocked}>上传人物照片<input type="file" accept="image/png,image/jpeg,image/webp" disabled={blocked} onChange={e => { const file = e.target.files?.[0]; e.target.value = ""; if (file) void action("person", async () => { const { asset } = await importProductionAsset(file, "image", file.name); setPersonAssets(old => [...old, asset]); change({ person_mode: "selected", person_asset_id: asset.id, default_person: value.default_person_asset_id === asset.id }); }); }} /></label><button className="pd-secondary tc-control" disabled={blocked || !value.source_job_id} onClick={() => setChoosingFrame(v => !v)}>从视频选画面</button></div>
          {form.person_mode === "selected" && <label className="tc-follow"><input type="checkbox" disabled={blocked} checked={!!form.default_person} onChange={e => change({ default_person: e.target.checked })} />以后默认使用这位人物</label>}
          {choosingPerson && <div className="tc-person-library">{personAssets.length ? personAssets.map(asset => <button className="pd-secondary" key={asset.id} disabled={blocked} aria-pressed={form.person_asset_id === asset.id} onClick={() => { change({ person_mode: "selected", person_asset_id: asset.id, default_person: value.default_person_asset_id === asset.id }); setChoosingPerson(false); }}><img src={productionAssetFile(asset)} alt={asset.name} /><span>{asset.name}</span></button>) : <p>还没有图片形象，请上传人物照片或从视频选画面。</p>}</div>}
          {choosingFrame && <div><MediaPreview ref={videoRef} controls preload="metadata" src={workspaceApi.videoUrl(props.context.project_id)} style={{ width: "100%", maxHeight: 280 }} /><div className="tc-actions tc-frame-actions"><button className="pd-secondary tc-control" disabled={blocked} onClick={() => void action("frame", async () => { const latest = await persist(); if (!latest.source_job_id) throw new Error("请先选择当前视频"); const { asset } = await workspaceApi.frame(props.context.project_id, { expected_version: latest.version, source_job_id: latest.source_job_id, at: videoRef.current?.currentTime || 0 }); setPersonAssets(old => [...old, asset]); change({ person_mode: "selected", person_asset_id: asset.id, default_person: value.default_person_asset_id === asset.id }); setChoosingFrame(false); })}>使用当前画面</button></div></div>}
        </div>
        {editingCover && <section className="tc-candidate"><label className="tc-field"><span>{channelNames[platform]}的封面文字</span><input aria-label="当前渠道的封面文字" value={channelText} maxLength={200} onChange={e => setChannelText(e.target.value)} /></label><label className="tc-field"><span>{channelNames[platform]}的单独修改要求</span><textarea aria-label="当前渠道的修改要求" rows={3} value={channelInstruction} maxLength={6000} onChange={e => setChannelInstruction(e.target.value)} placeholder="例如：保留人物，标题靠左，加深背景" /></label><div className="tc-actions tc-button-row tc-cover-actions"><button className="pd-secondary tc-control" disabled={blocked || !channelText.trim()} onClick={() => void generateCovers("codebuddy", "regenerate", true, undefined, channelInstruction, channelText).then(() => setEditingCover(false))}><Spark />修改当前渠道封面</button><button className="pd-secondary tc-control" onClick={() => setEditingCover(false)}>取消修改</button></div></section>}
        <label className="tc-follow"><input type="checkbox" checked={form.follow_title} onChange={e => change({ follow_title: e.target.checked, cover_text: actualText })} />封面文字沿用标题</label>
        {!form.follow_title && <label className="tc-field"><span>封面文字</span><input value={form.cover_text} maxLength={200} onChange={e => change({ cover_text: e.target.value })} /></label>}
        <label className="tc-field"><span>整体封面要求</span><textarea aria-label="整体封面要求" rows={9} value={displayedInstruction} disabled={blocked} maxLength={6000} onChange={e => { setInstructionEdited(true); change({ instruction: e.target.value }); }} placeholder="写下人物、文字、构图和配色要求" /></label>
        {value.default_instruction && <button type="button" className="pd-text-button" disabled={blocked || displayedInstruction === value.default_instruction} onClick={() => { setInstructionEdited(true); change({ instruction: value.default_instruction! }); }}>恢复默认要求</button>}
        {activeBatch && <div className="tc-job" role="status"><span className="tc-spinner" />{activeBatch.cancel_requested ? "正在停止后续处理，已完成的封面会保留" : coverStatus}<small>已等待 {elapsed(activeBatch.created_at)}</small><button disabled={!!busy || activeBatch.cancel_requested} onClick={() => void action("stop", async () => { if (adapting || await confirm({ title: "停止后续生成？", message: "已提交的生图可能继续完成和计费，尚未提交的封面将停止。", confirmLabel: "停止后续生成", cancelLabel: "继续等待" })) await workspaceApi.stop(activeBatch.id); await refresh(); })}>{adapting ? "停止后续适配" : "停止后续生成"}</button></div>}
        {value.batches[0] && value.batches[0].status !== "succeeded" && <ul className="tc-batch-items">{value.batches[0].items.map(item => <li key={item.request_id}><span>{[...new Set(item.slots.map(s => channelNames[s.split(":")[0]]))].join("、")}</span><span>{({ queued: "等待开始", running: latestBatch.operation === "adapt" ? "正在适配" : "正在生成", succeeded: "已完成", failed: "处理失败", cancelled: "已停止" } as Record<string, string>)[item.status]}</span>{item.error && <span className="pd-error-text">{item.error.message}</span>}</li>)}</ul>}
        {value.batches[0] && <details className="tc-task-ids"><summary>本次任务编号</summary><code>{value.batches[0].business_number || value.batches[0].id}</code><button onClick={() => { try { void navigator.clipboard.writeText(value.batches[0].business_number || value.batches[0].id).catch(() => setError("复制失败，请选中编号后按 Ctrl+C。")); } catch { setError("复制失败，请选中编号后按 Ctrl+C。"); } }}>复制</button>{value.batches[0].items.filter(i => i.job_id).map(i => <p key={i.request_id}>封面任务：{props.context.jobs.find(j => j.id === i.job_id)?.business_number || i.job_id}</p>)}</details>}
        {!activeBatch && manualSource && ["partial", "cancelled"].includes(latestBatch.status) && <button className="pd-secondary" disabled={blocked} onClick={() => void generateCovers("local", "regenerate", false, manualSource, undefined, undefined, latestBatch.items.filter(i => i.status !== "succeeded" || i.slots.some(key => value.selected[key] !== i.job_id)).flatMap(i => i.slots))}>重试未完成的适配</button>}
        {!activeBatch && !manualSource && value.batches[0]?.status === "partial" && <button className="pd-secondary" disabled={blocked} onClick={() => void generateCovers("codebuddy")}>仅生成缺失或失败的封面</button>}
      </section>

    </div><aside className="tc-preview tc-panel"><div className="tc-heading"><h3>封面预览</h3>{preview && value.previous_selected?.[preview.key] && <button className="pd-text-button" disabled={blocked} onClick={() => void action("restore", async () => { const latest = await persist(); const restored = await workspaceApi.restore(props.context.project_id, latest.version, preview.key); draft.update(previous => ({ ...previous, person_mode: restored.person_mode, person_asset_id: restored.person_asset_id })); await refresh(); await props.onRefresh(); })}>恢复上一张</button>}{preview?.file_url && <FileDownloadLink fileUrl={preview.file_url} className="pd-text-button">下载</FileDownloadLink>}</div><div className="tc-tabs" role="tablist" aria-label="渠道预览">{form.channels.map(c => <button key={c} role="tab" aria-label={channelNames[c]} data-tip={`${channelNames[c]} · ${channelStatus(c)}`} aria-selected={platform === c} onClick={() => { setPlatform(c); setSlotIndex(0); }}><Icon channel={c} /><small className={channelStatus(c) === "已完成" ? "tc-ready" : ""}>{channelStatus(c)}</small></button>)}</div>
      {previewSlots.length > 1 && <div className="tc-slots">{previewSlots.map((s, i) => <button key={s.key} aria-pressed={i === slotIndex} onClick={() => setSlotIndex(i)}>{s.name} · {s.ratio || `${s.width}:${s.height}`}</button>)}</div>}
      {preview?.upload_hint&&<p className="tc-copy-note">{preview.upload_hint}</p>}
      {preview?.file_url ? <><img className="tc-cover-image" style={{ aspectRatio: `${preview.width} / ${preview.height}` }} onError={() => setError("封面暂时无法显示，请重新读取，已保存结果仍保留")} src={preview.file_url} alt={`${channelNames[platform]}当前封面`} />{!slotReady(preview) && <p className="tc-warning">{(layoutDirty || personDirty) ? "当前修改尚未保存，封面仍为此前生成的版本。" : "封面文字或来源已变化，请更新此封面。"}</p>}</> : existingCover ? <><img className="tc-cover-image" src={(props.jobFile || productionFile)(existingCover)} alt="一键成片已生成封面" /><p className="tc-notice">已保存的通用封面</p></> : <div className="tc-empty">{activeBatch ? <><span className="tc-spinner" />{coverStatus}，完成后会显示在这里</> : form.channels.length ? "可上传一张封面应用到所选平台，也可生成封面。" : "请选择发布渠道"}</div>}
      {!activeBatch && missingChannels.length > 0 && <p className="tc-warning">缺少封面：{missingChannels.map(c => channelNames[c]).join("、")}</p>}
      <strong className="tc-preview-title">{previewCopy.title}</strong><p>{previewCopy.description}</p><small>{previewCopy.tags.map(t => "#" + t).join(" ")}</small>
      {allReady && <div className="tc-export"><FileDownloadLink fileUrl={workspaceApi.exportUrl(props.context.project_id)}>下载所选渠道的发布资料</FileDownloadLink></div>}
    </aside></div></details>
    <div className="tc-footer" role="status" aria-live="polite">{(copyJob || activeBatch) && <span className="tc-spinner" />}<span>{form.pending ? "原提交尚未确认，请恢复查询以避免重复生成。" : error ? "操作未完成，当前输入仍保留" : busy === "save" ? "正在保存…" : activeBatch || busy === "upload" ? coverStatus : copyJob ? "正在生成标题与简介" : ""}</span></div>
  </div>;
}
