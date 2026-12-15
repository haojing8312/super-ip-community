import { workflowSources, type WorkflowSourceKind } from "./workflow-source-choices";
import { mediaFileKey, importVideoSource, mediaExtensions, mediaFileIssue } from "./video-source-import";
import { listApprovedScripts, SavedScriptSelect } from "./SavedScriptSource";
import { useTemplateLibrary } from "./useTemplateLibrary";
import TemplateLibraryUpdate from "./TemplateLibraryUpdate";
import TemplateBrowser, { templateMismatch } from "./TemplateBrowser";
import { latestTemplateSelections } from "./template-library-selection";
import { PersonalTemplateImport } from "./PersonalTemplateImport";
import { isAuthenticationError } from "./feedback-policy";
import { useFeedbackNotice, useScopedError } from "./Notifications";
import LinkedMaterials from "./LinkedMaterials";
import { validMaterials } from "./material-library-api";
import { formatPoints, formatPointRange } from "./points";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, type CreationListItem, type CreationData, type VideoDownloadJob, type VideoSource } from "./api";
import { useLocalDraft } from "./localDraft";
import { useConfirmDialog } from "./ConfirmDialog";
import VoicePicker from "./generation/VoicePicker";
import AvatarSelection, { type AvatarType } from "./generation/AvatarSelection";
import { selectedCloudSpeechModel } from "./CloudSpeechModelSelect";
import SpeechControls from "./SpeechControls";
import NarrationControls, { narrationSpeechProfile } from "./NarrationControls";
import { assetFitsAspect, aspectName } from "./video-aspect";
import VideoModeControls from "./VideoModeControls";
import MediaPreview from "./MediaPreview";
import { CloudFeedback, useCloudProduction } from "./production/CloudProduction";
import useMediaExecution from "./useMediaExecution";
import { speechTextLength } from "./speech-controls";
import { productionApi, productionAssetFile, type ProductionAsset, type ProductionContext } from "./production-api";
import { initialProductionDraft, stableSignature } from "./production/types";
import { quickProductionApi, presetOptionsFromDraft, withPresetAiTemplate, type PresetOptions, type ProductionPreset } from "./quick-production-api";
import { editEffectsApi, type EditEffect } from "./edit-effects-api";
import { workflowAutomationApi, type AutomationInput, type AutomationIssue, type AutomationStarted, type AutomationEstimate } from "./workflow-automation-api";
import "./workflow-automation.css";
import "./workflow-automation-setup.css";
import "./video-mode-controls.css";
import { AvatarThumbnail } from "./production/AvatarPicker";
import AvatarQualityMode from "./AvatarQualityMode";
import { cloudOperationReady } from "./cloud-media-api";
import { AvatarShotsEditor } from "./generation/AvatarVideoComposer";
import { ProductionModal } from "./production/common";
import AssetImportDialog from "./production/AssetImportDialog";
import AvatarCreationDialog from "./generation/AvatarCreationDialog";
import { cloudGenerationActions } from "./cloud-user-copy";
import AudioWaveform from "./production/AudioWaveform";
import AvatarPreview from "./production/AvatarPreview";
import { applyWorkflowPreset, normalizeWorkflowSetupDraft, selectWorkflowVideoAspect, workflowTemplateCompatible, workflowVideoAspect, workflowVideoOptions, type WorkflowVideoAspect } from "./workflow-automation-setup-draft";
import { rewriteLengthDirection, rewriteLengthIssue, rewriteLengthLabel, rewriteLengthWords } from "./rewrite-length";
import WorkflowSourceScript, { type ScriptPreparation } from "./WorkflowSourceScript";
import { scheduledInstant } from "./workflow-automation-time";
import type { WorkflowDraftIdentity } from "./WorkflowAutomationEntry";
import RewriteModeControl, { readRewritePreference, saveRewritePreference, useRewriteProfile, type RewriteMode } from "./RewriteModeControl";
import ArticlePictures, { articleTemplate } from "./ArticlePictures";
import ArticleSourcePicker from "./ArticleSourcePicker";
import type { Article } from "./article-api";
import type { AutomationArticle } from "./workflow-automation-api";

const setupIcons = {
  points: new URL("./reference-clone/icons/database.svg", import.meta.url).href,
  play: new URL("./production/icons/play-circle.svg", import.meta.url).href,
  plus: new URL("./workflow-automation-icons/plus-circle.svg", import.meta.url).href,
  more: new URL("./workflow-automation-icons/three-dots.svg", import.meta.url).href,
  star: new URL("./workflow-automation-icons/star-fill.svg", import.meta.url).href,
  check: new URL("./workflow-automation-icons/check-circle-fill.svg", import.meta.url).href,
  link: new URL("./workflow-automation-icons/link-45deg.svg", import.meta.url).href,
  close: new URL("./workflow-automation-icons/x.svg", import.meta.url).href,
};
function SetupIcon({ name, className = "" }: { name: keyof typeof setupIcons; className?: string }) { return <img className={`wa-icon ${className}`} src={setupIcons[name]} alt="" aria-hidden="true" />; }

type SetupDraft = { materials?: import("./material-library-api").MaterialRef[]; sourceKind: WorkflowSourceKind; url: string; title: string; body: string; creationId: string; creationVersion: string;
  article?: AutomationArticle & { title: string; body: string; images: { id: string; caption: string }[] };
  task?: WorkflowDraftIdentity; submittedRunId?: string;
  startWhen?: "now" | "scheduled"; startAt?: string; startMissedPolicy?: "ask" | "catch_up";
  localMedia?: { filename: string; key: string; request: string };
  parsedSource?: { input: string; id: string; extractionRequest?: string };
  rewriteMode?: RewriteMode; product?: string; sellingPoints?: string; audience?: string;
  instructions: string; seconds: string; words?: string; lengthUnit?: "words" | "seconds"; lengthMode?: "source" | "custom"; presetId: string; options: PresetOptions; videoAspect?: WorkflowVideoAspect; aspectExplicit?: boolean; effectIds: string[]; primaryEffectId: string; editInstruction: string;
  publishMode: "generate_only" | "manual" | "automatic" | "scheduled"; accounts: string[]; scheduledAt: string; timezone: string; review: boolean;
  budget: string; expiryHours: string; modelCodes: string[]; pending?: AutomationInput };
const initial = (): SetupDraft => ({ sourceKind: "url", url: "", title: "", body: "", creationId: "", creationVersion: "", instructions: "", seconds: "", words: "", lengthUnit: "words", lengthMode: "source", presetId: "",
  options: presetOptionsFromDraft(initialProductionDraft({ project_id: "", creation: null, workspace: { version: 0, selected: {}, metadata: { title: "", description: "", tags: [], cover_lines: [] } }, jobs: [], assets: [], capabilities: {} } as ProductionContext)),
  videoAspect: "portrait", effectIds: [], primaryEffectId: "", editInstruction: "", publishMode: "generate_only", accounts: [], scheduledAt: "", timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  startWhen: "now", review: false, budget: "", expiryHours: "24", modelCodes: [] });
function validDraft(value: unknown): value is SetupDraft {
  const normalized = normalizeWorkflowSetupDraft(value);
  if (!normalized) return false;
  const item = normalized as SetupDraft;
  const valid = workflowSources.some(source => source.automatic === item.sourceKind) && ["generate_only", "manual", "automatic", "scheduled"].includes(item.publishMode)
    && (item.article === undefined || Boolean(item.article && typeof item.article.id === "string"
      && typeof item.article.sha256 === "string" && /^[0-9a-f]{64}$/.test(item.article.sha256)
      && typeof item.article.title === "string" && typeof item.article.body === "string"
      && Array.isArray(item.article.required_images) && item.article.required_images.every(id => typeof id === "string")
      && Array.isArray(item.article.images) && item.article.images.every(image => image && typeof image.id === "string" && typeof image.caption === "string")))
    && ["url", "title", "body", "creationId", "creationVersion", "instructions", "seconds", "presetId", "primaryEffectId", "editInstruction", "scheduledAt", "timezone", "budget", "expiryHours"].every(key => typeof item[key as keyof SetupDraft] === "string")
    && [item.accounts, item.effectIds, item.modelCodes].every(value => Array.isArray(value) && value.every(entry => typeof entry === "string")) && typeof item.review === "boolean"
    && Boolean(item.options?.narration && item.options?.avatar && item.options?.subtitles && item.options?.cover && item.options?.edit)
    && (item.lengthMode === undefined || item.lengthMode === "source" || item.lengthMode === "custom")
    && (item.words === undefined || typeof item.words === "string")
    && (item.lengthUnit === undefined || item.lengthUnit === "words" || item.lengthUnit === "seconds")
    && (item.rewriteMode === undefined || ["preserve", "persona", "business"].includes(item.rewriteMode))
    && [item.product, item.sellingPoints, item.audience].every(value => value === undefined || typeof value === "string")
    && (item.localMedia === undefined || Boolean(item.localMedia && typeof item.localMedia.filename === "string"
      && typeof item.localMedia.key === "string" && typeof item.localMedia.request === "string"))
    && (item.parsedSource === undefined || typeof item.parsedSource?.input === "string" && typeof item.parsedSource?.id === "string"
      && (item.parsedSource.extractionRequest === undefined || typeof item.parsedSource.extractionRequest === "string"))
    && (item.materials === undefined || validMaterials(item.materials))
    && (!item.pending || item.pending.schema_version === 2 && typeof item.pending.request_id === "string");
  // useLocalDraft validates a freshly parsed copy; preserve storage until an edit.
  if (valid) Object.assign(value as object, normalized);
  return valid;
}
function QuotePreview({ plan }: { plan: AutomationEstimate }) {
  const range = plan.points_range;
  if (!range) return <p className="wa-quote-note">暂时无法估算总报价。开始后将按各步实际用量结算。</p>;
  if (Number(range.max) === 0) return null;
  const total = range.min === range.max ? formatPoints(range.max) : formatPointRange(range.min + "–" + range.max);
  return <details className="wa-quote">
    <summary>预计报价 <strong>{total} 积分</strong></summary>
    {plan.stages.map(stage => {
      if (!stage.points || !Number(stage.points.split("–").at(-1))) return null;
      const [low, high] = stage.points.split("–");
      return <div key={stage.kind}><span>{stage.label}</span>
        <span>{low === high ? formatPoints(low) : formatPointRange(stage.points)}</span></div>;
    })}
    <p>仅含超级 IP API 制作步骤。预留和实扣可能不同，最终按实际用量结算。直连服务及工具账号另计。</p>
  </details>;
}
type SetupResource = "assets" | "effects" | "presets" | "scripts";
type ReadState = "loading" | "ready" | "error";
const initialReads = (): Record<SetupResource, ReadState> => ({ assets: "loading", effects: "loading", presets: "loading", scripts: "loading" });
const apiIssues = (reason: unknown) => reason instanceof ApiError ? (reason as ApiError & { issues?: AutomationIssue[] }).issues : undefined;
const resourceLabels: Record<SetupResource, string> = { assets: "声音与形象", effects: "剪辑效果", presets: "常用配置", scripts: "已保存稿件" };

