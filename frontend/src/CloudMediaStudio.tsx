import { cloudWaitCopy } from "./cloud-wait-copy";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { formatPoints } from "./points";
import AvatarVideoComposer from "./generation/AvatarVideoComposer";
import AvatarVideoResult, { cloudAvatarResult } from "./generation/AvatarVideoResult";
import AvatarAssemblyStatus from "./AvatarAssemblyStatus";
import AvatarQualityMode from "./AvatarQualityMode";
import SaveAvatarTemplate from "./SaveAvatarTemplate";
import { FileDownloadLink } from "./LocalFileActions";
import MediaPreview, { AudioPreview } from "./MediaPreview";
import "./avatar-mode-switch.css";
import CloudBillingNotice from "./CloudBillingNotice";
import AsyncTaskNotice from "./AsyncTaskNotice";
import CloudTaskProgress from "./CloudTaskProgress";
import { cloudGenerationActions } from "./cloud-user-copy";
import { useTransientNotice } from "./Notifications";
import { useAutomaticRefresh } from "./useAutomaticRefresh";
import { useCallback, useEffect, useRef, useState, type SetStateAction } from "react";
import { api, ApiError, type MediaAsset } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import AssetImportDialog from "./generation/GenerationAssetDialog";
import {
  cloudJobRunning, cloudJobStatus, videoAvatarOperation, cloudTimingNotice, cloudMediaApi, cloudOperationNames, cloudOperationReady,
  cloudPointsChanged, cloudSettlement, definitiveCloudRejection, type CloudContext, type CloudJob, type CloudOperation, type CloudQuoteInput,
} from "./cloud-media-api";
import "./cloud-media.css";
import "./production-studio.css";
import "./generation/cloud-composer.css";
import { clearCloudIntent } from "./cloud-submission-intents";
import { recoverCloudSubmission } from "./cloud-submission-recovery";
import CloudMediaDownloadProgress from "./CloudMediaDownloadProgress";
import SpeechControls from "./SpeechControls";
import { speechConflicts, speechTextLength, type SpeechValues } from "./speech-controls";
import CloudSpeechModelSelect, { cloudSpeechQuoteFields, selectedCloudSpeechModel } from "./CloudSpeechModelSelect";
import { useLocalDraft } from "./localDraft";
import VoicePicker from "./generation/VoicePicker";
import AvatarSelection from "./generation/AvatarSelection";
import GenerationStatus from "./generation/GenerationStatus";
import { confirmCloudGeneration, submitConfirmedCloudGeneration, CloudGenerationUncertain, cloudGenerationStage, type CloudGenerationPhase } from "./generation/cloud-generation";
import { emptyCloudComposerDraft, isCloudComposerDraft, type CloudComposerDraft } from "./generation/cloud-composer-draft";
import { matchesSpeechInput, stableGenerationInput } from "./generation/speech-source";

export interface CloudMediaStudioProps {
  userId: string;
  sourceKey?: string;
  active: boolean;
  onAuthError: (error: unknown) => void;
  mode?: "studio" | "voice" | "avatar";
  text?: string;
  onTextChange?: (text: string) => void;
  selectedVoiceId?: string;
  selectedAvatarId?: string;
  onVoiceChange?: (id: string) => void;
  onAvatarChange?: (id: string) => void;
  onArchived?: () => void;
  compactVoice?: boolean;
  onAddVoice?: () => void;
  initialJobId?: string;
  historyOnly?: boolean;
}