export default function WorkflowAutomationSetup({ userId, active, onAuthError, onManual, onStarted, onClose, onSettings, onOpenProfile, task, draftKind, onDrafts, initialAspect, rowTitle, configurationOnly = false, batchHasUrls = false, onConfigure, configurationExtras, onBatch }: {
  initialAspect?: WorkflowVideoAspect; rowTitle?:string; batchHasUrls?: boolean; configurationOnly?: boolean; onConfigure?: (input: AutomationInput, aspect: WorkflowVideoAspect) => Promise<void>; configurationExtras?: import("react").ReactNode;
  task?: WorkflowDraftIdentity; draftKind?: string; onDrafts?: () => void; onBatch?: () => void;
  userId: string; active: boolean; onAuthError: (error: unknown) => void; onManual: (aspect: WorkflowVideoAspect) => void; onStarted: (result: AutomationStarted) => void; onClose: () => void; onSettings: () => void; onPublishingSettings?: () => void; onOpenProfile?: () => void;
}) {
  const draft = useLocalDraft<SetupDraft>({ userId, kind: draftKind || "workflow-automation-setup-v2", initialValue: () => ({ ...initial(), ...(initialAspect ? {videoAspect: initialAspect, aspectExplicit:true} : {}), task, rewriteMode: readRewritePreference(userId) }), validate: validDraft });
  useEffect(() => { if (task && draft.status.state === "empty") draft.update(previous => ({ ...previous, task })); }, [task?.id]);
  const profileState = useRewriteProfile(active, userId, onAuthError);
  const [preparedScript, setPreparedScript] = useState<ScriptPreparation | null>(null);
  const form = draft.value; const current = useRef(form); current.current = form;
  const mode = useMediaExecution(active, onAuthError);
  const templates = useTemplateLibrary(userId, active, onAuthError);
  const cloud = useCloudProduction(active && mode.ready && mode.execution === "cloud", onAuthError);
  const confirm = useConfirmDialog(active);
  const [assets, setAssets] = useState<ProductionAsset[]>([]), [effects, setEffects] = useState<EditEffect[]>([]), [presets, setPresets] = useState<ProductionPreset[]>([]);
  const [avatarType, setAvatarType] = useState<AvatarType>("avatar");
  const avatarTypeChosen = useRef(false);
  const [busy, setBusy] = useState(false), [error, setError] = useScopedError();
  const [reads, setReads] = useState(initialReads);
  const resourcesOwner = useRef(userId);
  const readEpoch = useRef(0), readRequests = useRef(new Set<SetupResource>());
  const loading = reads.assets === "loading";
  const [issues, setIssues] = useState<AutomationIssue[]>([]);
  const [savedScripts, setSavedScripts] = useState<CreationListItem[]>([]);
  const [scriptError, setScriptError] = useScopedError();
  const [scriptReload, setScriptReload] = useState(0);
  const [scriptPreview, setScriptPreview] = useState<CreationData | null>(null), [scriptLoading, setScriptLoading] = useState(false);
  const assetError = reads.assets === "error" ? "声音与形象读取失败，请重试。" : "";
  const [shotsOpen, setShotsOpen] = useState(false);
  const [adding, setAdding] = useState<"voice" | AvatarType | null>(null);
  const [chooser, setChooser] = useState<"voice" | "avatar" | "effects" | "settings" | "save" | "length" | null>(null);
  const [avatarPreview, setAvatarPreview] = useState<ProductionAsset | null>(null);
  const [sourcePreviewOpen, setSourcePreviewOpen] = useState(false);
  const [recentVoices, setRecentVoices] = useState<string[]>([]);
  const [savingPreset, setSavingPreset] = useState(false), [presetFeedback, setPresetFeedback] = useFeedbackNotice(active);
  const [sourceParsing, setSourceParsing] = useState(false), [sourceParseError, setSourceParseError] = useScopedError(), [sourceStage, setSourceStage] = useState("");
  const [parsedSource, setParsedSource] = useState<{ input: string; source: VideoSource } | null>(null);
  const sourceController = useRef<AbortController | null>(null);
  const mediaInput = useRef<HTMLInputElement>(null);
  const localFile = useRef<File | null>(null);
  const videoInput = form.localMedia ? `file:${form.localMedia.request}` : form.url;
  function pickMedia(file?: File) {
    if (!file || sourceParsing || locked || scriptPreparation?.busy) return;
    const issue = mediaFileIssue(file);
    if (issue) { setSourceParseError(issue); return; }
    localFile.current = file;
    setSourceParseError("");
    const key = mediaFileKey(file);
    const request = form.localMedia?.key === key && !parsedSource ? form.localMedia.request : crypto.randomUUID();
    change("localMedia", { filename: file.name, key, request });
  }
  const sourceAction = useRef<AbortController | null>(null);
  const voicePlayer = useRef<HTMLDivElement>(null);
  const [estimate, setEstimate] = useState<import("./workflow-automation-api").AutomationEstimate | null>(null);
  const [estimating, setEstimating] = useState(false), [estimateError, setEstimateError] = useScopedError();
  const [cancelledEstimate, setCancelledEstimate] = useState("");
  const estimateRequest = useRef(0);
  const claimedEstimate = useRef<string | null>(null);
  const startPreparation = useRef<AbortController | null>(null);
  const submissionScope = useRef<{ owner: string; signature: string; sourceReady: boolean } | null>(null);
  const activeRef = useRef(active); activeRef.current = active;
  const [presetName, setPresetName] = useState("");
  const alive = useRef(true), submitting = useRef(false), presetRequests = useRef(new Map<string, { id: string; preset?: ProductionPreset }>());
  const ownerRef = useRef(userId); ownerRef.current = userId;
  const container = useRef<HTMLElement>(null);
  useEffect(() => { if (!active) { setChooser(null); setAvatarPreview(null); } }, [active, userId]);
  useEffect(() => {
    try { const value: unknown = JSON.parse(localStorage.getItem(`superip.workflow.voices:${userId}`) || "[]"); setRecentVoices(Array.isArray(value) ? value.filter((item): item is string => typeof item === "string").slice(0, 6) : []); } catch { setRecentVoices([]); }
  }, [userId]);
  useEffect(() => { const media = [...(container.current?.querySelectorAll<HTMLMediaElement>("audio,video") || [])]; if (!active) media.forEach(item => item.pause()); return () => media.forEach(item => item.pause()); }, [active, form.options.narration.voice_id]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    sourceController.current?.abort(); setSourceParsing(false); setSourceParseError(""); setParsedSource(null); setSourcePreviewOpen(false);
    const saved = current.current.parsedSource;
    if (!active || form.sourceKind !== "url" || saved?.input !== videoInput) return;
    const controller = new AbortController(); sourceController.current = controller;
    setSourceParsing(true); setSourceStage("正在读取上次的内容…");
    void api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(saved.id)}`, { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) setParsedSource({ input: saved.input, source: result.source });
    }).catch(reason => { if (!controller.signal.aborted) { setSourceParseError(reason instanceof Error ? reason : "请重新解析内容。"); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); } })
      .finally(() => { if (!controller.signal.aborted) setSourceParsing(false); });
    return () => controller.abort();
  }, [active, userId, form.sourceKind, videoInput]);
  useEffect(() => { if (!active) startPreparation.current?.abort(); return () => startPreparation.current?.abort(); }, [active, userId]);
  async function readResource(key: SetupResource, epoch = readEpoch.current) {
    if (!activeRef.current || epoch !== readEpoch.current || readRequests.current.has(key)) return;
    const owner = userId;
    readRequests.current.add(key);
    setReads(previous => ({ ...previous, [key]: "loading" }));
    const isCurrent = () => alive.current && activeRef.current && owner === ownerRef.current && epoch === readEpoch.current;
    try {
      if (key === "assets") { const result = await productionApi.assets(); if (isCurrent()) setAssets(result.items); }
      if (key === "effects") { const result = await templates.read(); if (isCurrent()) {
        const items = result.items.filter(item => item.catalog_ready !== false && (item.imported || item.preview_url) && (item.family === "legacy" || item.sample_kind === "native"));
        setEffects(items);
        draft.update(previous => {
          if (previous.pending || previous.options.ai_edit?.effect_id === previous.primaryEffectId) return previous;
          const compatible = items.filter(item => workflowTemplateCompatible(item, previous));
          const ids = latestTemplateSelections(previous.effectIds, compatible).filter(id => compatible.some(item => item.id === id));
          const primary = latestTemplateSelections([previous.primaryEffectId], compatible).find(id => ids.includes(id)) || "";
          return ids.some((id,index) => id !== previous.effectIds[index]) || primary !== previous.primaryEffectId ? {...previous,effectIds:ids,primaryEffectId:primary} : previous;
        });
      } }
      if (key === "presets") { const result = await quickProductionApi.presets(); if (isCurrent()) setPresets(result.items.filter(item => !item.archived)); }
      if (key === "scripts") { const result = await listApprovedScripts(); if (isCurrent()) setSavedScripts(result); }
      if (isCurrent()) setReads(previous => ({ ...previous, [key]: "ready" }));
    } catch (reason) {
      if (isCurrent()) { setReads(previous => ({ ...previous, [key]: "error" })); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); }
    } finally { if (epoch === readEpoch.current) readRequests.current.delete(key); }
  }
  useEffect(() => {
    if (!active || !templates.items) return;
    const items = templates.items.filter(item => item.catalog_ready !== false && (item.imported || item.preview_url) && (item.family === "legacy" || item.sample_kind === "native"));
    setEffects(items);
    setReads(previous => ({ ...previous, effects: "ready" }));
    draft.update(previous => {
      if (previous.pending || previous.options.ai_edit?.effect_id === previous.primaryEffectId) return previous;
      const compatible = items.filter(item => workflowTemplateCompatible(item, previous));
      const ids = latestTemplateSelections(previous.effectIds, compatible).filter(id => compatible.some(item => item.id === id));
      const primary = latestTemplateSelections([previous.primaryEffectId], compatible).find(id => ids.includes(id)) || "";
      return ids.some((id,index) => id !== previous.effectIds[index]) || primary !== previous.primaryEffectId ? {...previous,effectIds:ids,primaryEffectId:primary} : previous;
    });
  }, [active, templates.items]);
  useEffect(() => {
    const epoch = ++readEpoch.current;
    submitting.current = false; setBusy(false);
    readRequests.current.clear(); setReads(initialReads());
    if (resourcesOwner.current !== userId) { resourcesOwner.current = userId; setAssets([]); setEffects([]); setPresets([]); setSavedScripts([]); }
    if (active) for (const key of Object.keys(resourceLabels) as SetupResource[]) void readResource(key, epoch);
    return () => { ++readEpoch.current; readRequests.current.clear(); };
  }, [active, userId]);
  function readNotice(key: SetupResource) {
    if (key === "effects" && (templates.checking || templates.updateError)) return null;
    return reads[key] === "ready" ? null : <p data-resource={key} className={reads[key] === "error" ? "wa-error" : "wa-muted"} role={reads[key] === "error" ? "alert" : "status"}>{reads[key] === "loading" ? `正在读取${resourceLabels[key]}…` : `${resourceLabels[key]}读取失败，请重试。`}{reads[key] === "error" && <button type="button" className="text-button" onClick={() => void readResource(key)}>重新读取{resourceLabels[key]}</button>}</p>;
  }
  useEffect(() => {
    if (!active || form.sourceKind !== "creation" || !form.creationId) { setScriptPreview(null); setScriptLoading(false); setScriptError(""); return; }
    const controller = new AbortController(); setScriptLoading(true); setScriptError(""); setScriptPreview(null);
    void api<{ creation: CreationData }>(`/creations/${encodeURIComponent(form.creationId)}`, { signal: controller.signal }).then(result => {
      if (controller.signal.aborted) return;
      setScriptPreview(result.creation);

    }).catch(reason => { if (!controller.signal.aborted) { setScriptPreview(null); setScriptError("所选稿件暂时无法读取，请重新选择或粘贴完整稿件。"); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); } }).finally(() => { if (!controller.signal.aborted) setScriptLoading(false); });
    return () => controller.abort();
  }, [active, userId, form.sourceKind, form.creationId, scriptReload]);
  useEffect(() => { const selected = assets.find(item => item.id === form.options.avatar.avatar_id); if (selected?.kind === "avatar_image" || selected?.kind === "avatar") setAvatarType(selected.kind); else if (!avatarTypeChosen.current && !form.options.avatar.avatar_id && assets.some(item => item.kind === "avatar_image") && !assets.some(item => item.kind === "avatar")) setAvatarType("avatar_image"); }, [assets, form.options.avatar.avatar_id]);
  const model = selectedCloudSpeechModel(cloud.context, form.options.narration.model_code || "provider-default");
  const speech = narrationSpeechProfile(cloud.context, mode.execution, form.options.narration.model_code);
  useEffect(() => {
    if (!form.pending && mode.execution === "cloud" && cloud.context && avatarType === "avatar_image" && form.options.avatar.quality === undefined)
      draft.update(previous => ({ ...previous, options: { ...previous.options, avatar: { ...previous.options.avatar, quality: "economy" } } }));
  }, [mode.execution, !!cloud.context, avatarType, form.options.avatar.quality]);
  const scriptPreparation = form.sourceKind === "url" && parsedSource?.input === videoInput && preparedScript?.sourceId === parsedSource.source.id ? preparedScript : null;
  const sourceBody = scriptPreparation?.source?.kind === "text" ? scriptPreparation.source.body : form.sourceKind === "creation" ? scriptPreview?.current_draft?.body || "" : form.sourceKind === "article" ? form.article?.body || "" : form.body;
  const textCount = speechTextLength(sourceBody), textLimit = mode.execution === "cloud" && cloud.context ? model.speech.max_text_length : undefined;
  const textTooLong = (form.sourceKind !== "url" || !!scriptPreparation?.source) && textLimit != null && textCount > textLimit;
  const sourceReady = form.sourceKind !== "url" || parsedSource?.input === videoInput && !!scriptPreparation?.source && !scriptPreparation.busy && !scriptPreparation.issue;
  const legacyLengthNeedsChoice = !form.pending && form.sourceKind === "url" && form.lengthMode === undefined && Boolean(form.seconds);
  const selectedVoice = assets.find(item => item.id === form.options.narration.voice_id && item.available !== false);
  const readyVoice = cloud.context?.voices.some(item => item.voice_asset_id === form.options.narration.voice_id && item.status === "ready");
  const needsVoicePreparation = mode.execution === "cloud" && Boolean(cloud.context) && model.requires_voice_clone && Boolean(selectedVoice) && !readyVoice;
  const cloningVoice = cloud.context?.jobs.some(item => item.operation === "voice_clone" && ["queued", "submitting", "running", "reconciliation_required"].includes(item.status));
  const voiceState = `${mode.execution}:${Boolean(cloud.context)}:${cloud.unavailable}:${model.enabled}:${needsVoicePreparation}:${cloud.uncertain}`;
  const locked = busy || Boolean(form.pending) || mode.execution === "cloud" && (cloud.busy || cloud.uncertain) || draft.status.state === "conflict" || draft.status.state === "error";
  function change<K extends keyof SetupDraft>(key: K, value: SetupDraft[K]) { setIssues([]); setEstimate(null); return draft.update(previous => ({ ...previous, [key]: value })); }
  const pictureEffect = effects.find(articleTemplate);
  const pictureMode = workflowVideoAspect(form) === "landscape" && form.options.avatar.mode === "narration";
  const picturesCompatible = pictureMode && !!pictureEffect && form.effectIds.length === 1
    && form.effectIds[0] === pictureEffect.id && form.primaryEffectId === pictureEffect.id;
  async function switchPictureTemplate() {
    if (locked || !pictureEffect) return;
    if (pictureMode) { await chooseEffect(pictureEffect); return; }
    if (!await confirm({ title: "切换到图文讲解？",
      message: "将使用 16:9 横屏、无数字人和「现代图文 · 口播讲解」。稿件、声音和已选图片会保留。",
      confirmLabel: "切换设置", cancelLabel: "保留当前设置" })) return;
    if (current.current === form && activeRef.current && alive.current) await chooseEffect(pictureEffect, true);
  }
  function selectSource(kind: SetupDraft["sourceKind"]) {
    if (kind !== "article" || form.article || form.sourceKind === kind) { change("sourceKind", kind); return; }
    setIssues([]); setEstimate(null);
    draft.update(previous => selectWorkflowVideoAspect({
      ...previous, sourceKind: kind, options: { ...previous.options, avatar: { ...previous.options.avatar, mode: "narration" } },
    }, previous.aspectExplicit ? workflowVideoAspect(previous) : "landscape", effects));
  }
  function useArticle(article: Article) {
    const snapshot = article.snapshot;
    if (!snapshot?.complete) return;
    setIssues([]); setEstimate(null);
    const pictures = new Map<string, { id: string; caption: string }>();
    for (const media of snapshot.media) {
      const id = media.material?.id;
      if (media.kind === "image" && id && !pictures.has(id)) pictures.set(id, { id, caption: media.caption || "" });
    }
    const images = [...pictures.values()];
    draft.update(previous => {
      if (previous.article?.id === article.id && previous.article.sha256 === snapshot.sha256)
        return { ...previous, article: { ...previous.article, images } };
      return { ...previous, article: { id: article.id, sha256: snapshot.sha256,
        title: snapshot.title.slice(0, 300) || "网页文章", body: snapshot.text, required_images: [], images } };
    });
  }
  function setOptions(options: PresetOptions) { change("options", options); }
  function setLength(seconds: string) { setEstimate(null); draft.update(previous => ({ ...previous, seconds, lengthMode: seconds ? "custom" : "source" })); }
  function setWords(words: string) { setEstimate(null); draft.update(previous => ({ ...previous, words, lengthMode: words ? "custom" : "source" })); }
  function setLengthUnit(lengthUnit: "words" | "seconds") { setEstimate(null); draft.update(previous => ({ ...previous, lengthUnit, lengthMode: (lengthUnit === "words" ? previous.words : previous.seconds) ? "custom" : "source" })); }
  function focusIssue(field: string) {
    const section = field.startsWith("direction") ? "source" : field.startsWith("preset.options.avatar") ? "avatar" : field.startsWith("preset") ? "voice" : field.split(".")[0];
    const target = field.startsWith("direction") ? "direction.rewrite_mode" : null;
    // A failed async check releases the fieldset before the next frame.
    requestAnimationFrame(() => {
      if (!activeRef.current) return;
      const panel = container.current?.querySelector<HTMLElement>(`[data-setup-field="${section}"]`);
      const element = (section === "start" ? panel?.querySelector<HTMLElement>('input[type="datetime-local"]:not(:disabled)') : null)
        || (target ? panel?.querySelector<HTMLElement>(`[data-setup-target="${target}"]:not(:disabled)`) : null)
        || panel?.querySelector<HTMLElement>("input:not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not(:disabled)");
      element?.focus(); (element || panel)?.scrollIntoView({ block: "center" });
    });
  }
  function startSchedule(before: SetupDraft): NonNullable<AutomationInput["schedule"]> {
    if (before.startWhen !== "scheduled") return { mode: "now" };
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const at = scheduledInstant(before.startAt || "", zone);
    if (new Date(at).getTime() <= Date.now()) throw new Error("请选择未来的开始时间。");
    return { mode: "scheduled", scheduled_at: at, timezone: zone, missed_policy: before.startMissedPolicy || "ask" };
  }
  function configurationIssues(before: SetupDraft): AutomationIssue[] {
    const result: AutomationIssue[] = [];
    const add = (field: string, message: string) => result.push({ field, code: "configuration_required", message });
    const requireRead = (key: SetupResource, field: string) => { if (reads[key] !== "ready") { add(field, reads[key] === "loading" ? `正在读取${resourceLabels[key]}，请稍候。` : `请重新读取${resourceLabels[key]}后继续。`); return false; } return true; };
    if (!configurationOnly) {
    try { startSchedule(before); } catch (reason) { add("start", reason instanceof Error ? reason.message : "请选择完整的开始时间。"); }
    if (before.sourceKind === "url") {
      if (scriptPreparation?.busy) add("source", "正在处理文案，请等待完成或停止后继续。");
      if (scriptPreparation?.issue) add("source", scriptPreparation.issue);
      if (!before.localMedia && !before.url.trim()) add("source", "请粘贴视频链接或整段分享文案。");
      else if (!sourceReady) add("source", "请先点击“解析内容”提取文字稿。");
    } else if (before.sourceKind === "text" || before.sourceKind === "article") {
      if (before.sourceKind === "article" && !before.article) add("source", "请先读取网页并点击“使用这篇文章”。");
      const manuscript = before.sourceKind === "article" ? before.article : before;
      if (manuscript && !manuscript.title.trim()) add("source", "请填写稿件标题。");
      if (manuscript && !manuscript.body.trim()) add("source", "请填写完整讲解稿。");
      if (manuscript && manuscript.body.length > 30000) add("source", "一次最多制作 30000 字，请缩短本次讲解稿。");
    } else if (requireRead("scripts", "source")) {
      if (!before.creationId) add("source", "请选择已保存的稿件。");
      else if (!savedScripts.some(item => item.id === before.creationId) || !scriptPreview?.current_draft || scriptLoading || scriptPreview.id !== before.creationId || String(scriptPreview.version) !== before.creationVersion) add("source", scriptError || "所选稿件暂不可用，请重新选择或粘贴完整稿件。");
    }
    if (textTooLong) add("source", `当前稿件 ${textCount} 字，本次配音最多可提交 ${textLimit} 字，请修改后再开始。`);
    }
    if (!mode.ready) add("voice", "请先读取制作配置，或到制作设置中检查。");
    if (configurationOnly && batchHasUrls) {
      if (before.rewriteMode==='persona' && (profileState.status!=='ready'||!profileState.profile)) add('direction','请先保存我的人设，或选择保留原意改写。');
      if (before.rewriteMode==='business' && !(before.product?.trim()||before.sellingPoints?.trim())) add('direction','请填写本次产品或业务事实。');
      if (rewriteLengthIssue(before)) add('direction',rewriteLengthIssue(before));
    }
    if (requireRead("assets", "voice")) {
      if (!assets.some(asset => asset.id === before.options.narration.voice_id && asset.kind === "voice" && asset.available !== false)) add("voice", before.options.narration.voice_id ? "之前选择的声音暂不可用，请重新选择。" : "请选择本次使用的声音。");
      if (before.options.avatar.mode !== "narration" && !assets.some(asset => asset.id === before.options.avatar.avatar_id && assetFitsAspect(asset, workflowVideoAspect(before)) && ["avatar", "avatar_image"].includes(asset.kind) && asset.available !== false)) add("avatar", before.options.avatar.avatar_id ? "之前选择的形象暂不可用，请重新选择。" : "请选择本次使用的形象。");
    }
    if (mode.execution === "cloud" && !cloud.context) add("voice", cloud.unavailable ? "暂时无法读取声音模型，请重新加载后继续。" : "正在读取声音模型，请稍候。");
    if (needsVoicePreparation) add("voice", "所选模型需要先克隆这个声音，请完成克隆后开始制作。");
    if (mode.execution === "cloud" && cloud.context && !model.enabled) add("voice", model.unavailable_reason || "所选声音模型暂不可用，请选择其他模型。");
    if (mode.execution === "cloud" && cloud.busy) add("voice", "声音任务正在处理中，请完成后继续。");
    if (mode.execution === "cloud" && cloud.uncertain) add("voice", "请先确认当前声音任务的结果后继续。");
    if (before.options.avatar.mode !== "narration" && mode.execution === "local" && avatarType === "avatar_image") add("avatar", "本机生成需要视频形象，请重新选择。");
    if (before.options.avatar.mode !== "narration" && mode.execution === "cloud" && cloud.context && avatarType === "avatar_image" && before.options.avatar.quality !== "advanced" && !cloudOperationReady(cloud.context, "economy_avatar")) add("avatar", "普通版暂不可用，可选择高级版或稍后重试。");
    if (requireRead("effects", "editing")) {
      if (before.effectIds.length !== 1 || before.effectIds[0] !== before.primaryEffectId) add("editing", "请选择一种剪辑效果；多个版本请使用逐步制作。");
      else if (before.effectIds.some(id => !effects.some(effect => effect.id === id && effect.available && workflowTemplateCompatible(effect, before)))) add("editing", "之前选择的剪辑效果与本次画幅或画面方式不匹配，请重新选择。");
      if (!configurationOnly && before.sourceKind === "article" && before.article?.required_images.length
        && (!pictureEffect || before.primaryEffectId !== pictureEffect.id || workflowVideoAspect(before) !== "landscape"
          || before.options.avatar.mode !== "narration" || before.article.required_images.some(id => !before.article!.images.some(item => item.id === id))))
        add("editing", "指定画面需要选用「现代图文 · 口播讲解」横屏版，也可取消指定画面。");
    }
    return result;
  }
  useEffect(() => {
    if (!active) return;
    setIssues(previous => {
      if (!previous.some(issue => issue.code === "configuration_required")) return previous;
      const remaining = configurationIssues(form);
      const next = previous.filter(issue => issue.code !== "configuration_required"
        || remaining.some(currentIssue => currentIssue.field === issue.field && currentIssue.message === issue.message));
      return next.length === previous.length ? previous : next;
    });
  }, [active, userId, form, reads, assets, effects, mode.ready, mode.execution, cloud.context, cloud.unavailable, cloud.busy, cloud.uncertain, sourceReady, scriptLoading, scriptPreview, scriptError, avatarType]);
  const prepared = useRef<{ signature: string; input: AutomationInput } | null>(null);
  useEffect(() => { prepared.current = null; presetRequests.current.clear(); avatarTypeChosen.current = false; setAdding(null); setShotsOpen(false); }, [userId]);
  const inputSignature = (before: SetupDraft) => stableSignature({ form: before, execution: mode.execution, preparedScript: scriptPreparation?.source,
    profileVersion: before.sourceKind === "url" && (before.rewriteMode === "persona" || before.rewriteMode === "business") ? profileState.profile?.version || 0 : null });
  async function prepareInput(before: SetupDraft) {
    const invalid = configurationIssues(before);
    if (invalid.length) throw new Error(invalid[0].message);
    const owner = userId, epoch = readEpoch.current;
    const signature = inputSignature(before);
    if (prepared.current?.signature === signature) return structuredClone(prepared.current.input);
      const options = workflowVideoOptions(before);
      const presetSignature = stableSignature(options);
      const optionsSignature = presetSignature;
      let preset = presets.find(item => item.id === before.presetId && stableSignature(item.options) === optionsSignature && item.available);
      if (!preset) {
        if (!presetRequests.current.has(presetSignature)) presetRequests.current.set(presetSignature, { id: crypto.randomUUID() });
        const request = presetRequests.current.get(presetSignature)!;
        preset = request.preset;
        if (!preset) { const result = await quickProductionApi.createPreset({ request_id: request.id, name: "本次制作方案", scope: "task", options }); preset = result.preset; request.preset = preset; }
      }
      const article = before.sourceKind === "article" ? before.article : undefined;
      const source: AutomationInput["source"] = configurationOnly ? { kind: "text", title: "本批内容", body: "本批内容" }
        : before.sourceKind === "url" ? scriptPreparation?.source || { kind: "url", url: before.url.trim() }
        : before.sourceKind === "creation" ? { kind: "creation", creation_id: before.creationId.trim(), expected_version: Number(before.creationVersion) }
        : article ? { kind: "text", title: article.title.trim(), body: article.body, article: { id: article.id, sha256: article.sha256, required_images: article.required_images } }
        : { kind: "text", title: before.title.trim(), body: before.body };
      const rewrite: Partial<AutomationInput["direction"]> = source.kind === "url" || configurationOnly && batchHasUrls ? {
        rewrite_mode: before.rewriteMode || "preserve",
        ...(before.rewriteMode === "persona" || before.rewriteMode === "business" ? { expected_profile_version: profileState.profile?.version || 0, audience: before.audience || "" } : {}),
        ...(before.rewriteMode === "business" ? { product: before.product || "", selling_points: before.sellingPoints || "" } : {}),
      } : {};
      const input: AutomationInput = { schema_version: 2, fee_policy: "automatic", request_id: crypto.randomUUID(), ...(task ? { draft_id: task.id } : {}), source, direction: { ...rewrite, instructions: source.kind === "url" || configurationOnly && batchHasUrls ? before.instructions : "", ...(source.kind === "url" || configurationOnly && batchHasUrls ? rewriteLengthDirection(before) : { length_mode: "source" as const }) }, preset: { id: preset.id, version: preset.version }, execution: mode.execution,
        editing: { effect_ids: before.effectIds, primary_effect_id: before.primaryEffectId, instruction: before.editInstruction, materials: before.materials || [] },
        ...(!configurationOnly ? { schedule: startSchedule(before) } : {}),
        publishing: { mode: "generate_only", accounts: [], review_before_publish: false },
        authorization: { adopt_generated: true, submission_budget_points: "0", expires_at: new Date(Date.now() + 24 * 3600000).toISOString(), allowed_model_codes: before.modelCodes, allowed_operations: [], default_model_policy: "service_default_explicit", first_attempts: 1, publish_scope: false } };
    if (owner === ownerRef.current && epoch === readEpoch.current && activeRef.current) prepared.current = { signature, input };
    return structuredClone(input);
  }
  const estimateSignature = stableSignature({ form, execution: mode.execution, preparedScript: scriptPreparation });
  const submissionSignature = stableSignature({ form: { ...form, pending: undefined }, execution: mode.execution, preparedScript: scriptPreparation });
  useEffect(() => {
    const scope = submissionScope.current;
    if (submitting.current && scope && (!active || scope.owner !== userId || scope.signature !== submissionSignature || scope.sourceReady !== sourceReady)) {
      ++estimateRequest.current;
      startPreparation.current?.abort();
    }
  }, [active, userId, submissionSignature, sourceReady]);
  useEffect(() => {
    // Optional lists may finish loading while the user confirms a prepared task.
    // Only changes to the submission's own scope may invalidate that task.
    if (submitting.current || busy) return;
    const sequence = ++estimateRequest.current;
    setEstimate(null); setEstimateError(""); setEstimating(false);
    if (configurationOnly || !active || busy || cancelledEstimate === estimateSignature || form.pending || configurationIssues(form).length) return;
    const controller = new AbortController();
    let poll: ReturnType<typeof setTimeout> | undefined;
    let estimateId: string | undefined;
    const owner = userId, epoch = readEpoch.current;
    const isCurrent = () => alive.current && activeRef.current && owner === ownerRef.current && epoch === readEpoch.current && !controller.signal.aborted && sequence === estimateRequest.current;
    async function readPlan() {
      if (!isCurrent()) return;
      setEstimating(true);
      try {
        const input = await prepareInput(structuredClone(form));
        if (!isCurrent()) { if (prepared.current?.signature === inputSignature(form) && !submitting.current) prepared.current = null; return; }
        const apply = (plan: import("./workflow-automation-api").AutomationEstimate) => {
          if (!isCurrent()) { if (claimedEstimate.current !== plan.estimate_id) void workflowAutomationApi.cancelEstimate(plan.estimate_id).catch(() => undefined); return; }
          estimateId = plan.estimate_id; setEstimate(plan);
          setEstimateError(plan.status === "blocked" ? plan.issues[0]?.message || plan.notices[0] || "" : "");
          if (plan.status === "preparing") poll = setTimeout(() => { void workflowAutomationApi.readEstimate(plan.estimate_id, controller.signal).then(apply).catch(fail); }, 1500);
          else setEstimating(false);
        };
        const fail = (reason: unknown) => { if (isCurrent()) { setEstimating(false); setEstimateError(reason instanceof Error ? reason : ""); const returnedIssues = apiIssues(reason); if (returnedIssues?.length) setIssues(returnedIssues); } };
        apply(await workflowAutomationApi.estimate(input, controller.signal));
      } catch (reason) { if (isCurrent()) { setEstimating(false); setEstimateError(reason instanceof Error ? reason : ""); const returnedIssues = apiIssues(reason); if (returnedIssues?.length) setIssues(returnedIssues); } }
    }
    const timer = setTimeout(() => void readPlan(), 700);
    return () => {
      controller.abort(); clearTimeout(timer); if (poll) clearTimeout(poll);
      if (claimedEstimate.current !== estimateId && !submitting.current) {
        if (prepared.current?.signature === inputSignature(form)) prepared.current = null;
        if (estimateId) void workflowAutomationApi.cancelEstimate(estimateId).catch(() => undefined);
      }
    };
  }, [active, userId, sourceReady, estimateSignature, voiceState, cancelledEstimate, reads, mode.ready, scriptLoading, scriptPreview?.version, assets, effects, profileState.status, profileState.profile?.version]);
  async function start(event: FormEvent) {
    event.preventDefault();
    const trigger = (event.nativeEvent as SubmitEvent).submitter;
    if (!(trigger instanceof HTMLButtonElement) || trigger.dataset.workflowStart !== "true") return;
    if (submitting.current || busy || estimating && !form.pending) return;
    claimedEstimate.current = estimate?.ready ? estimate.estimate_id : null;
    const sequence = ++estimateRequest.current;
    const controller = new AbortController(); startPreparation.current = controller;
    const owner = userId, epoch = readEpoch.current;
    submissionScope.current = { owner, signature: submissionSignature, sourceReady };
    submitting.current = true; setBusy(true); setError(""); setEstimateError(""); setIssues([]);
    try {
      if (form.pending) { const result = await workflowAutomationApi.start(form.pending); if (alive.current && activeRef.current && owner === ownerRef.current && epoch === readEpoch.current) { draft.update(previous => ({ ...previous, pending: undefined, submittedRunId: result.run.id })); onStarted(result); } return; }
      const before = structuredClone(form);
      const invalid = configurationIssues(before);
      if (invalid.length) { setIssues(invalid); focusIssue(invalid[0].field); return; }
      const input = await prepareInput(before);
      if (controller.signal.aborted || owner!==ownerRef.current || epoch!==readEpoch.current || !activeRef.current) return;
      if (configurationOnly && onConfigure) { await onConfigure(input, workflowVideoAspect(before)); return; }
      if (controller.signal.aborted || owner !== ownerRef.current || epoch !== readEpoch.current || !activeRef.current) return;
      let plan = estimate && estimate.ready && prepared.current?.signature === inputSignature(before) ? estimate : await workflowAutomationApi.estimate(input, controller.signal);
      while (plan.status === "preparing" && alive.current && activeRef.current && sequence === estimateRequest.current) {
        await new Promise(resolve => setTimeout(resolve, 1500));
        plan = await workflowAutomationApi.readEstimate(plan.estimate_id, controller.signal);
      }
      if (!alive.current || !activeRef.current || sequence !== estimateRequest.current || stableSignature(current.current) !== stableSignature(before)) { if (plan.status === "preparing") void workflowAutomationApi.cancelEstimate(plan.estimate_id).catch(() => undefined); return; }
      setEstimate(plan);
      if (!plan.ready || !plan.authorization) { setIssues(plan.issues); focusIssue(plan.issues[0]?.field || "source"); setEstimateError(plan.issues[0]?.message || "请检查本次配置后开始制作。"); return; }
      input.authorization = plan.authorization;
      input.estimate_id = plan.estimate_id;
      const check = await workflowAutomationApi.preflight(input, controller.signal);
      if (!check.ready) { prepared.current = null; claimedEstimate.current = null; setEstimate(null); setIssues(check.issues); focusIssue(check.issues[0]?.field || "source"); return; }
      if (controller.signal.aborted || !alive.current || !activeRef.current || sequence !== estimateRequest.current || stableSignature(current.current) !== stableSignature(before)) return;
      if (!draft.update(previous => ({ ...previous, pending: input }))) throw new Error("本次提交信息暂时无法保存，请重试。");
      const result = await workflowAutomationApi.start(input);
      if (alive.current && activeRef.current && owner === ownerRef.current && epoch === readEpoch.current) { draft.update(previous => ({ ...previous, pending: undefined, submittedRunId: result.run.id })); onStarted(result); }
    } catch (reason) {
      if (controller.signal.aborted || owner !== ownerRef.current || epoch !== readEpoch.current) return;
      if (!current.current.pending && reason instanceof ApiError && ["estimate_expired", "estimate_scope_changed", "estimate_used", "estimate_not_found"].includes(reason.code)) { prepared.current = null; claimedEstimate.current = null; setEstimate(null); }
      const returnedIssues = apiIssues(reason);
      if (returnedIssues?.length) { setIssues(returnedIssues); focusIssue(returnedIssues[0].field); }
      if (alive.current) { setError(reason instanceof Error ? reason : "本次任务暂时无法开始，请重试。"); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); }
    } finally { if (owner === ownerRef.current && epoch === readEpoch.current) { startPreparation.current = null; submissionScope.current = null; submitting.current = false; if (!current.current.pending) claimedEstimate.current = null; if (alive.current) setBusy(false); } }
  }
  const selectedAvatar = assets.find(item => item.id === form.options.avatar.avatar_id && assetFitsAspect(item, workflowVideoAspect(form)) && item.available !== false);
  async function useImported(asset: ProductionAsset) {
    const owner = userId, epoch = readEpoch.current;
    const result = await productionApi.assets();
    if (!alive.current || !activeRef.current || owner !== ownerRef.current || epoch !== readEpoch.current) return;
    setAssets(result.items); setReads(previous => ({ ...previous, assets: "ready" }));
    if (!result.items.some(item => item.id === asset.id && item.kind === asset.kind)) throw new Error("素材已保存，暂时无法读取，请刷新后选择。");
    setAdding(null); setChooser(null);
    if (asset.kind === "voice") setOptions({ ...current.current.options, narration: { ...current.current.options.narration, voice_id: asset.id } });
    else { setAvatarType(asset.kind as AvatarType); setOptions({ ...current.current.options, avatar: { ...current.current.options.avatar, avatar_id: asset.id, shots: undefined } }); }
  }
  function cancelPreparation() {
    ++estimateRequest.current;
    startPreparation.current?.abort();
    prepared.current = null;
    claimedEstimate.current = null;
    setCancelledEstimate(estimateSignature); setEstimating(false);
    if (estimate) void workflowAutomationApi.cancelEstimate(estimate.estimate_id).catch(() => undefined);
  }
  function chooseVoice(id: string) {
    setOptions({ ...current.current.options, narration: { ...current.current.options.narration, voice_id: id } });
    setRecentVoices(previous => { const next = [id, ...previous.filter(value => value !== id)].slice(0, 6); try { localStorage.setItem(`superip.workflow.voices:${userId}`, JSON.stringify(next)); } catch { /* Selection remains usable without local history. */ } return next; });
  }
  async function changeVideoAspect(aspect: WorkflowVideoAspect) {
    if (locked) return;
    if (aspect === workflowVideoAspect(form)) {
      if (!form.aspectExplicit) change("aspectExplicit",true);
      return;
    }
    const pickedIds = new Set([form.options.avatar.avatar_id, ...(form.options.avatar.shots || []).map(s => s.avatar_id)]);
    const invalidIds = new Set(assets.filter(a => pickedIds.has(a.id) && !assetFitsAspect(a, aspect)).map(a => a.id));
    const invalidAvatar = invalidIds.size > 0;
    const next = selectWorkflowVideoAspect(form, aspect, effects);
    if ((invalidAvatar || next.effectIds.length !== form.effectIds.length) && !await confirm({
      title: '修改成片比例？', message: '与新比例不匹配的形象或剪辑模板需要重新选择。已填写的稿件和声音设置会保留。',
      confirmLabel: '确认修改', cancelLabel: '保留原比例',
    })) return;
    if (current.current !== form) return;
    setIssues([]); setEstimate(null); setEstimateError('');
    draft.update(previous => {
      const updated = {...selectWorkflowVideoAspect(previous, aspect, effects), aspectExplicit:true};
      if (!invalidAvatar) return updated;
      const selected = updated.options.avatar;
      const shots = selected.shots?.filter(shot => !invalidIds.has(shot.avatar_id));
      return { ...updated, options: { ...updated.options, avatar: { ...selected,
        avatar_id: invalidIds.has(selected.avatar_id) ? shots?.[0]?.avatar_id || '' : selected.avatar_id,
        shots: shots?.length ? shots : undefined,
      } } };
    });
  }
  function chooseAvatar(id: string) { setOptions({ ...current.current.options, avatar: { ...current.current.options.avatar, avatar_id: id, shots: undefined } }); }
  function chooseAvatarType(type: AvatarType) { avatarTypeChosen.current = true; setAvatarType(type); chooseAvatar(""); }
  async function chooseEffect(effect: EditEffect, switchToArticle = false) {
    if (locked || !effect.available && effect.family !== "remote") return;
    const wantedAspect = switchToArticle ? "landscape" : workflowVideoAspect(form);
    const reason = templateMismatch(effect, switchToArticle ? "narration" : form.options.avatar.mode || 'presenter', undefined, wantedAspect);
    if (reason) { setEstimateError(reason || '模板画幅与本次制作不一致，请调整画幅后再选用。'); return; }
    const selectionContext = `${current.current.options.avatar.mode}:${workflowVideoAspect(current.current)}`;

    const owner = userId, epoch = readEpoch.current;
    if (!effect.available) {
      setBusy(true); setEstimateError("");
      try {
        await editEffectsApi.prepare(effect.id);
        await readResource("effects");
      } catch (error) {
        if (alive.current && ownerRef.current === owner) setEstimateError(error instanceof Error ? error.message : "模板准备失败，请重试。");
        return;
      } finally { if (alive.current && ownerRef.current === owner) setBusy(false); }
    }
    if (!alive.current || ownerRef.current !== owner || readEpoch.current !== epoch || !activeRef.current
      || selectionContext !== `${current.current.options.avatar.mode}:${workflowVideoAspect(current.current)}`) return;
    setIssues([]); setEstimate(null);
    draft.update(previous => {
      if (previous.pending) return previous;
      const selection = { effectIds: [effect.id], primaryEffectId: effect.id };
      if (!switchToArticle) return { ...previous, ...selection };
      if (previous.sourceKind !== "article" || previous.article?.sha256 !== form.article?.sha256) return previous;
      const next = selectWorkflowVideoAspect(previous, "landscape", effects);
      return { ...next, ...selection, aspectExplicit: true,
        options: { ...next.options, avatar: { ...next.options.avatar, mode: "narration" } } };
    });
  }
  function audition() { const audio = voicePlayer.current?.querySelector("audio"); if (audio) { if (audio.paused) void audio.play().catch(() => undefined); else audio.pause(); } }
  async function savePreset() {
    if (savingPreset || !presetName.trim() || locked) return;
    const owner = userId, epoch = readEpoch.current; setSavingPreset(true); setPresetFeedback("");
    try {
      const options = withPresetAiTemplate(workflowVideoOptions(form), form.effectIds.length === 1 && form.effectIds[0] === form.primaryEffectId ? form.primaryEffectId : "");
      const signature = stableSignature({ scope: "saved", options, name: presetName.trim() });
      if (!presetRequests.current.has(signature)) presetRequests.current.set(signature, { id: crypto.randomUUID() });
      const request = presetRequests.current.get(signature)!;
      const preset = request.preset || (await quickProductionApi.createPreset({ request_id: request.id, name: presetName.trim(), options, scope: "saved" })).preset;
      request.preset = preset;
      if (!alive.current || owner !== ownerRef.current || epoch !== readEpoch.current || !activeRef.current) return;
      setPresets(previous => [...previous.filter(item => item.id !== preset.id), preset]); setPresetFeedback("常用配置已保存。"); setChooser(null);
    } catch (reason) { if (owner === ownerRef.current && epoch === readEpoch.current && activeRef.current) { setPresetFeedback.failure(reason); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); } }
    finally { if (alive.current && owner === ownerRef.current && epoch === readEpoch.current && activeRef.current) setSavingPreset(false); }
  }
  const aspectAssets = assets.filter(item => assetFitsAspect(item, workflowVideoAspect(form)));
  const avatarChoices = aspectAssets.filter(item => item.kind === avatarType);
  const visibleAvatars = [...avatarChoices.filter(item => item.id === form.options.avatar.avatar_id), ...avatarChoices.filter(item => item.id !== form.options.avatar.avatar_id)].slice(0, 5);
  const templateBrowserProps = {
    items: effects, selected: form.effectIds, storageKey: userId, browseKey: `automation:${draftKind}`, selectionMode: 'single' as const,
    hasSource: true, mode: form.options.avatar.mode || 'presenter' as const,
    onEditAspect: () => { setChooser(null); requestAnimationFrame(()=>container.current?.querySelector<HTMLButtonElement>('.video-aspect-choice button')?.focus()); },
    aspectLabel: "成片比例", requiredAspect: workflowVideoAspect(form),
    disabled: locked, active, updateState: templates, onSync: () => { void templates.check(); },
    onChoose: async (id: string) => { const effect = effects.find(item => item.id === id); if (effect) await chooseEffect(effect); },
    details: (effect: EditEffect) => !effect.available && effect.personal_package ? <PersonalTemplateImport id={effect.id} disabled={locked} onReady={() => readResource("effects")} onError={error => setEstimateError(error instanceof Error ? error.message : "模板导入失败，请重试。")} /> : null,
  };
  const voiceChips = (recentVoices.length ? recentVoices.map(id => assets.find(item => item.id === id && item.kind === "voice")).filter((item): item is ProductionAsset => Boolean(item)) : assets.filter(item => item.kind === "voice")).slice(0, 3);
  // Estimates also summarize manuscripts. Only a video link has the compact preview rows.
  const sourceAudio = parsedSource?.input === videoInput && parsedSource.source.media_type === "audio";
  const sourceMediaLabel = sourceAudio ? "原音频" : "原视频";
  const sourceSummary = form.sourceKind !== "url" ? undefined : parsedSource?.input === videoInput ? {
    title: parsedSource.source.post_caption || parsedSource.source.original_filename || "参考视频",
    duration_seconds: parsedSource.source.media_info?.duration,
    preview_url: parsedSource.source.asset_id ? `/api/media/assets/${encodeURIComponent(parsedSource.source.asset_id)}/file` : undefined,
  } : estimate?.source;
  async function parseSource() {
    if (sourceAction.current && !sourceAction.current.signal.aborted || sourceParsing || locked || form.sourceKind !== "url" || !videoInput.trim()) return;
    const local = form.localMedia;
    const input = videoInput, owner = userId, controller = new AbortController(); sourceController.current?.abort(); sourceController.current = controller;
    sourceAction.current = controller;
    const isCurrent = () => alive.current && activeRef.current && ownerRef.current === owner && current.current.sourceKind === "url" && (local ? current.current.localMedia?.request === local.request : !current.current.localMedia && current.current.url === input) && !controller.signal.aborted;
    setSourceParsing(true); setSourceParseError(""); setSourceStage("正在准备提取文字稿…");
    try {
      if (parsedSource?.input === input) {
        const reusable = await api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(parsedSource.source.id)}`, { signal: controller.signal });
        if (!isCurrent()) return;
        if (reusable.source.texts.some(text => ["transcript", "user_correction"].includes(text.kind) && text.text.trim())) {
          draft.update(previous => ({ ...previous, parsedSource: { input, id: reusable.source.id, extractionRequest: crypto.randomUUID() } }));
          setParsedSource({ input, source: reusable.source });
          return;
        }
      }
      const file = localFile.current;
      if (local && parsedSource?.input !== input && (!file || mediaFileKey(file) !== local.key)) {
        setSourceParseError("请重新选择本地文件后继续。");
        return;
      }
      const price = await api<{ points_per_minute: string; max_duration_seconds: number }>("/speech/pricing", { signal: controller.signal });
      const knownDuration = parsedSource?.input === input ? parsedSource.source.media_info?.duration : undefined;
      if (!isCurrent() || !await confirm({ title: "提取文字稿", message: local ? "读取所选音视频并提取口播文字" : "读取这条视频并提取口播文字",
        summary: [{ label: "语音识别", value: "已配置的语音服务" }],
        note: "本条音频将交由所选语音服务转写，服务可能收费。已有结果会优先复用。",
        confirmLabel: "确认并解析", cancelLabel: "暂不解析", signal: controller.signal })) return;
      if (!isCurrent()) return;
      setSourceStage("正在读取视频信息…");
      const savedLocal = local && parsedSource?.input === input ? parsedSource.source : undefined;
      let job = savedLocal ? null : local ? await importVideoSource(file!, local.request, controller.signal)
        : (await workflowAutomationApi.prepareSource({ request_id: crypto.randomUUID(), source_input: input }, controller.signal)).download;
      while (job && isCurrent() && ["queued", "running"].includes(job.status)) {
        setSourceStage("正在读取视频…");
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (!isCurrent()) return;
        job = (await api<{ job: VideoDownloadJob }>(`/media/video-downloads/${encodeURIComponent(job.id)}`, { signal: controller.signal })).job;
      }
      if (!isCurrent()) return;
      if (job && (job.status !== "succeeded" || !job.video_source_id)) throw new Error(job.error?.message || "暂时无法读取这个视频，请检查链接后重试。");
      const result = savedLocal ? { source: savedLocal } : await api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(job!.video_source_id!)}`, { signal: controller.signal });
      if (!isCurrent()) return;
      await api("/speech/source-consents", { method: "POST", signal: controller.signal,
        body: JSON.stringify({ source_id: result.source.id, request_id: crypto.randomUUID(), accepted_rate: price.points_per_minute }) });
      if (isCurrent()) {
        draft.update(previous => ({ ...previous, parsedSource: { input, id: result.source.id, extractionRequest: crypto.randomUUID() } }));
        setParsedSource({ input, source: { ...result.source, media_info: result.source.media_info || job?.media_info } });
      }
    } catch (reason) { if (isCurrent()) {
      if (local && reason instanceof ApiError && reason.code === "upload_restart_required") {
        change("localMedia", { ...local, request: crypto.randomUUID() });
        setError("上次上传未完成，请重新点击解析。");
        return;
      }
      setSourceParseError(reason instanceof Error ? reason : "暂时无法读取这个视频，请重试。"); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); } }
    finally { if (isCurrent()) setSourceParsing(false); if (sourceAction.current === controller) sourceAction.current = null; }
  }
  return <section ref={container} className={`workflow-automation wa-setup${configurationOnly ? " wa-configuration-only" : ""}`} aria-label="自动制作设置">
    <header className="wa-heading"><div className="wa-title-row"><h2>{rowTitle ? `本条制作设置 · ${rowTitle}` : configurationOnly ? "本批制作设置" : "一键成片"}</h2>{task && <span className="wa-task-number">任务编号：{task.business_number}</span>}<nav className="wa-modes" aria-label="制作方式"><button type="button" aria-pressed="true">一键成片</button><button type="button" disabled={locked || sourceParsing || Boolean(scriptPreparation?.busy)} onClick={() => onManual(workflowVideoAspect(form))}>逐步制作</button></nav></div><div className="wa-header-actions">{onBatch && <button type="button" className="text-button" disabled={locked || sourceParsing || Boolean(scriptPreparation?.busy)} onClick={onBatch}>批量制作</button>}{onDrafts && <button type="button" className="text-button" disabled={busy || sourceParsing || Boolean(scriptPreparation?.busy)} onClick={onDrafts}>草稿记录</button>}<button type="button" className="text-button" disabled={locked} onClick={() => setChooser("settings")}>更多制作设置</button><button type="button" className="text-button" disabled={busy} onClick={onClose}>返回当前任务</button></div></header>
    {error && <p className="wa-error" role="alert">{error}</p>}
    {issues.length > 0 && <ul className="wa-errors" role="alert">{issues.map((issue, index) => <li key={`${issue.field}:${index}`}><button type="button" className="text-button" onClick={() => focusIssue(issue.field)}>{issue.message}</button></li>)}</ul>}
    {draft.status.state === "error" || draft.status.state === "conflict" ? <p className="wa-error" role="alert">{draft.status.message}</p> : null}
    {form.pending && <p className="wa-error" role="status">上次提交尚未确认。继续读取原任务，不会创建新的付费执行。</p>}
    <div className="wa-status-slot" role="status">{sourceParsing ? <><span>{sourceStage}</span><button type="button" className="text-button" onClick={() => { sourceController.current?.abort(); setSourceParsing(false); }}>停止读取</button></> : (estimating || busy && !form.pending) ? <><span>{estimate?.status === "preparing" && estimate.preparation_message || "正在读取内容并检查服务…"}</span><button type="button" className="text-button" onClick={cancelPreparation}>取消准备</button></> : null}</div>
    {configurationExtras}
    <form noValidate onSubmit={event => void start(event)} className="wa-layout"><fieldset disabled={locked} className="wa-fields">
      <div className="wa-panel wa-picture-mode"><VideoModeControls mode={form.options.avatar.mode || "presenter"} aspect={workflowVideoAspect(form)} disabled={locked}
        onMode={mode=>setOptions({...form.options,avatar:{...form.options.avatar,mode}})}
        onAspect={changeVideoAspect} /></div>
      <section className="wa-panel" data-setup-field="source" hidden={configurationOnly}><h3><span>1</span>内容来源</h3><div className="wa-segments" role="group" aria-label="内容来源">{workflowSources.map(({ automatic: kind, label: name }) => <button key={kind} type="button" aria-pressed={form.sourceKind === kind} disabled={sourceParsing || !!scriptPreparation?.busy} onClick={() => selectSource(kind)}>{name}</button>)}</div>
      {form.sourceKind === "article" && !configurationOnly ? <>
        <div className="wa-article-picker"><ArticleSourcePicker key={userId} onAuthError={onAuthError} onImported={() => {}}
          onUseArticle={useArticle} appliedArticle={form.article} /></div>
        {form.article && <>
          <label>讲解稿标题<input maxLength={300} value={form.article.title} onChange={event =>
            change("article", { ...form.article!, title: event.target.value })} /></label>
          <label>讲解稿正文<textarea rows={7} value={form.article.body} onChange={event =>
            change("article", { ...form.article!, body: event.target.value })} /></label>
          {(form.article.images.length > 0 || form.article.required_images.length > 0) && <div className="wa-article-pictures">
            <ArticlePictures key={form.article.sha256} images={form.article.images} selected={form.article.required_images}
              onChange={required_images => change("article", { ...form.article!, required_images })}
              disabled={locked} compatible={picturesCompatible}
              reason={!pictureEffect ? "当前没有匹配的模板，请检查模板更新。" : !pictureMode ? "切换时会改为横屏、无数字人。" : undefined}
              onSwitch={pictureEffect ? switchPictureTemplate : undefined} />
          </div>}
        </>}
      </> : form.sourceKind === "url" ? <>
        <div className="wa-source-input-line">{form.localMedia
          ? <span className="wa-file-name" title={form.localMedia.filename}>{form.localMedia.filename}</span>
          : <label><SetupIcon name="link" /><span className="wa-sr-only">视频链接或分享文案</span><textarea required rows={1} disabled={sourceParsing || !!scriptPreparation?.busy} value={form.url} onChange={event => change("url", event.target.value)} placeholder="粘贴视频链接或整段分享文案" /></label>}<button type="button" disabled={sourceParsing || !!scriptPreparation?.busy || !videoInput.trim() || locked} onClick={() => void parseSource()}>{sourceParsing ? "正在解析…" : parsedSource?.input === videoInput ? "重新解析" : "解析内容"}</button></div>
        <div className="wa-local-source">
          <input type="file" ref={mediaInput} accept={mediaExtensions} hidden aria-label="选择本地音视频文件"
            onChange={event => { pickMedia(event.target.files?.[0]); event.target.value = ""; }} />
          <button type="button" disabled={sourceParsing || !!scriptPreparation?.busy} onClick={() => mediaInput.current?.click()}>
            {form.localMedia ? "重新选择文件" : "导入本地音视频"}</button>
          {form.localMedia && <button type="button" disabled={sourceParsing || !!scriptPreparation?.busy}
            onClick={() => { localFile.current = null; change("localMedia", undefined); }}>改用视频链接</button>}
          <span>支持视频和录音，最大 500 MB</span>
        </div>
      </> : form.sourceKind === "text" ? <><label>标题<input required value={form.title} onChange={event => change("title", event.target.value)} /></label><label>完整稿件<textarea required rows={5} value={form.body} onChange={event => change("body", event.target.value)} /></label></> : <>{readNotice("scripts")}{scriptError && <p className="wa-error" role="alert">{scriptError}<button type="button" className="text-button" onClick={() => setScriptReload(value => value + 1)}>重新读取所选稿件</button></p>}<SavedScriptSelect items={savedScripts} value={form.creationId} onSelect={selected =>
        draft.update(previous => ({ ...previous, creationId: selected?.id || "", creationVersion: selected ? String(selected.version) : "" }))} />{scriptLoading ? <p role="status">正在读取所选稿件…</p> : scriptPreview?.current_draft ? <div className="wa-script-preview"><h4>{scriptPreview.current_draft.title}</h4><pre>{scriptPreview.current_draft.body}</pre></div> : <p className="wa-muted">选择已保存的口播稿，或切换到已有稿件粘贴全文。</p>}</>}
      {form.sourceKind !== "url" && <p className={textTooLong ? "wa-error" : "wa-muted"}>{textCount} 字{mode.execution === "cloud" && textLimit ? ` / 最多 ${textLimit} 字` : ""}</p>}
      {form.sourceKind === "url" && sourceSummary && <div className="wa-source-result">{sourceSummary.preview_url && sourceAudio && <audio controls preload="metadata" aria-label="原音频试听" src={sourceSummary.preview_url} />}
        {sourceSummary.preview_url && !sourceAudio && <button type="button" className="wa-source-video" onClick={() => setSourcePreviewOpen(true)} aria-label="预览原视频"><MediaPreview muted playsInline preload="metadata" src={sourceSummary.preview_url} onLoadedMetadata={event => { const video = event.currentTarget; if (Number.isFinite(video.duration) && video.duration > 0) video.currentTime = Math.min(.1, video.duration / 2); }} /><SetupIcon name="play" /></button>}<div><strong>{sourceSummary.title || "参考视频"}</strong><p className="wa-muted">{sourceSummary.duration_seconds != null ? `${sourceMediaLabel} ${Math.floor(sourceSummary.duration_seconds / 60)}:${String(Math.floor(sourceSummary.duration_seconds % 60)).padStart(2, "0")}` : sourceMediaLabel}</p></div></div>}
      {sourceParseError && <p className="wa-error" role="alert">{sourceParseError}</p>}
      {form.sourceKind === "url" && parsedSource?.input === videoInput && <WorkflowSourceScript taskId={task?.id} key={`${userId}:${parsedSource.source.id}`} userId={userId} source={parsedSource.source} active={active} disabled={locked} preparationBlocked={!!rewriteLengthIssue(form) || legacyLengthNeedsChoice} extractionRequest={form.parsedSource?.extractionRequest} onAuthError={onAuthError} onState={setPreparedScript}
        options={{ rewrite_mode: form.rewriteMode || "preserve", instructions: form.instructions,
          ...(form.rewriteMode === "persona" || form.rewriteMode === "business" ? { expected_profile_version: profileState.profile?.version || 0, audience: form.audience || "" } : {}),
          ...(form.rewriteMode === "business" ? { product: form.product || "", selling_points: form.sellingPoints || "" } : {}),
          ...(rewriteLengthWords(form) !== undefined ? { target_words: rewriteLengthWords(form) } : {}) }}>
        <details className="wa-rewrite-details"><summary>改写设置</summary>
          <RewriteModeControl mode={form.rewriteMode || "preserve"} disabled={locked || !!scriptPreparation?.busy} profileState={profileState} onEditProfile={onOpenProfile} onChange={value => { change("rewriteMode", value); saveRewritePreference(userId, value); }} />
          {form.rewriteMode === "business" && <><label>本次产品或业务<input maxLength={500} value={form.product || ""} onChange={event => change("product", event.target.value)} /></label><label>卖点与可核实事实<textarea rows={2} maxLength={5000} value={form.sellingPoints || ""} onChange={event => change("sellingPoints", event.target.value)} /></label></>}
          {form.rewriteMode !== "preserve" && form.rewriteMode && <label>本次受众<input maxLength={500} value={form.audience || ""} onChange={event => change("audience", event.target.value)} placeholder="留空沿用人设中的受众" /></label>}
          <label>表达要求<textarea rows={2} maxLength={5000} value={form.instructions} onChange={event => change("instructions", event.target.value)} placeholder="例如：讲得直接一些，少用专业术语" /></label>
          <button type="button" className="text-button" onClick={() => setChooser("length")}>调整改写篇幅 · {rewriteLengthLabel(form)}</button>
          {rewriteLengthIssue(form) && <p role="alert" className="wa-error">{rewriteLengthIssue(form)}</p>}
          {legacyLengthNeedsChoice && <div className="wa-legacy-length" role="group" aria-label="确认原来的长度设置"><p>上次保存的时长为 {form.seconds} 秒，请选择本次的长度方式。</p><button type="button" className="secondary" onClick={() => change("lengthMode", "custom")}>沿用原设置</button><button type="button" className="secondary" onClick={() => change("lengthMode", "source")}>跟随原视频</button></div>}
        </details>
      </WorkflowSourceScript>}
      </section>
      {configurationOnly && batchHasUrls && <section className="wa-panel" data-setup-field="direction"><h3>参考视频的改写方式</h3><RewriteModeControl mode={form.rewriteMode||'preserve'} disabled={locked} profileState={profileState} onEditProfile={onOpenProfile} onChange={value=>change('rewriteMode',value)}/><details><summary>补充改写要求</summary>{form.rewriteMode==='business'&&<><label>本次产品或业务<input maxLength={500} value={form.product||''} onChange={e=>change('product',e.target.value)}/></label><label>卖点与可核实事实<textarea maxLength={5000} value={form.sellingPoints||''} onChange={e=>change('sellingPoints',e.target.value)}/></label></>}<label>补充要求<textarea maxLength={5000} value={form.instructions} onChange={e=>change('instructions',e.target.value)}/></label><button type="button" className="text-button" onClick={()=>setChooser('length')}>调整改写篇幅</button></details><p className="wa-muted">已有完整稿件保持原文，仅参考视频按这里的方式改写。</p></section>}
      <section className="wa-panel wa-voice-section" data-setup-field="voice"><h3><span>2</span>声音</h3><div className="wa-section-body">
        {readNotice("assets")}<>
          <div className="wa-voice-main"><div ref={voicePlayer} className="wa-voice-wave">{selectedVoice ? <AudioWaveform key={selectedVoice.id} src={productionAssetFile(selectedVoice)} label={selectedVoice.name} duration={selectedVoice.duration} compact /> : <span className="wa-muted">{form.options.narration.voice_id ? "之前选择的声音暂不可用" : "选择本次使用的声音"}</span>}</div><strong title={selectedVoice?.name}>{selectedVoice?.name || "未选择声音"}</strong><button type="button" className="secondary" disabled={!selectedVoice} onClick={audition}>试听</button><button type="button" className="secondary wa-gold-outline" onClick={() => setChooser("voice")} aria-label="更换声音">更换</button></div>
          <div className="wa-voice-choices"><NarrationControls context={cloud.context} execution={mode.execution} disabled={locked} values={form.options.narration} onChange={narration=>setOptions({...form.options,narration})} /><div className="wa-recent-voices"><span>{recentVoices.length ? "最近选择" : "声音样本"}</span>{voiceChips.map(voice => <button type="button" key={voice.id} disabled={voice.available === false} title={voice.reason || voice.name} aria-pressed={voice.id === form.options.narration.voice_id} onClick={() => chooseVoice(voice.id)}><SetupIcon name="play" />{voice.name}</button>)}{!voiceChips.length && <button type="button" className="text-button" onClick={() => setAdding("voice")}>添加声音</button>}</div></div>
        </>
              {mode.execution === "cloud" && <CloudFeedback cloud={cloud} />}
      {needsVoicePreparation && <div className="wa-voice-prepare"><p className="wa-muted">所选模型使用前需要克隆这个声音，提交前会单独确认。</p><button type="button" className="secondary" disabled={locked || Boolean(cloningVoice) || !cloudOperationReady(cloud.context, "voice_clone")} onClick={() => { if (selectedVoice) void cloud.clone(selectedVoice.id, selectedVoice.name); }}>{cloud.busy && cloud.phase ? `${cloud.phaseLabel}…` : cloningVoice ? "正在克隆声音…" : cloudGenerationActions.voice_clone}</button></div>}

      </div></section>
      {form.options.avatar.mode !== "narration" && <section className="wa-panel wa-avatar-section" data-setup-field="avatar"><h3><span>3</span>形象</h3><div className="wa-section-body">{reads.assets !== "ready" && readNotice("assets")}<div className="wa-avatar-options"><div className="wa-segments" role="group" aria-label="数字人类型"><button type="button" aria-pressed={avatarType === "avatar_image"} disabled={mode.execution !== "cloud"} title={mode.execution !== "cloud" ? "本机生成需要视频形象" : undefined} onClick={() => chooseAvatarType("avatar_image")}>图片</button><button type="button" aria-pressed={avatarType === "avatar"} onClick={() => chooseAvatarType("avatar")}>视频</button></div>{avatarType === "avatar_image" && mode.execution === "cloud" && <div className="wa-segments wa-quality-compact" role="group" aria-label="图片数字人版本"><button type="button" aria-pressed={(form.options.avatar.quality || "economy") === "economy"} disabled={!cloudOperationReady(cloud.context, "economy_avatar")} title="先创建可复用视频模板，再生成口播；第三方服务可能收费" onClick={() => setOptions({ ...form.options, avatar: { ...form.options.avatar, quality: "economy" } })}>普通版</button><button type="button" aria-pressed={form.options.avatar.quality === "advanced"} title="用照片驱动整段口播；第三方服务可能收费" onClick={() => setOptions({ ...form.options, avatar: { ...form.options.avatar, quality: "advanced" } })}>高级版</button></div>}{mode.execution === "local" && <button type="button" className="text-button" onClick={() => setShotsOpen(true)}>{form.options.avatar.shots?.length ? `${form.options.avatar.shots.length} 个镜头 · 调整` : "配置多镜头"}</button>}{selectedAvatar && <button type="button" className="text-button" onClick={() => setAvatarPreview(selectedAvatar)}>预览形象</button>}</div>
        {assets.length > 0 && <div className="wa-avatar-strip">{visibleAvatars.map(asset => <button type="button" key={asset.id} className="wa-avatar-card" disabled={asset.available === false} title={asset.reason || asset.name} aria-pressed={asset.id === form.options.avatar.avatar_id} onClick={() => chooseAvatar(asset.id)}><div className="wa-avatar-picture"><AvatarThumbnail asset={asset} />{asset.id === form.options.avatar.avatar_id && <SetupIcon name="check" className="wa-avatar-check" />}</div><span>{asset.name}</span></button>)}<button type="button" className="wa-more-card" onClick={() => setChooser("avatar")}><SetupIcon name="plus" />更多形象</button></div>}
        {selectedAvatar && (!selectedAvatar.width || !selectedAvatar.height) && <p className="wa-muted">所选形象尚未标注宽高，请预览核对。</p>}
        {!loading && !assetError && !avatarChoices.length && <p className="wa-muted">当前比例下没有可选的{avatarType === "avatar_image" ? "人物照片" : "形象视频"}，可更换成片比例或添加素材。</p>}{form.options.avatar.avatar_id && !selectedAvatar && <p className="wa-error">之前选择的形象暂不可用，请重新选择。</p>}{avatarType === "avatar_image" && form.options.avatar.quality !== "advanced" && mode.execution === "cloud" && cloud.context && !cloudOperationReady(cloud.context, "economy_avatar") && <p className="wa-error">普通版暂不可用，可选择高级版或稍后重试。</p>}
      </div></section>
      }<LinkedMaterials value={form.materials || []} onChange={materials => change("materials", materials)} onAuthError={onAuthError} />
      <section className="wa-panel wa-editing-section" data-setup-field="editing"><h3><span>4</span>剪辑效果</h3><div className="wa-section-body">{readNotice("effects")}<TemplateLibraryUpdate compact value={templates} onCheck={()=>void templates.check()} disabled={locked}/><TemplateBrowser {...templateBrowserProps} compact active={active && chooser !== "effects"} onBrowse={() => setChooser("effects")} /><p className="wa-effect-hint">{form.pending && form.effectIds.length > 1 ? `原提交包含 ${form.effectIds.length} 个剪辑版本，恢复时保持原选择。` : "选择一种效果生成一个视频；多个版本请使用逐步制作。"}</p>{reads.effects === "ready" && form.options.ai_edit?.effect_id === form.primaryEffectId && !effects.some(effect => effect.id === form.primaryEffectId && effect.available && workflowTemplateCompatible(effect, form)) && <p className="wa-error" role="alert">常用设置中的剪辑模板暂不可用或不匹配，请检查模板库或重新选择。</p>}{reads.effects === "ready" && !effects.length && <p className="wa-muted">当前没有可用样片，可在模板库检查更新或检查剪辑组件。</p>}</div></section>
      {!configurationOnly && <section className="wa-panel" data-setup-field="start"><h3><span>5</span>开始时间</h3><div className="wa-start-settings"><div className="video-mode-controls"><label>开始方式<select aria-label="开始方式" value={form.startWhen || "now"} onChange={event => change("startWhen", event.target.value as "now" | "scheduled")}><option value="now">现在</option><option value="scheduled">指定时间</option></select></label>{form.startWhen === "scheduled" && <label>开始时间<input aria-label="开始时间" type="datetime-local" value={form.startAt || ""} onChange={event => change("startAt", event.target.value)} /></label>}</div><p className="wa-muted">{form.startWhen === "scheduled" ? "按当前电脑时间安排；需保持电脑开机、工作台后台运行。" : "点击右侧“开始制作”后执行。"}</p>{form.startWhen === "scheduled" && <details><summary>更多时间设置</summary><label>错过时间时<select value={form.startMissedPolicy || "ask"} onChange={event => change("startMissedPolicy", event.target.value as "ask" | "catch_up")}><option value="ask">恢复后询问我</option><option value="catch_up">24小时内恢复后补执行</option></select></label></details>}</div></section>}
    </fieldset><aside className="wa-plan"><h3>本次制作</h3><p>成片比例 · {aspectName(workflowVideoAspect(form))}</p><div className="wa-selected-person">{form.options.avatar.mode === "narration" ? <div className="wa-selected-portrait wa-person-empty">无数字人</div> : selectedAvatar ? <button type="button" className="wa-selected-portrait" onClick={() => setAvatarPreview(selectedAvatar)} aria-label="预览已选形象"><AvatarThumbnail key={selectedAvatar.id} asset={selectedAvatar} /><span className="wa-selected-badge">已选形象</span></button> : <button type="button" className="wa-selected-portrait wa-person-empty" onClick={() => setChooser("avatar")}>选择形象</button>}<div className="wa-person-details"><strong>{form.options.avatar.mode === "narration" ? "无数字人成片" : selectedAvatar?.name || "本次制作"}</strong><dl className="wa-plan-summary"><div><dt>声音</dt><dd>{selectedVoice?.name || "待选择"}</dd></div><div><dt>剪辑</dt><dd>{effects.find(effect => effect.id === form.primaryEffectId)?.name || "待选择"}</dd></div><div><dt>开始</dt><dd>{form.startWhen === "scheduled" ? form.startAt?.replace("T", " ") || "待选择时间" : "点击开始制作后"}</dd></div><div><dt>收尾</dt><dd>生成封面、标题后完成</dd></div></dl></div></div><div className="wa-estimate" aria-live="polite"><div><span>服务连接</span><strong>{estimating ? "正在检查…" : estimate?.ready ? "已准备" : "待确认"}</strong></div>{estimateError && <p className="wa-error">{estimateError}</p>}{estimate?.ready && <QuotePreview plan={estimate} />}</div><button type="submit" data-workflow-start="true" className="primary" disabled={busy || (!form.pending && (estimating || sourceParsing || scriptPreparation?.busy || draft.status.state === "conflict" || draft.status.state === "error"))}>{busy ? "正在检查并准备…" : form.pending ? "继续读取本次任务" : rowTitle ? "保存本条设置" : configurationOnly ? "确认本批设置并安排制作" : form.startWhen === "scheduled" ? "安排制作" : "开始制作"}</button><button type="button" className="secondary wa-save-preset" disabled={locked || loading} onClick={() => { setPresetFeedback(""); setChooser("save"); }}>保存常用配置</button>{presetFeedback && chooser !== "save" && <p className="wa-muted" role="status">{presetFeedback}</p>}{estimate?.ready && <details className="wa-estimate-details"><summary>本次使用的服务</summary><p>配音与数字人会将所选素材发送到对应服务。超级 IP API 按各步报价使用资源站积分。仅第三方直连的口型合成和长文打轴需要额外配置 RunningHub。</p></details>}<details><summary>查看制作步骤</summary><ol>{[...(form.pending?.source?.kind === "url" ? ["学习对标", "改写文案"] : []), "声音生成", ...(form.options.avatar.mode === "narration" ? [] : ["视频生成"]), "剪辑", "标题封面"].map((name, index) => <li key={name}><span>{index + 1}</span>{name}{index === 0 && form.sourceKind !== "url" ? " · 不需要" : ""}</li>)}</ol></details></aside></form>
    {chooser && active && <ProductionModal title={{ voice: "选择声音", avatar: "选择形象", effects: "选择剪辑效果", settings: "制作设置", save: "保存常用配置", length: "调整内容长度" }[chooser]} wide={chooser === "effects" || chooser === "settings"} onClose={() => { if (!savingPreset) setChooser(null); }}><div className="wa-setup-dialog"><fieldset disabled={locked || savingPreset} className="wa-dialog-fields">
      {chooser === "voice" && <>{readNotice("assets")}<VoicePicker assets={assets} value={form.options.narration.voice_id} disabled={locked} active={active} onAdd={() => setAdding("voice")} onChange={id => { chooseVoice(id); setChooser(null); }} /></>}
      {chooser === "avatar" && <>{readNotice("assets")}<AvatarSelection aspectFiltered assets={aspectAssets} value={form.options.avatar.avatar_id} type={avatarType} active={active} disabled={locked} capabilities={{ image: mode.execution === "cloud" }} onAdd={setAdding} onTypeChange={type => { avatarTypeChosen.current = true; setAvatarType(type); setOptions({ ...form.options, avatar: { ...form.options.avatar, avatar_id: "", shots: undefined } }); }} onChange={id => { chooseAvatar(id); setChooser(null); }}>
        {avatarType === "avatar_image" && mode.execution === "cloud" && <AvatarQualityMode alwaysShow value={form.options.avatar.quality || "economy"} onChange={quality => setOptions({ ...form.options, avatar: { ...form.options.avatar, quality } })} disabled={locked} available={cloudOperationReady(cloud.context, "economy_avatar")} />}
      </AvatarSelection></>}
      {chooser === "effects" && <div className="wa-template-library-header">{readNotice("effects")}<TemplateBrowser {...templateBrowserProps} /><button type="button" className="primary wa-template-done" disabled={locked} onClick={()=>setChooser(null)}>完成选择</button></div>}
      {chooser === "settings" && <><SpeechControls text={sourceBody} profile={speech} showSpeed={false} values={form.options.narration} onChange={value => setOptions({ ...form.options, narration: { ...form.options.narration, ...value } })} disabled={locked} /><div className="wa-settings-fields"><div className="wa-row">{readNotice("presets")}<label>制作方案<select value={form.presetId} onChange={event => { const preset = presets.find(item => item.id === event.target.value); if (preset) draft.update(previous => applyWorkflowPreset(previous, preset)); else change("presetId", ""); }}><option value="">本次配置</option>{presets.map(preset => <option key={preset.id} value={preset.id}>{preset.name}{preset.available ? "" : " · 需要检查"}</option>)}</select></label><button type="button" className="secondary" onClick={onSettings}>制作组件设置</button></div><label>剪辑要求（选填）<textarea rows={2} value={form.editInstruction} onChange={event => change("editInstruction", event.target.value)} /></label></div>
</>}
      {chooser === "length" && <div className="wa-length-settings"><p className="wa-muted">填写后优先按目标篇幅改写，保留核心意思和事实。实际成片时长会随语速和停顿变化。</p><label>篇幅设置<select value={form.lengthUnit || "seconds"} onChange={event => setLengthUnit(event.target.value as "words" | "seconds")}><option value="words">按字数</option><option value="seconds">按时长估算</option></select></label>{form.lengthUnit === "words" ? <label>目标字数（选填）<input type="number" min="1" step="1" value={form.lengthMode === "custom" ? form.words || "" : ""} onChange={event => setWords(event.target.value)} placeholder="例如 500 或 10000" /></label> : <label>目标时长（选填，秒）<input type="number" min="15" max="600" value={form.lengthMode === "custom" ? form.seconds : ""} onChange={event => setLength(event.target.value)} placeholder="留空跟随原视频" /></label>}{rewriteLengthIssue(form) && <p role="alert" className="wa-error">{rewriteLengthIssue(form)}</p>}<button type="button" className="secondary" onClick={() => { change("lengthMode", "source"); setChooser(null); }}>跟随原视频</button></div>}
      {chooser === "save" && <><label>配置名称<input value={presetName} onChange={event => setPresetName(event.target.value)} disabled={savingPreset} placeholder="例如：日常口播" /></label><p className="wa-muted">保存当前声音、形象、AI 剪辑模板和画面参数，下次套用时一起带入。</p>{presetFeedback && <p className="wa-error" role="alert">{presetFeedback}</p>}<button type="button" className="primary" disabled={savingPreset || !presetName.trim()} onClick={() => void savePreset()}>{savingPreset ? "正在保存…" : "保存配置"}</button></>}
    </fieldset></div></ProductionModal>}
    {sourcePreviewOpen && active && sourceSummary?.preview_url && <ProductionModal title="原视频预览" wide onClose={() => setSourcePreviewOpen(false)}><div className="wa-full-preview"><MediaPreview controls autoPlay src={sourceSummary.preview_url} /></div></ProductionModal>}
    {avatarPreview && active && <AvatarPreview asset={avatarPreview} onClose={() => setAvatarPreview(null)} />}

    {shotsOpen && active && <AvatarShotsEditor shots={(form.options.avatar.shots || []).map(shot => ({ avatar_id: shot.avatar_id }))} defaultAvatarId={form.options.avatar.avatar_id} assets={assets.filter(asset => asset.kind === "avatar")} onClose={() => setShotsOpen(false)} onSave={shots => { setOptions({ ...form.options, avatar: { ...form.options.avatar, avatar_id: shots[0]?.avatar_id || "", shots: shots.map(shot => ({ avatar_id: shot.avatar_id, weight: 1 })) } }); setShotsOpen(false); }} />}
    {adding === "voice" && active && <AssetImportDialog kind="voice" onClose={() => setAdding(null)} onImported={useImported} onAuthError={onAuthError} />}
    {adding && adding !== "voice" && active && <AvatarCreationDialog kind={adding} onClose={() => setAdding(null)} onImported={useImported} onAuthError={onAuthError} active={active} />}
  </section>;
}