/** The local backend owns uploads and recovery; this view never stores vendor credentials. */
export default function CloudMediaStudio(props: CloudMediaStudioProps) {
  return <CloudMediaWorkspace key={`${props.userId}:${props.sourceKey || "standalone"}:${props.mode || "studio"}:${!!props.historyOnly}`} {...props} />;
}
function CloudMediaWorkspace({ userId, sourceKey = "standalone", active, onAuthError, mode = "studio", text: externalText, onTextChange, selectedVoiceId, selectedAvatarId, onVoiceChange, onAvatarChange, onArchived, compactVoice = false, onAddVoice, initialJobId, historyOnly = false }: CloudMediaStudioProps) {
  const confirm = useConfirmDialog(active);
  const [context, setContext] = useState<CloudContext | null>(null);
  const [assets, setAssets] = useState<MediaAsset[]>([]);
  const draft = useLocalDraft({ userId, kind: `cloud-composer:${mode}:${sourceKey}`, initialValue: emptyCloudComposerDraft, validate: isCloudComposerDraft });
  const saved = draft.value;
  function setField<K extends keyof CloudComposerDraft>(key: K, value: SetStateAction<CloudComposerDraft[K]>) {
    return draft.update(previous => {
      const next = typeof value === "function" ? (value as (old: CloudComposerDraft[K]) => CloudComposerDraft[K])(previous[key]) : value;
      return Object.is(previous[key], next) ? previous : { ...previous, [key]: next };
    });
  }
  const { voiceId, avatarId, audioId, localText, speechValues, selectedJob } = saved;
  const setVoiceId = (v: SetStateAction<string>) => setField("voiceId", v);
  const setAvatarId = (v: SetStateAction<string>) => setField("avatarId", v);
  const setAudioId = (v: SetStateAction<string>) => setField("audioId", v);
  const setLocalText = (v: string) => setField("localText", v);
  const setSpeechValues = (v: SetStateAction<SpeechValues>) => setField("speechValues", v);
  const setSelectedJob = (v: SetStateAction<string>) => setField("selectedJob", v);
  const text = externalText ?? localText;
  const selectedModel = selectedCloudSpeechModel(context, saved.modelCode);
  const cloudSpeech = { modelCode: saved.modelCode, setModelCode: (v: string) => setField("modelCode", v), profile: selectedModel.speech, ready: selectedModel.enabled, requiresVoiceClone: selectedModel.requires_voice_clone };
  const maxSpeechText = cloudSpeech.profile.max_text_length || 5000;
  const textLength = speechTextLength(text);
  const textTooLong = textLength > maxSpeechText;
  const [cloneName, setCloneName] = useState("");
  const [showVoiceClone, setShowVoiceClone] = useState(false);
  const cloneHeading = useRef<HTMLHeadingElement>(null);
  const voiceHeading = useRef<HTMLHeadingElement>(null);
  const voiceViewChanged = useRef(false);
  useEffect(() => {
    if (!voiceViewChanged.current) { voiceViewChanged.current = true; return; }
    const frame = requestAnimationFrame(() => (showVoiceClone ? cloneHeading : voiceHeading).current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [showVoiceClone]);
  useEffect(() => { if (initialJobId) { setSelectedJob(initialJobId); requestAnimationFrame(() => document.querySelector(".cloud-history")?.scrollIntoView({ block: "start" })); } }, [initialJobId]);
  const [archiving, setArchiving] = useState("");
  const [busy, setBusy] = useState("");
  const [phase, setPhase] = useState<CloudGenerationPhase | null>(null);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useTransientNotice(active);
  const [loading, setLoading] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [importKind, setImportKind] = useState<"voice" | "avatar" | "avatar_image" | "reference_audio" | null>(null);
  const [emotionImport, setEmotionImport] = useState(false);
  const alive = useRef(true);
  const activeRef = useRef(active); activeRef.current = active;
  const callbacks = useRef({ onAuthError, onArchived }); callbacks.current = { onAuthError, onArchived };
  const selections = useRef({ voice: selectedVoiceId, avatar: selectedAvatarId });
  selections.current = { voice: selectedVoiceId, avatar: selectedAvatarId };
  const locked = useRef(false);
  const archiveLocked = useRef(false);
  const archiveRevision = useRef(0);
  const reading = useRef<Promise<CloudContext> | null>(null);
  const pendingRequest = useRef<string | null>(null);
  const acceptedJobs = useRef(new Map<string, CloudJob>());
  const savedRef = useRef(saved); savedRef.current = saved;
  const [currentLookupPending, setCurrentLookupPending] = useState(false);
  const lastTerminal = useRef("");
  const fail = useCallback((failure: unknown) => {
    if (!alive.current) return;
    if (failure instanceof ApiError && isAuthenticationError(failure)) callbacks.current.onAuthError(failure);
    else if (activeRef.current) setError(failure instanceof Error ? failure : "云端操作失败，请重试。");
  }, []);
  const refresh = useCallback(async () => {
    if (reading.current) return reading.current;
    if (alive.current) setLoading(true);
    const revision = archiveRevision.current;
    const pending = Promise.all([cloudMediaApi.context(), api<{ items: MediaAsset[] }>("/media/assets")]).then(async ([value, local]) => {
      if (userId && value.user_id !== userId) {
        if (alive.current) setCurrentLookupPending(true);
        throw new ApiError(409, "generation_account_changed", "当前账号已变化，请返回当前任务后重试。");
      }
      let lookupPending = false;
      for (const [savedId, requestId] of [[savedRef.current.narrationJobId, savedRef.current.narrationRequestId], [savedRef.current.videoJobId, savedRef.current.videoRequestId]]) {
        if (!requestId) continue;
        const listed = value.jobs.find(item => (item.request_id || item.requestId) === requestId);
        if (listed) { acceptedJobs.current.set(listed.id, listed); continue; }
        const jobId = savedId || [...acceptedJobs.current.values()].find(item => (item.request_id || item.requestId) === requestId)?.id;
        if (!jobId) continue;
        let known = acceptedJobs.current.get(jobId);
        try {
          const response = await cloudMediaApi.job(jobId);
          if ((response.job.request_id || response.job.requestId) !== requestId) throw new Error("原任务编号与当前记录不一致，请核对原任务。");
          known = response.job; acceptedJobs.current.set(jobId, known);
        } catch { lookupPending = true; }
        if (known && (known.request_id || known.requestId) === requestId) value.jobs.push(known);
      }
      if (alive.current) setCurrentLookupPending(lookupPending);
      // A list requested before a download finished may still say pending.
      // Keep the newer task result until a subsequent metadata read confirms it.
      if (!alive.current || revision !== archiveRevision.current) return value;
      setContext(value); setAssets(local.items);
      setVoiceId(previous => selections.current.voice ?? (previous || value.voices.find(item => item.status === "ready")?.voice_asset_id || local.items.find(item => item.kind === "voice")?.id || ""));
      setAvatarId(previous => selections.current.avatar ?? (previous || local.items.find(item => item.kind === "avatar")?.id || ""));
      if (pendingRequest.current && value.jobs.some(item => (item.request_id || item.requestId) === pendingRequest.current)) {
        pendingRequest.current = null; setUncertain(false); setError("");
        setNotice("已找到之前提交的任务，正在更新进度。");
      }
      const terminal = value.jobs.filter(item => ["succeeded", "failed"].includes(item.status)).map(item => `${item.id}:${item.status}`).join(",");
      if (terminal !== lastTerminal.current) { cloudPointsChanged(); callbacks.current.onArchived?.(); }
      lastTerminal.current = terminal;
      return value;
    }).finally(() => { reading.current = null; if (alive.current) setLoading(false); });
    reading.current = pending;
    return pending;
  }, []);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { if (selectedVoiceId !== undefined) { setVoiceId(selectedVoiceId); setCloneName(""); } }, [selectedVoiceId]);
  useEffect(() => { if (selectedAvatarId !== undefined) setAvatarId(selectedAvatarId); }, [selectedAvatarId]);
  const unavailable = useAutomaticRefresh(active, refresh, value => value.jobs.some(cloudJobRunning) || Boolean(value.unresolved_submissions?.length), failure => {
    if (failure instanceof ApiError && isAuthenticationError(failure)) callbacks.current.onAuthError(failure);
  });

  const voices = assets.filter(asset => asset.kind === "voice");
  const avatars = assets.filter(asset => asset.kind === "avatar" || asset.kind === "avatar_image");
  const sample = voices.find(asset => asset.id === voiceId);
  const avatar = avatars.find(asset => asset.id === avatarId);
  const [avatarType, setAvatarType] = useState<"avatar" | "avatar_image">("avatar");
  useEffect(() => { if(avatar) setAvatarType(avatar.kind as "avatar" | "avatar_image"); }, [avatar?.id, avatar?.kind]);
  const photo = avatar ? avatar.kind === "avatar_image" : avatarType === "avatar_image";
  function switchAvatarType(kind: "avatar" | "avatar_image") {setAvatarType(kind);chooseAvatar(avatars.find(item => item.kind === kind)?.id || "");}
  const quality = saved.quality ?? "economy";
  const setQuality = (v: "economy" | "advanced") => setField("quality", v);
  useEffect(() => { if (saved.quality === undefined && context) setQuality(cloudOperationReady(context, "economy_avatar") ? "economy" : "advanced"); }, [saved.quality, !!context]);
  const economy = photo && quality === "economy";
  const avatarOperation = photo ? economy ? "economy_avatar" : "photo_avatar" : videoAvatarOperation(context);
  const localAudios = assets.filter(asset => asset.kind === "reference_audio");
  const readyVoice = context?.voices.find(item => item.voice_asset_id === voiceId && item.status === "ready");
  const readyAvatar = context?.avatars?.find(item => item.avatar_asset_id === avatarId && item.status === "ready");
  const jobs = (context?.jobs || []).filter(item => mode === "studio" || (mode === "voice" ? !["lip_sync", "photo_avatar", "economy_avatar"].includes(item.operation) : ["lip_sync", "photo_avatar", "economy_avatar"].includes(item.operation)));
  const job = jobs.find(item => item.id === selectedJob) || (historyOnly && !initialJobId ? jobs[0] : undefined);
  const audios = (context?.jobs || []).filter(item => item.operation === "tts" && item.status === "succeeded");
  const audioDuration = audioId.startsWith("asset:") ? localAudios.find(item => item.id === audioId.slice(6))?.duration : audios.find(item => item.id === audioId)?.result?.durationSeconds;
  const clonePending = context?.jobs.some(item => item.operation === "voice_clone" && (cloudJobRunning(item) || item.status === "reconciliation_required"));
  const unresolved = context?.unresolved_submissions || [];
  const draftBlocked = ["conflict", "error"].includes(draft.status.state);
  const disabled = Boolean(busy || uncertain || unresolved.length || draftBlocked || currentLookupPending);
  const speechInput = { text, voice: sample, modelCode: cloudSpeech.modelCode, values: speechValues, assets };
  const ownNarration = saved.narrationRequestId ? (context?.jobs || []).find(item => (item.request_id || item.requestId) === saved.narrationRequestId) : undefined;
  const currentAudio = audios.find(item => item.id === audioId);
  const audioValid = saved.audioMode === "existing" ? (audioId.startsWith("asset:") ? localAudios.some(item => item.id === audioId.slice(6)) : !!currentAudio) : matchesSpeechInput(currentAudio, speechInput);
  const narrationRunning = ownNarration && (cloudJobRunning(ownNarration) || ownNarration.status === "reconciliation_required");
  const currentVideo = saved.videoRequestId ? (context?.jobs || []).find(item => (item.request_id || item.requestId) === saved.videoRequestId) : undefined;
  const videoRunning = currentVideo && (cloudJobRunning(currentVideo) || currentVideo.status === "reconciliation_required");
  const latestInput = useRef("");
  const inputSignature = stableGenerationInput({ text, voiceId, voiceVersion: sample?.version, avatarId, audioId, audioMode: saved.audioMode, modelCode: saved.modelCode, speechValues, quality });
  latestInput.current = inputSignature;
  useEffect(() => {
    if (saved.audioMode === "current" && ownNarration?.status === "succeeded" && matchesSpeechInput(ownNarration, speechInput) && audioId !== ownNarration.id && !matchesSpeechInput(currentAudio, speechInput)) setAudioId(ownNarration.id);
  }, [ownNarration?.id, ownNarration?.status, inputSignature, assets]);

  async function paid(operation: CloudOperation) {
    if (locked.current || !context || disabled || operation === "tts" && narrationRunning || ["lip_sync", "photo_avatar", "economy_avatar"].includes(operation) && (videoRunning || !audioValid)) return;
    locked.current = true; setBusy(operation); setError(""); setNotice("");
    const signature = latestInput.current;
    const isCurrent = () => alive.current && activeRef.current && latestInput.current === signature;
    try {
      const input: Omit<CloudQuoteInput, "request_id"> = { operation };
      if (operation === "voice_clone") Object.assign(input, { voice_asset_id: voiceId, name: cloneName.trim() || sample?.name });
      if (operation === "tts") {
        const selected = selectedCloudSpeechModel(context, cloudSpeech.modelCode);
        if (!selected.enabled || speechConflicts(selected.speech, speechValues, text).length) return;
        Object.assign(input, { voice_asset_id: voiceId, text, ...cloudSpeechQuoteFields(cloudSpeech.modelCode, speechValues) });
      }
      if (operation === "lip_sync" || operation === "photo_avatar" || operation === "economy_avatar") Object.assign(input, { avatar_asset_id: avatarId, ...(audioId.startsWith("asset:") ? { audio_asset_id: audioId.slice(6) } : { audio_job_id: audioId }) });
      const prepared = await confirmCloudGeneration({ input, confirm, isCurrent, accountId: userId || context.user_id,
        onContext: value => { if (alive.current) setContext(value); }, onPhase: (value, progress) => { if (alive.current) { setPhase(value); setUploadProgress(progress ?? null); } },
        summary: { durationSeconds: ["lip_sync", "photo_avatar", "economy_avatar"].includes(operation) ? audioDuration : undefined } });
      if (!prepared) return;
      const result = await submitConfirmedCloudGeneration(prepared, { onPhase: setPhase, beforeSubmit: requestId => {
        if (!isCurrent()) return false;
        const persisted = operation === "tts" ? draft.update(previous => ({ ...previous, narrationRequestId: requestId, narrationJobId: undefined, audioMode: "current" }))
          : operation !== "voice_clone" ? draft.update(previous => ({ ...previous, videoRequestId: requestId, videoJobId: undefined })) : true;
        if (!persisted) throw new Error("当前设置未保存，请先处理草稿提示后再生成。尚未提交任务。");
        pendingRequest.current = requestId;
        return true;
      } });
      if (!result) return;
      acceptedJobs.current.set(result.id, result);
      pendingRequest.current = null;
      if (!alive.current) return;
      setSelectedJob(result.id); setUncertain(false);
      if (operation === "tts") setField("narrationJobId", result.id);
      else if (operation !== "voice_clone") setField("videoJobId", result.id);
      setContext(previous => previous ? { ...previous, jobs: [result, ...previous.jobs.filter(item => item.id !== result.id)] } : previous);
      cloudPointsChanged();
      await refresh().catch(() => {});
    } catch (failure) {
      if (failure instanceof CloudGenerationUncertain) {
        pendingRequest.current = failure.requestId;
        setUncertain(true);
        setError("提交结果尚未确认。正在自动恢复原任务；确认前已暂停新提交，避免重复扣费。若持续无法恢复，请联系管理员核对。");
        try { await refresh(); } catch { /* Keep the request unresolved until a successful read. */ }
      } else {
        pendingRequest.current = null; fail(failure);
      }
    } finally { locked.current = false; if (alive.current) { setBusy(""); setPhase(null); } }
  }
  async function registerAvatar() {
    if (!avatar || locked.current) return;
    locked.current = true; setBusy("register"); setError(""); setNotice("");
    try {
      setPhase("uploading"); setUploadProgress(null);
      await cloudMediaApi.registerAvatar(avatar.id, crypto.randomUUID(), photo ? "avatar_image" : "avatar_video", {
        isCurrent: () => alive.current && activeRef.current,
        onProgress: (value, progress) => { if (alive.current) { setPhase(value); setUploadProgress(value === "uploading" && progress && progress.bytesTotal > 0 ? progress.bytesDone * 100 / progress.bytesTotal : null); } },
      });
      if (alive.current) setNotice("形象已在本机登记。");
      await refresh().catch(() => {});
    } catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) { setBusy(""); setPhase(null); } }
  }
  async function recoverSubmission(requestId: string) {
    if (locked.current) return;
    locked.current = true; setBusy("recover"); setError(""); setNotice("");
    const accountId = context?.user_id || "";
    try {
      if (!context) return;
      const result = await recoverCloudSubmission(context, requestId);
      if (!alive.current) return;
      if (result.job) {
        acceptedJobs.current.set(result.job.id, result.job);
        if (savedRef.current.narrationRequestId === requestId) setField("narrationJobId", result.job.id);
        if (savedRef.current.videoRequestId === requestId) setField("videoJobId", result.job.id);
      }
      if (pendingRequest.current === requestId) pendingRequest.current = null;
      setUncertain(false); if (result.job) setSelectedJob(result.job.id);
      setNotice(result.production_job ? "原制作项目的提交已恢复，请返回原项目查看同一任务的进度。" : "已核对并恢复原提交，继续跟踪同一任务。");
      cloudPointsChanged();
    } catch (failure) {
      if (definitiveCloudRejection(failure) && alive.current) { try { clearCloudIntent(accountId, requestId); } catch { /* Keep a visible durable guard. */ } pendingRequest.current = null; setUncertain(false); setError(""); }
      fail(failure);
    } finally {
      try { await refresh(); } catch (failure) { fail(failure); }
      locked.current = false; if (alive.current) setBusy("");
    }
  }
  async function archiveResult(identifier: string) {
    if (archiveLocked.current) return;
    archiveLocked.current = true; setArchiving(identifier);
    try {
      const result = await cloudMediaApi.job(identifier);
      if (!alive.current) return;
      archiveRevision.current++;
      setContext(previous => previous ? { ...previous, jobs: previous.jobs.map(item => item.id === identifier ? result.job : item) } : previous);
      if (result.job.file_url?.startsWith("/api/") && result.job.archive_status !== "failed") {
        callbacks.current.onArchived?.();
        setNotice("结果已保存到本机，可以预览或下载。没有重新生成或扣费。");
      }
    } catch (failure) {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) {
        callbacks.current.onAuthError(failure);
      } else {
        archiveRevision.current++;
        const message = failure instanceof Error ? failure.message : "结果尚未保存到本机，请检查网络和磁盘空间后重试。";
        setContext(previous => previous ? { ...previous, jobs: previous.jobs.map(item => item.id === identifier ? { ...item, archive_status: "failed", archive_error: { message } } : item) } : previous);
      }
    } finally {
      archiveLocked.current = false;
      if (alive.current) setArchiving("");
    }
  }
  const profile = cloudSpeech.profile;
  const incompatible = speechConflicts(profile, speechValues, text).length > 0;
  const setText = (value: string) => onTextChange ? onTextChange(value) : setLocalText(value);
  const chooseVoice = (value: string) => { setVoiceId(value); setCloneName(""); onVoiceChange?.(value); };
  const chooseAvatar = (value: string) => { setAvatarId(value); onAvatarChange?.(value); };
  const voiceSelection = <VoicePicker assets={voices} value={voiceId} onChange={chooseVoice} disabled={disabled} active={active && !historyOnly}
    optionNotes={Object.fromEntries(voices.filter(item => cloudSpeech.requiresVoiceClone && !context?.voices.some(voice => voice.voice_asset_id === item.id && voice.status === "ready")).map(item => [item.id, "需先克隆"]))} />;
  function chooseExistingAudio(id: string) { draft.update(previous => ({ ...previous, audioMode: "existing", audioId: id })); }
  function currentTask(item: CloudJob | undefined, action: string) {
    if (!item) return null;
    const progress = cloudJobRunning(item) ? item.progress : undefined;
    return <GenerationStatus action={action} status={progress?.phase || (item.status === "submitting" ? "preparing" : item.status)} stage={progress?.phase === "finalizing" ? `正在保存${item.operation === "tts" ? "声音" : "视频"}` : cloudWaitCopy(progress).stage || item.stage}
      progress={progress?.phase === "running" ? progress.percent : undefined} detail={progress?.stale ? "进度暂未更新，仍在查询原任务。" : cloudWaitCopy(progress).detail}
      startedAt={item.created_at || item.createdAt} error={item.error?.message} active={active}
      actions={<button type="button" className="text-button" onClick={() => { setSelectedJob(item.id); const history = document.querySelector<HTMLDetailsElement>(".cloud-history"); if (history) { history.open = true; history.scrollIntoView({ block: "nearest" }); } }}>查看任务</button>}>
      <CloudBillingNotice billing={item.result?.billing} jobId={item.id} />
      {item.status === "succeeded" && item.file_url?.startsWith("/api/") && <>{item.operation === "tts" ? <AudioPreview controls preload="metadata" src={item.file_url} aria-label="当前配音结果" /> : <MediaPreview controls preload="metadata" src={item.file_url} aria-label="当前视频结果" />}<FileDownloadLink fileUrl={item.file_url}>下载{item.operation === "tts" ? "声音" : "视频"}</FileDownloadLink></>}
      {item.result?.canRetryAssembly && <AvatarAssemblyStatus job={item} disabled={disabled} onUpdated={async () => { await refresh(); }} />}
      {mode === "studio" && item.operation === "tts" && item.status === "succeeded" && matchesSpeechInput(item, speechInput) && audioId !== item.id && <button type="button" className="secondary" disabled={disabled} onClick={() => draft.update(previous => ({ ...previous, audioMode: "current", audioId: item.id }))}>使用这段配音</button>}
    </GenerationStatus>;
  }
  const cloneControls = readyVoice ? null : <div className={compactVoice ? "cloud-clone-setup" : undefined}>
    {compactVoice && <strong>首次使用该声音，先完成云端克隆</strong>}
    <label>克隆声音名称<input value={cloneName} disabled={disabled} maxLength={100} placeholder={sample?.name || "我的声音"} onChange={event => setCloneName(event.target.value)} /></label>
    <p className="cloud-help">使用 10–30 秒清晰人声。</p>
    <button type="button" className="primary" disabled={disabled || !sample || Boolean(clonePending) || !cloudOperationReady(context, "voice_clone")} onClick={() => void paid("voice_clone")}>{busy === "voice_clone" ? "正在准备生成…" : clonePending ? "正在克隆声音…" : cloudGenerationActions.voice_clone}</button>
  </div>;
  const audioControls = <div className="cloud-video-submit">
          <div className="cloud-audio-heading"><button type="button" className="text-button" disabled={disabled} onClick={() => { setEmotionImport(false); setImportKind("reference_audio"); }}>导入配音</button></div>
          <div className="generation-audio-source" role="group" aria-label="配音来源"><button type="button" disabled={disabled} aria-pressed={saved.audioMode === "current"} onClick={() => draft.update(previous => ({ ...previous, audioMode: "current", audioId: ownNarration?.status === "succeeded" && matchesSpeechInput(ownNarration, speechInput) ? ownNarration.id : "" }))}>当前正文生成</button><button type="button" disabled={disabled} aria-pressed={saved.audioMode === "existing"} onClick={() => draft.update(previous => ({ ...previous, audioMode: "existing", audioId: "" }))}>选择已有音频</button></div>
          {saved.audioMode === "existing" ? <><label>已生成配音<select aria-label="已生成配音" value={audioId} disabled={disabled} onChange={event => chooseExistingAudio(event.target.value)}><option value="">选择已完成或导入的配音</option>{localAudios.map(item => <option key={item.id} value={`asset:${item.id}`}>{item.name}{item.duration != null ? ` · ${item.duration.toFixed(1)} 秒` : ""}</option>)}{audios.map(item => <option key={item.id} value={item.id}>{item.speech_input?.text.slice(0, 28) || item.name || "历史配音"} · {item.created_at || item.createdAt ? new Date(item.created_at || item.createdAt!).toLocaleString("zh-CN") : item.id.slice(0, 8)}</option>)}</select></label><p className="cloud-help">本次视频使用所选音频，口播内容以音频为准。</p></> : !audioId ? <p className="cloud-help">先用当前正文生成声音，或选择已有音频。</p> : !audioValid ? <p className="cloud-alert cloud-error" role="status">正文、声音或参数已变化，请重新生成配音，或明确选择使用已有音频。</p> : <p className="cloud-help">{currentAudio?.result?.durationSeconds != null ? `${currentAudio.result.durationSeconds.toFixed(1)} 秒` : "当前配音"}</p>}
          {currentAudio?.speech_input && <details><summary>查看配音原文</summary><p className="cloud-audio-source-text">{currentAudio.speech_input.text}</p></details>}
          {audios.find(item => item.id === audioId)?.file_url?.startsWith("/api/") && <AudioPreview controls preload="none" aria-label="驱动配音试听" src={audios.find(item => item.id === audioId)?.file_url} />}
          {audioId.startsWith("asset:") && <AudioPreview controls preload="none" aria-label="导入配音试听" src={`/api/media/assets/${encodeURIComponent(audioId.slice(6))}/file`} />}
          </div>;
  const archiveControl = job?.status === "succeeded" && job.operation !== "voice_clone" && !job.file_url?.startsWith("/api/") && <div className="cloud-archive-state">
    <p className="cloud-help">云端生成已完成。保存到本机后可预览或下载；此操作不会重新生成或扣费。</p>
    <CloudMediaDownloadProgress jobId={job.id} active={active} downloading={archiving === job.id} onAuthError={onAuthError} />
    {job.archive_error?.message && <p className="cloud-alert cloud-error" role="alert">{job.archive_error.message}</p>}
    <button type="button" className="secondary" disabled={Boolean(archiving)} onClick={() => void archiveResult(job.id)}>{archiving === job.id ? "正在保存到本机…" : job.archive_status === "failed" ? "重试保存到本机" : "保存到本机"}</button>
  </div>;
  return <div className={`cloud-media cloud-media-${mode}${compactVoice ? " cloud-media-compact" : ""}`}>
    <div className="cloud-media-summary"><div><strong>{historyOnly ? "云端生成记录" : mode === "voice" ? "云端声音克隆与配音" : mode === "avatar" ? "云端数字人形象" : "云端数字人视频"}</strong></div>{(loading && !context || unavailable) && <small className="cloud-help" role="status">{unavailable ? "记录暂未更新，正在自动重试" : "正在读取…"}</small>}</div>
    <AsyncTaskNotice label={unresolved.length ? `有 ${unresolved.length} 项云端提交待核对` : currentLookupPending ? "原任务需要重新核对" : error ? "云端处理需要关注" : draftBlocked ? "制作设置需要重新读取" : phase ? cloudGenerationStage(phase, uploadProgress) : unavailable ? "云端记录暂未更新" : context && !context.capabilities.enabled && !cloudSpeech.ready ? "云端服务暂未就绪" : "云端处理提示"}
      scopeKey={`${userId || context?.user_id || ""}:${mode}`} active={active && Boolean(unresolved.length || currentLookupPending || error || draftBlocked || phase || unavailable || notice || context && !context.capabilities.enabled && !cloudSpeech.ready)}>
      {unavailable && <p className="cloud-help">{context ? "云端记录暂未更新，正在自动重试。" : "暂时无法读取云端记录，本机素材仍可使用。"}<button type="button" className="secondary" disabled={loading} onClick={() => void refresh().catch(fail)}>重新加载</button></p>}
      {error && <p className="cloud-error">{error}</p>}
      {currentLookupPending && <p>暂时无法读取原任务，新的生成已暂停。<button type="button" className="secondary" onClick={() => void refresh().catch(fail)}>重新核对原任务</button></p>}
      {draftBlocked && <p className="cloud-error">{draft.status.message}<button type="button" className="secondary" onClick={() => void confirm({ title: "重新读取已保存的设置？", message: "当前输入仍保留在页面。请先复制需要保留的文字，再读取另一窗口保存的设置。", confirmLabel: "重新读取", cancelLabel: "继续编辑" }).then(ok => { if (ok) draft.reload(); })}>重新读取设置</button></p>}
      {phase && <GenerationStatus action={busy === "register" ? "准备形象" : busy === "tts" ? "生成声音" : busy === "voice_clone" ? "克隆声音" : "生成视频"} status="preparing" stage={cloudGenerationStage(phase, uploadProgress)} progress={phase === "uploading" ? uploadProgress : null} active={active} />}
      {notice && <p>{notice}</p>}
      {unresolved.length > 0 && <p>上次提交的结果还未确认，已暂停新的付费生成。请先查看上次任务，避免重复扣费。</p>}
      {unresolved.map(item => <div className="cloud-recovery" key={item.request_id}><span>{cloudOperationNames[item.operation]} · {item.status === "submitting" ? "提交中" : "待核对"}</span><button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recoverSubmission(item.request_id)}>核对并恢复原提交</button></div>)}
      {context && !context.capabilities.enabled && !cloudSpeech.ready && <p>云端服务暂未就绪，正在自动检查；持续不可用时请联系管理员。</p>}
    </AsyncTaskNotice>
    {!historyOnly && mode === "studio" && showVoiceClone && <section className="cloud-panel cloud-clone-page" aria-labelledby="cloud-clone-heading">
      <div className="cloud-panel-heading"><h3 id="cloud-clone-heading" ref={cloneHeading} tabIndex={-1}>声音克隆</h3><button type="button" className="secondary" onClick={() => setShowVoiceClone(false)}>返回数字人视频</button></div>
      <p className="cloud-help">添加声音样本并完成克隆后，返回数字人视频选择这个声音。口播稿和制作设置会保留。</p>
      <button type="button" className="text-button" disabled={disabled} onClick={() => setImportKind("voice")}>添加声音样本</button>
      {voiceSelection}{cloneControls}
    </section>}
    {!historyOnly && !showVoiceClone && <div className="cloud-media-steps">
      {mode !== "avatar" && !compactVoice && <section className={`cloud-panel${mode === "studio" ? " cloud-studio-voice" : ""}`}>
        <div className="cloud-panel-heading"><h3 ref={voiceHeading} tabIndex={-1}><span>1</span>{mode === "studio" ? "选择声音" : "声音克隆"}</h3><button type="button" className="text-button" disabled={disabled} onClick={() => mode === "studio" ? setShowVoiceClone(true) : setImportKind("voice")}>{mode === "studio" ? "声音克隆" : "添加声音样本"}</button></div>
        {voiceSelection}
        {mode === "studio" ? <>
          {cloudSpeech.requiresVoiceClone && !readyVoice && (sample || !voices.length) && <p className="cloud-help">{sample ? "这个声音还未完成克隆，请先前往声音克隆。" : "还没有声音，请先前往声音克隆添加一个。"}</p>}
        </> : cloneControls}
      </section>}
      {initialJobId && context && !job && <p role="status" className="cloud-help">这条记录暂未读取到，请稍后刷新；已保存的作品仍可在内容中心查看。</p>}
      {mode !== "avatar" && <section className={mode === "studio" ? "cloud-panel cloud-studio-narration" : "cloud-panel"}>
        <div className="cloud-panel-heading"><h3>{!compactVoice && <span>2</span>}{compactVoice ? "云端声音合成" : "生成配音"}</h3>{compactVoice ? <button type="button" className="text-button" disabled={disabled} onClick={() => onAddVoice ? onAddVoice() : setImportKind("voice")}>添加声音样本</button> : <span className="cloud-badge">云端配音</span>}</div>
        {compactVoice && <>{voiceSelection}{sample && cloudSpeech.requiresVoiceClone ? cloneControls : !voices.length && <p className="cloud-help">还没有声音，请先添加声音样本。</p>}</>}
        <CloudSpeechModelSelect context={context} value={cloudSpeech.modelCode} onChange={cloudSpeech.setModelCode} disabled={disabled} />
        <label className="cloud-script-editor">口播文本<textarea aria-label="口播文本" rows={7} aria-invalid={textTooLong || undefined} disabled={disabled} value={text} onChange={event => setText(event.target.value)} placeholder="输入数字人要说的话…" /></label>
        <p className="cloud-help" role="status">{textLength} / {maxSpeechText} 字</p>
        <SpeechControls profile={profile} values={speechValues} text={text} disabled={disabled} onChange={setSpeechValues}
          emotionAudioOptions={assets.filter(item => item.kind === "voice" || item.kind === "reference_audio").map(item => ({id:item.id,name:item.name,url:`/api/media/assets/${encodeURIComponent(item.id)}/file`}))} />
        {profile.controls.emotion_reference?.supported && <button type="button" className="text-button" disabled={disabled} onClick={() => { setEmotionImport(true); setImportKind("reference_audio"); }}>添加情绪参考</button>}

        <button type="button" className={mode === "studio" && audioValid ? "secondary" : "primary"} disabled={disabled || narrationRunning || incompatible || textTooLong || !text.trim() || !sample || cloudSpeech.requiresVoiceClone && !readyVoice || !cloudSpeech.ready} onClick={() => void paid("tts")}>{busy === "tts" && phase ? cloudGenerationStage(phase, uploadProgress) : ownNarration?.status === "reconciliation_required" ? "正在核对原声音任务" : narrationRunning ? "正在生成声音…" : cloudGenerationActions.tts}</button>
        {currentTask(ownNarration, "生成声音")}
      </section>}
      {mode === "studio" && <AvatarVideoComposer assets={assets} active={active} execution="cloud" cloud={context}
        settings={{ avatarId, type: photo ? "avatar_image" : "avatar", mode: "single", quality: saved.quality, shots: [] }}
        onChange={value => {
          if (value.type) setAvatarType(value.type);
          if (value.avatarId !== undefined) chooseAvatar(value.avatarId);
          if (value.quality) setQuality(value.quality);
        }}
        audio={{ id: audioId, duration: audioDuration, valid: audioValid }} audioControls={audioControls}
        blocked={disabled} running={!!videoRunning}
        stage={busy === avatarOperation && phase ? cloudGenerationStage(phase, uploadProgress) : currentVideo?.status === "reconciliation_required" ? "正在核对原视频任务" : undefined}
        onAdd={setImportKind} onGenerate={plan => paid(plan.operation!)}
        result={<AvatarVideoResult value={cloudAvatarResult(currentVideo)} active={active} blocked={disabled}
          onRefresh={async () => { await refresh(); }} onSaved={async () => { callbacks.current.onArchived?.(); }}>
          {currentVideo?.status === "succeeded" && !currentVideo.file_url?.startsWith("/api/") && <><CloudMediaDownloadProgress jobId={currentVideo.id} active={active} downloading={archiving === currentVideo.id} onAuthError={onAuthError} />
            {currentVideo.archive_error?.message && <p className="cloud-error" role="alert">{currentVideo.archive_error.message}</p>}
            <button type="button" className="secondary" disabled={!!archiving} onClick={() => void archiveResult(currentVideo.id)}>{archiving ? "正在保存到本机…" : "保存到本机"}</button></>}
        </AvatarVideoResult>}
      />}
      {mode === "avatar" && <section className="cloud-panel"><div className="cloud-panel-heading"><h3>登记形象</h3></div>
        <AvatarSelection assets={avatars} value={avatarId} onChange={chooseAvatar} type={photo ? "avatar_image" : "avatar"} onTypeChange={switchAvatarType} onAdd={setImportKind} disabled={disabled} active={active && !historyOnly}>
          {photo && <AvatarQualityMode value={quality} onChange={setQuality} disabled={disabled} available={cloudOperationReady(context, "economy_avatar")} />}
        </AvatarSelection>
        {!readyAvatar && <button type="button" className="secondary" disabled={disabled || !avatar || !context?.capabilities.enabled} onClick={() => void registerAvatar()}>{busy === "register" ? "正在上传并校验…" : "免费登记云端形象"}</button>}
      </section>}
    </div>}
    {initialJobId && context && !job && <p role="status" className="cloud-help">这条记录暂未读取到，请稍后刷新；已保存的作品仍可在内容中心查看。</p>}
    {mode !== "avatar" && <details className="cloud-panel cloud-history" open={historyOnly || !!initialJobId || undefined}><summary>生成记录与历史版本</summary>{!context ? <p className="cloud-help" role="status">正在读取云端记录…</p> : !jobs.length ? <p className="cloud-help">还没有生成记录。</p> : <div className="cloud-job-layout"><div className="cloud-job-list" aria-label="云端任务">{jobs.map(item => <button type="button" key={item.id} className={item.id === job?.id ? "is-selected" : ""} aria-pressed={item.id === job?.id} onClick={() => setSelectedJob(item.id)}><strong>{cloudOperationNames[item.operation]} · {item.result?.billing?.status === "awaiting_confirmation" ? "费用自动结算中" : item.result?.billing?.status === "awaiting_cost" ? "正在核对费用" : cloudJobStatus(item)}</strong><small>{cloudSettlement(item)}</small><small>{item.created_at || item.createdAt ? new Date(item.created_at || item.createdAt!).toLocaleString("zh-CN") : item.id.slice(0, 12)}</small></button>)}</div>{job && <div className="cloud-job-result" aria-live="polite"><strong>{cloudOperationNames[job.operation]} · {cloudJobStatus(job)}</strong><p>{job.stage || cloudSettlement(job)}</p><CloudTaskProgress progress={job.progress} action={job.operation === "tts" ? "生成声音" : "生成视频"} resultLabel={job.operation === "tts" ? "声音" : "视频"} active={active} /><AvatarAssemblyStatus key={`${job.id}:${job.result?.canRetryAssembly}`} job={job} disabled={disabled} onUpdated={async () => { await refresh(); }} /><CloudBillingNotice billing={job.result?.billing} jobId={job.id} />{cloudTimingNotice(job) && <p className="cloud-help" role="status">{cloudTimingNotice(job)}</p>}{cloudJobRunning(job) && !job.progress && <p className="cloud-help">离开此页面不会中断生成。</p>}{job.status === "reconciliation_required" && !job.result?.billing && !job.timing?.timedOut && <p className="cloud-alert cloud-error">任务结果待确认，请在原服务核对，避免重复提交。</p>}{job.error?.message && !(job.timing?.timedOut && job.error.code === "cloud_task_timeout") && <p className="cloud-alert cloud-error">{job.error.message}</p>}{archiveControl}<div className="cloud-template-actions">{job && (job.result?.templateAssetId || job.result?.assetId && ["photo_avatar", "lip_sync", "economy_avatar"].includes(job.operation)) && <SaveAvatarTemplate key={job.id} jobId={job.id} disabled={disabled} onSaved={async () => { await refresh(); callbacks.current.onArchived?.(); }} />}</div>{job.status === "succeeded" && job.file_url?.startsWith("/api/") && <>{job.operation === "tts" ? <AudioPreview controls preload="metadata" src={job.file_url} aria-label="云端配音结果" /> : <MediaPreview controls preload="metadata" src={job.file_url} aria-label="云端数字人视频结果" />}<FileDownloadLink className="secondary" fileUrl={job.file_url}>{job.operation === "tts" ? "下载配音" : "下载视频"}</FileDownloadLink>{job.operation === "tts" && mode === "studio" && !historyOnly && <button type="button" className="secondary" onClick={() => chooseExistingAudio(job.id)}>{audioId === job.id ? "已选为驱动音频" : "用于数字人视频"}</button>}{job.media_job_id && <p className="cloud-help">视频已收入「我的作品」，可继续发布。</p>}</>}</div>}</div>}</details>}
    {active && importKind && <AssetImportDialog kind={importKind} label={emotionImport ? "情绪参考" : undefined} onClose={() => { setImportKind(null); setEmotionImport(false); }} onAuthError={onAuthError} onImported={async asset => { if (asset.kind === "voice") chooseVoice(asset.id); else if (asset.kind === "reference_audio") { if (emotionImport) setSpeechValues(previous => ({ ...previous, emotion_audio_asset_id: asset.id })); else chooseExistingAudio(`asset:${asset.id}`); } else chooseAvatar(asset.id); await refresh(); callbacks.current.onArchived?.(); }} />}
  </div>;
}
