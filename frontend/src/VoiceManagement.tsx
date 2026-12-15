import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { AudioPreview } from "./MediaPreview";
import { FileDownloadLink } from "./LocalFileActions";
import { notifyFailure, useTransientNotice } from "./Notifications";
import { useCallback, useEffect, useId, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { ApiError } from "./api";
import { importManagedAsset, managedAssetUrl, managementApi, VoiceSampleStatusUnknownError, type ManagedAsset, type VoiceSynthesisJob } from "./management-api";
import { audioSelectionEnd, useAudioSamplePreview } from "./audio-sample-preview";
import "./management-pages.css";
import { CloudFeedback, useCloudProduction } from "./production/CloudProduction";
import { cloudMediaApi, cloudOperationReady, cloudSettlement, definitiveCloudRejection, type CloudJob } from "./cloud-media-api";
import SpeechControls from "./SpeechControls";
import { speechConflicts, speechTextLength, type SpeechValues } from "./speech-controls";
import { cloudGenerationActions } from "./cloud-user-copy";
import CloudSpeechModelSelect, { cloudSpeechQuoteFields, selectedCloudSpeechModel, useCloudSpeechModels } from "./CloudSpeechModelSelect";
import GenerationStatus from "./generation/GenerationStatus";
import CloudTaskProgress from "./CloudTaskProgress";
import CloudBillingNotice from "./CloudBillingNotice";
import CloudMediaDownloadProgress from "./CloudMediaDownloadProgress";
import VoicePicker from "./generation/VoicePicker";
import { submitConfirmedCloudGeneration, CloudGenerationUncertain } from "./generation/cloud-generation";
import { recoverCloudSubmission } from "./cloud-submission-recovery";
import { clearCloudIntent } from "./cloud-submission-intents";
import { requireNarrationAccount, type NarrationBinding } from "./generation/narration-binding";
import { matchesSpeechInput, stableGenerationInput } from "./generation/speech-source";
import { voiceJobModelLabel } from "./voice-model-label";

export interface VoiceManagementProps {
  narration?: NarrationBinding;
  initialJobId?: string; initialRequestKey?: string;
  active?: boolean;
  onAuthError: (error: unknown) => void;
  onOpenSettings?: () => void;
}

const time = (seconds: number) => {
  const safe = Number.isFinite(seconds) ? Math.max(0, seconds) : 0;
  return Math.floor(safe / 60) + ":" + String(Math.floor(safe % 60)).padStart(2, "0");
};
const size = (bytes?: number) => bytes == null ? "" : bytes >= 1024 * 1024
  ? (bytes / 1024 / 1024).toFixed(1) + " MB" : (bytes / 1024).toFixed(0) + " KB";
const running = (job?: VoiceSynthesisJob | null) => job?.status === "queued" || job?.status === "running";
const awaitingResult = (job?: VoiceSynthesisJob | null) => running(job) || job?.status === "reconciliation_required";
type VoiceExecutionPointer = { accountId: string; requestId: string; jobId?: string };
const voiceExecutionKey = (accountId: string) => `superip.voice-execution.v1:${encodeURIComponent(accountId)}`;
type DisplayJob = VoiceSynthesisJob & Pick<CloudJob, "archive_status" | "archive_error"> & { cloudDirect?: boolean; remote?: CloudJob };
function cloudDisplayJob(job: CloudJob): DisplayJob {
  return { id: job.id, status: job.status === "submitting" ? "queued" : job.status, execution: "cloud", cloudDirect: true, remote: job,
    request_id: job.request_id || job.requestId, points: job.points, stage: job.stage, error: job.error, created_at: job.created_at || job.createdAt,
    archive_status: job.archive_status, archive_error: job.archive_error,
    model_code: job.speech_input?.model_code || job.model_code,
    file_url: job.file_url?.startsWith("/api/") ? job.file_url : undefined, output: { duration: job.result?.durationSeconds } };
}

export default function VoiceManagement({ active = true, onAuthError, initialJobId, initialRequestKey, narration }: VoiceManagementProps) {
  const [view, setView] = useState<"library" | "add" | "synthesis">(narration ? "synthesis" : "library");
  const cloud = useCloudProduction(active && !narration?.disabled && view === "synthesis", onAuthError);
  const standaloneSpeech = useCloudSpeechModels(cloud.context);
  const narrationModel = selectedCloudSpeechModel(cloud.context, narration?.value.modelCode);
  const cloudSpeech = narration ? { ...standaloneSpeech, modelCode: narration.value.modelCode,
    setModelCode: (modelCode: string) => { narration.change({ modelCode }); }, model: narrationModel,
    profile: narrationModel.speech, ready: narrationModel.enabled, requiresVoiceClone: narrationModel.requires_voice_clone } : standaloneSpeech;
  const viewId = useId();
  const views = [{ id: "library", label: "声音库" }, { id: "add", label: "添加声音" }, { id: "synthesis", label: "声音合成" }] as const;
  const [assets, setAssets] = useState<ManagedAsset[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState("");
  const [actionStartedAt, setActionStartedAt] = useState<string | null>(null);
  const [cloudAction, setCloudAction] = useState<"tts" | "voice_clone" | null>(null);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useTransientNotice(active);
  const [tab, setTab] = useState<"upload" | "record">("upload");
  const [file, setFile] = useState<File | null>(null);
  const [fileUrl, setFileUrl] = useState("");
  const [name, setName] = useState("");
  const [duration, setDuration] = useState(0);
  const [start, setStart] = useState(0);
  const [end, setEnd] = useState(0);
  const decodedPreview = useAudioSamplePreview(file);
  const peaks = decodedPreview?.peaks ?? null;
  const [recording, setRecording] = useState(false);
  const [recordStarting, setRecordStarting] = useState(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const [standaloneVoice, setStandaloneVoice] = useState("");
  const [standaloneText, setStandaloneText] = useState("");
  const [standaloneValues, setStandaloneValues] = useState<SpeechValues>({ speed: 1, emotion: "neutral" });
  const selectedVoice = narration?.value.voiceId ?? standaloneVoice;
  const text = narration?.value.text ?? standaloneText;
  const speechValues = narration?.value.speech ?? standaloneValues;
  const setSelectedVoice = (voiceId: string) => { if (narration) narration.change({ voiceId }); else setStandaloneVoice(voiceId); };
  const setText = (value: string) => { if (narration) narration.change({ text: value }); else setStandaloneText(value); };
  const setSpeechValues = (speech: SpeechValues) => { if (narration) narration.change({ speech }); else setStandaloneValues(speech); };
  const [usingNarration, setUsingNarration] = useState(false);
  const narrationUseLock = useRef(false);
  const [job, setJob] = useState<DisplayJob | null>(null);
  const handledHistory = useRef("");
  useEffect(() => {
    const key = initialRequestKey || initialJobId;
    if (!active || !initialJobId || handledHistory.current === key) return;
    let cancelled = false;
    setView("synthesis"); setJob(null);
    void managementApi.synthesisJob(initialJobId).then(result => { if (!cancelled) { setJob(result.job);
      if (narration?.value.localJob?.id === result.job.id && result.job.execution !== "cloud") setCurrentExecution(result.job);
      handledHistory.current = key || ""; } }).catch(error => {
      if (!cancelled) { setError(error instanceof Error ? error : "声音任务读取失败，请重试。"); if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error); }
    });
    return () => { cancelled = true; };
  }, [active, initialJobId, initialRequestKey]);
  // History selection is only a preview. It must never release an unfinished submission.
  const [currentExecution, setCurrentExecution] = useState<DisplayJob | null>(null);
  const [executionPointer, setExecutionPointer] = useState<VoiceExecutionPointer | null>(null);
  const [trackingError, setTrackingError] = useScopedError();
  const [trackingReady, setTrackingReady] = useState(false);
  const [checkingExecution, setCheckingExecution] = useState(false);
  const trackingAccount = useRef("");
  const synthesisLock = useRef(false);
  const [archivingId, setArchivingId] = useState("");
  const archiveLock = useRef(false);
  const [jobs, setJobs] = useState<VoiceSynthesisJob[]>([]);
  const [editingId, setEditingId] = useState("");
  const [editingName, setEditingName] = useState("");
  const audio = useRef<HTMLAudioElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const recordPending = useRef(false);
  const stream = useRef<MediaStream | null>(null);
  const recordingStarted = useRef(0);
  const upload = useRef<AbortController | null>(null);
  const sourceCache = useRef<{ file: File; id: string; duration: number } | null>(null);
  const alive = useRef(true);
  const isActive = useRef(active); isActive.current = active;

  function viewKeys(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const next = event.key === "ArrowRight" ? (index + 1) % views.length : event.key === "ArrowLeft" ? (index + views.length - 1) % views.length : event.key === "Home" ? 0 : event.key === "End" ? views.length - 1 : null;
    if (next === null || busy || recording || recordStarting) return;
    event.preventDefault(); setView(views[next].id);
    document.getElementById(`${viewId}-${views[next].id}-tab`)?.focus();
  }

  function fail(reason: unknown) {
    if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
    else if (active && alive.current) { setError(reason instanceof Error ? reason : "操作未完成，请重试。"); }
  }

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const result = await managementApi.assets();
      if (alive.current) setAssets(result.items);
      return result.items;
    } catch (reason) {
      if (alive.current) {
        if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
        else if (active && alive.current) notifyFailure(reason);
      }
    } finally {
      if (alive.current) setLoading(false);
    }
    return null;
  }, [onAuthError]);

  useEffect(() => { alive.current = true; return () => {
    alive.current = false;
    upload.current?.abort();
    if (recorder.current?.state === "recording") recorder.current.stop();
    stream.current?.getTracks().forEach(track => track.stop());
  }; }, []);
  useEffect(() => { if (active) void refresh(); }, [active, refresh]);
  useEffect(() => {
    if (!active) return;
    void managementApi.synthesisJobs()
      .then(history => {
        if (!alive.current) return;
        setJobs(history.items);
      }).catch(reason => { if (alive.current) fail(reason); });
  }, [active]);
  useEffect(() => {
    if (!active) {
      if (recorder.current?.state === "recording") recorder.current.stop();
      stream.current?.getTracks().forEach(track => track.stop());
    }
  }, [active]);
  useEffect(() => {
    if (!cloud.context) return;
    setJob(previous => {
      if (!previous?.cloudDirect) return previous;
      const latest = cloud.context!.jobs.find(item => item.id === previous.id);
      if (!latest) return previous;
      const updated = cloudDisplayJob(latest);
      if (latest.status === "succeeded" && !updated.file_url && latest.archive_status === "pending"
          && previous.archive_status === "failed") {
        return { ...updated, archive_status: "failed", archive_error: previous.archive_error };
      }
      return updated;
    });
  }, [cloud.context]);
  useEffect(() => {
    const accountId = cloud.context?.user_id;
    if (!accountId) return;
    if (trackingAccount.current !== accountId) {
      trackingAccount.current = accountId;
      setExecutionPointer(null); setCurrentExecution(previous => previous?.cloudDirect ? null : previous); setTrackingError(""); setTrackingReady(false);
      try {
        const raw = localStorage.getItem(voiceExecutionKey(accountId));
        if (raw) {
          const value = JSON.parse(raw) as VoiceExecutionPointer;
          if (value.accountId !== accountId || typeof value.requestId !== "string" || !value.requestId || value.jobId !== undefined && typeof value.jobId !== "string") throw new Error("invalid execution pointer");
          setExecutionPointer(value);
        }
      } catch { setTrackingError("上次声音任务的记录暂时无法读取，请恢复本机存储后重新核对。"); }
      finally { setTrackingReady(true); }
    }
  }, [cloud.context?.user_id]);
  useEffect(() => {
    if (!executionPointer || executionPointer.accountId !== cloud.context?.user_id || currentExecution && !currentExecution.cloudDirect && awaitingResult(currentExecution)) return;
    const found = cloud.context.jobs.find(item => item.operation === "tts" &&
      (executionPointer.jobId === item.id || executionPointer.requestId === (item.request_id || item.requestId)));
    if (!found) return;
    const updated = cloudDisplayJob(found);
    setCurrentExecution(updated);
    setJob(previous => !previous || previous.id === found.id ? updated : previous);
  }, [cloud.context, executionPointer]);
  useEffect(() => {
    if (!file) { setFileUrl(""); return; }
    const url = URL.createObjectURL(file);
    setFileUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  useEffect(() => {
    if (!decodedPreview) return;
    setEnd(previous => audioSelectionEnd(decodedPreview.duration, previous, duration));
    setDuration(decodedPreview.duration);
  }, [decodedPreview]);
  useEffect(() => {
    if (!recording) return;
    const timer = window.setInterval(() => setRecordSeconds(Math.floor((Date.now() - recordingStarted.current) / 1000)), 250);
    return () => window.clearInterval(timer);
  }, [recording]);
  useEffect(() => {
    if (!active) return;
    const ids = [...new Set([currentExecution, job].filter(item => item && !item.cloudDirect && awaitingResult(item)).map(item => item!.id))];
    if (!ids.length) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      for (const id of ids) {
        try {
          const result = await managementApi.synthesisJob(id);
          if (stopped || !alive.current) return;
          setJob(previous => previous?.id === id ? result.job : previous);
          setCurrentExecution(previous => previous?.id === id ? result.job : previous);
          setJobs(previous => previous.map(item => item.id === id ? result.job : item));
        } catch (reason) { if (!stopped && alive.current) fail(reason); }
      }
      if (!stopped) timer = setTimeout(() => void poll(), 2000);
    }
    timer = setTimeout(() => void poll(), 2000);
    return () => { stopped = true; clearTimeout(timer); };
  }, [active, currentExecution?.id, currentExecution?.status, job?.id, job?.status]);

  function choose(value?: File) {
    if (!value) return;
    if (value.size > 50 * 1024 * 1024) { setError("声音文件不能超过 50 MB。"); return; }
    setFile(value);
    setName(value.name.replace(/\.[^.]+$/, "").slice(0, 100));
    setDuration(0); setStart(0); setEnd(0); setError(""); setNotice("");
    sourceCache.current = null;
  }
  function drop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    if (!busy && !recording) choose(event.dataTransfer.files[0]);
  }
  async function beginRecording() {
    if (busy || recordPending.current || recordStarting || recording || recorder.current) return;
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setError("当前环境无法使用麦克风，请上传声音文件。"); return;
    }
    recordPending.current = true; setRecordStarting(true); setError("");
    let acquired: MediaStream | null = null;
    try {
      acquired = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!alive.current || !isActive.current) { acquired.getTracks().forEach(track => track.stop()); return; }
      stream.current = acquired;
      const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find(type => MediaRecorder.isTypeSupported(type));
      const instance = new MediaRecorder(acquired, mime ? { mimeType: mime } : undefined);
      const chunks: BlobPart[] = [];
      instance.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
      instance.onstop = () => {
        acquired?.getTracks().forEach(track => track.stop());
        stream.current = null; recorder.current = null;
        if (!alive.current) return;
        setRecording(false);
        const seconds = (Date.now() - recordingStarted.current) / 1000;
        if (!chunks.length || seconds < 0.2) { setError("录音太短，请重新录制。"); return; }
        const extension = instance.mimeType.includes("mp4") ? "m4a" : "webm";
        const value = new File([new Blob(chunks, { type: instance.mimeType })], "录制声音." + extension, { type: instance.mimeType });
        choose(value);
      };
      instance.onerror = () => {
        acquired?.getTracks().forEach(track => track.stop());
        stream.current = null; recorder.current = null; setRecording(false);
        if (alive.current) setError("录音中断，请重新录制。");
      };
      recorder.current = instance;
      recordingStarted.current = Date.now(); setRecordSeconds(0); setRecording(true);
      instance.start(250);
    } catch (reason) {
      acquired?.getTracks().forEach(track => track.stop());
      stream.current = null; recorder.current = null;
      if (alive.current) setError(reason instanceof Error ? reason : "无法打开麦克风，请检查授权。");
    } finally { recordPending.current = false; if (alive.current) setRecordStarting(false); }
  }
  function selectStart(value: number) {
    if (!duration) return;
    const next = Math.min(Math.max(0, value), Math.max(0, duration - 0.1));
    setStart(next);
    if (end <= next) setEnd(Math.min(duration, next + 0.1));
    else if (end - next > 30) setEnd(Math.min(duration, next + 30));
  }
  function selectEnd(value: number) {
    if (!duration) return;
    setEnd(Math.min(duration, start + 30, Math.max(start + 0.1, value)));
  }
  async function previewSelection() {
    if (!audio.current || !file) return;
    try {
      audio.current.currentTime = start;
      await audio.current.play();
    } catch { setError("无法播放所选片段，请检查文件。"); }
  }
  async function saveVoice() {
    if (!file || busy || recording || !name.trim()) return;
    if (duration && (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || end - start > 30 || end > duration + 0.1)) {
      setError("请选择 30 秒以内的有效片段。"); return;
    }
    const controller = new AbortController(); upload.current = controller;
    setActionStartedAt(new Date().toISOString()); setBusy(true); setPhase("正在上传声音…"); setError(""); setNotice("");
    const previousVoiceIds = new Set(assets.filter(asset => asset.kind === "voice").map(asset => asset.id));
    let sourceId = "";
    try {
      const source = sourceCache.current?.file === file ? sourceCache.current :
        (await importManagedAsset(file, "reference_audio", name.trim(), "", controller.signal)).asset;
      sourceId = source.id;
      sourceCache.current = { file, id: sourceId, duration: source.duration || 0 };
      if (controller.signal.aborted) return;
      if (!duration) {
        if (!source.duration || !Number.isFinite(source.duration)) throw new Error("本机无法读取声音时长，请换一个有效的音视频文件。");
        setDuration(source.duration); setEnd(Math.min(30, source.duration));
        setNotice("本机已读取文件时长。请核对起止位置，然后再保存声音样本。");
        return;
      }
      upload.current = null; setPhase("正在截取并保存样本…");
      const result = await managementApi.voiceSample({ asset_id: sourceId, start, end, name: name.trim() });
      await refresh();
      setSelectedVoice(result.asset.id);
      setFile(null); setName(""); setStart(0); setEnd(0); setDuration(0);
      if (input.current) input.current.value = "";
      setView("library"); setNotice("声音样本已保存，可在声音库中试听或用于合成。");
    } catch (reason) {
      if (reason instanceof VoiceSampleStatusUnknownError) {
        const current = await refresh();
        const found = current?.find(asset => asset.kind === "voice" && !previousVoiceIds.has(asset.id)
          && asset.name === name.trim() && asset.source?.asset_id === sourceId
          && Math.abs((asset.source.start ?? -1) - start) < 0.01
          && Math.abs((asset.source.end ?? -1) - end) < 0.01);
        if (found) {
          setSelectedVoice(found.id); setFile(null); setName(""); setStart(0); setEnd(0); setDuration(0);
          if (input.current) input.current.value = "";
          setView("library"); setNotice("声音样本已保存。");
        } else setError(reason);
      } else fail(reason);
    }
    finally { upload.current = null; if (alive.current) { setBusy(false); setPhase(""); } }
  }
  async function synthesize() {
    if (narration?.disabled || synthesisLock.current || busy || synthesisPending || !cloud.context || cloud.busy || (cloud.uncertain || !trackingReady || trackingError)) return;
    if (!selectedVoice) { setError("请先选择声音样本。"); return; }
    if (!text.trim() || speechTextLength(text) > maxTextLength) { setError(`请输入 1–${maxTextLength} 字的合成文本。`); return; }
    const conflicts = speechConflicts(profile, speechValues, text);
    if (conflicts.length) { setError(conflicts.join(" ")); return; }
    if (missingEmotionReference) { setError("情绪参考音频已不可用，请重新选择。"); return; }
    if (!cloudSpeech.ready || cloudSpeech.requiresVoiceClone && !readyVoice) return;
    synthesisLock.current = true;
    setError(""); setNotice("");
    setCloudAction("tts"); setActionStartedAt(new Date().toISOString());
    try {
      if (narration) await requireNarrationAccount(narration.userId);
      const input = { operation: "tts" as const, voice_asset_id: selectedVoice, text, ...cloudSpeechQuoteFields(cloudSpeech.modelCode, speechValues) };
      await cloud.quote(input, async (quote, context) => {
        const pointer: VoiceExecutionPointer = { accountId: context.user_id!, requestId: crypto.randomUUID() };
        persistExecution(pointer);
        try {
          const submitted = await submitConfirmedCloudGeneration({ context, quote, input }, { requestId: pointer.requestId });
          if (submitted && alive.current) {
            const displayed = cloudDisplayJob(submitted);
            setCurrentExecution(displayed); setJob(displayed);
            try { persistExecution({ ...pointer, jobId: submitted.id }); }
            catch { setError("声音任务已提交，本机记录暂未更新；可通过原任务编号继续核对。"); }
          }
        } catch (reason) {
          if (!(reason instanceof CloudGenerationUncertain)) {
            try { localStorage.removeItem(voiceExecutionKey(pointer.accountId)); setExecutionPointer(null); }
            catch { setTrackingError("本机记录暂未更新，请核对原任务后继续。"); }
          }
          throw reason;
        }
      });
    } finally { synthesisLock.current = false; if (alive.current) setCloudAction(null); }
  }
  function persistExecution(pointer: VoiceExecutionPointer) {
    const value = JSON.stringify(pointer);
    try {
      localStorage.setItem(voiceExecutionKey(pointer.accountId), value);
      if (localStorage.getItem(voiceExecutionKey(pointer.accountId)) !== value) throw new Error("write not saved");
    } catch { throw new Error("声音任务的记录未能保存，已停止生成。请恢复本机存储后重试。"); }
    setExecutionPointer(pointer);
  }
  async function checkCurrentExecution() {
    if (checkingExecution || cloud.busy) return;
    setCheckingExecution(true); setError("");
    let restoringSubmission: VoiceExecutionPointer | null = null;
    try {
      let pointer = executionPointer;
      if (trackingError && cloud.context?.user_id) {
        const raw = localStorage.getItem(voiceExecutionKey(cloud.context.user_id));
        pointer = raw ? JSON.parse(raw) as VoiceExecutionPointer : null;
        if (pointer && (pointer.accountId !== cloud.context.user_id || typeof pointer.requestId !== "string" || !pointer.requestId || pointer.jobId !== undefined && typeof pointer.jobId !== "string")) throw new Error("上次声音任务的记录暂时无法读取，请先恢复本机存储。");
        setExecutionPointer(pointer); setTrackingError("");
      }
      if (!pointer && currentExecution && !currentExecution.cloudDirect) {
        const result = await managementApi.synthesisJob(currentExecution.id);
        if (!alive.current) return;
        setCurrentExecution(result.job); setJob(result.job);
      } else if (pointer) {
        const id = pointer.jobId || (currentExecution?.request_id === pointer.requestId ? currentExecution.id : undefined);
        if (id) {
          const result = await cloudMediaApi.job(id);
          if (!alive.current) return;
          if (result.job.operation !== "tts" || (result.job.request_id || result.job.requestId) !== pointer.requestId) throw new Error("这条记录与原声音任务不一致，请稍后重试。");
          const updated = cloudDisplayJob(result.job);
          setCurrentExecution(updated); setJob(updated);
        } else {
          if (!cloud.context || cloud.context.user_id !== pointer.accountId) throw new Error("当前账号已变化，请返回当前任务后重试。");
          restoringSubmission = pointer;
          const result = await recoverCloudSubmission(cloud.context, pointer.requestId);
          restoringSubmission = null;
          if (result.job && alive.current) {
            const updated = cloudDisplayJob(result.job);
            setCurrentExecution(updated); setJob(updated);
            try { persistExecution({ ...pointer, jobId: result.job.id }); }
            catch { setError("原声音任务已找到，本机记录暂未更新，请稍后重试保存。"); }
          }
        }
        await cloud.refresh({ force: true });
      }
    } catch (reason) {
      // Only a submission replay rejection proves that this unknown request was not accepted.
      // A failed GET for an already accepted job must retain the original pointer.
      if (restoringSubmission && !restoringSubmission.jobId && definitiveCloudRejection(reason)) {
        try {
          const key = voiceExecutionKey(restoringSubmission.accountId);
          const raw = localStorage.getItem(key);
          if (raw && (JSON.parse(raw) as VoiceExecutionPointer).requestId !== restoringSubmission.requestId) throw new Error("pointer changed");
          localStorage.removeItem(key);
          if (localStorage.getItem(key) !== null) throw new Error("pointer not removed");
          clearCloudIntent(restoringSubmission.accountId, restoringSubmission.requestId);
          setExecutionPointer(previous => previous?.requestId === restoringSubmission!.requestId ? null : previous);
          setTrackingError("");
          await cloud.refresh({ force: true });
        } catch { setTrackingError("原提交已被拒绝，但本机记录暂未清理，请恢复本机存储后重新核对。"); }
      }
      fail(reason);
    }
    finally { if (alive.current) setCheckingExecution(false); }
  }
  async function cloneVoice() {
    if (narration?.disabled || cloud.busy || !selectedVoice) return;
    setCloudAction("voice_clone"); setActionStartedAt(new Date().toISOString()); setError("");
    try { if (narration) await requireNarrationAccount(narration.userId); await cloud.clone(selectedVoice, voices.find(item => item.id === selectedVoice)?.name || "我的声音"); }
    catch (reason) { fail(reason); }
    finally { if (alive.current) setCloudAction(null); }
  }
  async function cancelSynthesis(target = job) {
    if (!target || !running(target) || target.cloudDirect) return;
    setError("");
    try {
      const result = await managementApi.cancelSynthesis(target.id);
      setJob(previous => previous?.id === target.id ? result.job : previous);
      setCurrentExecution(previous => previous?.id === target.id ? result.job : previous);
      setJobs(previous => previous.map(item => item.id === result.job.id ? result.job : item));
      setNotice("配音任务已取消。");
    } catch (reason) { fail(reason); }
  }
  async function saveCloudResult() {
    if (!job?.cloudDirect || job.status !== "succeeded" || archiveLock.current) return;
    const id = job.id;
    archiveLock.current = true; setArchivingId(id);
    setJob(previous => previous?.id === id ? { ...previous, archive_status: "pending", archive_error: null } : previous);
    try {
      const result = await cloudMediaApi.job(id);
      if (!alive.current) return;
      setJob(previous => previous?.id === id ? cloudDisplayJob(result.job) : previous);
      // Invalidate a context read begun before this download, so its old
      // pending archive cannot overwrite the newly saved result.
      await cloud.refresh({ force: true });
    } catch (reason) {
      if (!alive.current) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setJob(previous => previous?.id === id ? { ...previous,
        archive_status: previous.file_url ? "ready" : "failed",
        archive_error: { message: reason instanceof Error ? reason.message : "保存到本机失败，请重试。" } } : previous);
    } finally { archiveLock.current = false; if (alive.current) setArchivingId(""); }
  }
  async function saveEdit(asset: ManagedAsset) {
    if (!editingName.trim()) { setError("请填写声音名称。"); return; }
    setBusy(true); setError("");
    try { await managementApi.updateAsset(asset, editingName.trim(), asset.notes || ""); await refresh(); setEditingId(""); setNotice("声音名称已更新。"); }
    catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  async function remove(asset: ManagedAsset) {
    if (!window.confirm("从素材库移除“" + asset.name + "”？本机源文件会保留。")) return;
    setBusy(true); setError("");
    try { await managementApi.removeAsset(asset); await refresh(); if (selectedVoice === asset.id) setSelectedVoice(""); setNotice("声音记录已移除，源文件保留。"); }
    catch (reason) { fail(reason); } finally { setBusy(false); }
  }

  const voices = assets.filter(asset => asset.kind === "voice");
  const emotionAudioOptions = assets.filter(asset => asset.kind === "voice" || asset.kind === "reference_audio")
    .map(asset => ({ id: asset.id, name: asset.name, url: managedAssetUrl(asset) }));
  const profile = cloudSpeech.profile;
  const maxTextLength = profile.max_text_length || 5000;
  const textLength = speechTextLength(text);
  const missingEmotionReference = Boolean(speechValues.emotion_audio_asset_id && !emotionAudioOptions.some(item => item.id === speechValues.emotion_audio_asset_id));
  const incompatible = speechConflicts(profile, speechValues, text).length > 0 || missingEmotionReference;
  const history: DisplayJob[] = [...jobs, ...(cloud.context?.jobs || []).filter(item => item.operation === "tts" && !jobs.some(saved => saved.cloud_job_id === item.id)).map(cloudDisplayJob)]
    .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
  const readyVoice = cloud.context?.voices.some(item => item.voice_asset_id === selectedVoice && item.status === "ready");
  const cloning = cloud.context?.jobs.some(item => item.operation === "voice_clone" && ["queued", "submitting", "running", "reconciliation_required"].includes(item.status));
  const pointerPending = Boolean(executionPointer && (!currentExecution?.cloudDirect || currentExecution.request_id !== executionPointer.requestId));
  const synthesisPending = pointerPending || awaitingResult(currentExecution);
  const canGenerate = Boolean(cloud.context) && !incompatible && textLength <= maxTextLength && trackingReady && !trackingError && (!cloudSpeech.requiresVoiceClone || readyVoice) && cloudSpeech.ready && !cloud.uncertain;
  const sampleValid = !!file && !!name.trim() && duration > 0 && end > start && end - start <= 30;
  const canPrepareSample = !!file && !!name.trim() && (!duration || sampleValid);
  const resultUrl = job?.file_url || job?.output?.file_url || (job?.status === "succeeded" && !job.cloudDirect
    ? "/api/management/voice-synthesis/" + encodeURIComponent(job.id) + "/file" : "");
  const remoteJob = job?.remote || cloud.context?.jobs.find(item => item.id === job?.cloud_job_id);
  const selectedVoiceAsset = voices.find(item => item.id === selectedVoice);
  const emotionReference = assets.find(item => item.id === speechValues.emotion_audio_asset_id);
  const referenceKey = selectedVoice ? stableGenerationInput({ voice: selectedVoiceAsset ? { id: selectedVoiceAsset.id, version: selectedVoiceAsset.version } : null,
    emotion: emotionReference ? { id: emotionReference.id, version: emotionReference.version } : null }) : undefined;
  useEffect(() => {
    if (active && narration && referenceKey && narration.value.referenceKey !== referenceKey) narration.change({ referenceKey });
  }, [active, referenceKey, narration?.value.referenceKey]);
  const narrationMatches = Boolean(narration && job?.status === "succeeded" && (job.cloudDirect || job.execution === "cloud")
    && matchesSpeechInput(remoteJob, { text, voice: selectedVoiceAsset, modelCode: cloudSpeech.modelCode, values: speechValues, assets }));
  const narrationBusy = busy || cloud.busy || synthesisPending || checkingExecution || usingNarration || Boolean(archivingId) || recording || recordStarting;
  const reportNarrationBusy = narration?.onBusy;
  useEffect(() => { reportNarrationBusy?.(active && narrationBusy); return () => { reportNarrationBusy?.(false); }; }, [active, narrationBusy, reportNarrationBusy]);
  async function useNarration() {
    if (!narration || narration.disabled || narrationUseLock.current || !narrationMatches || !job || !resultUrl) return;
    narrationUseLock.current = true; setUsingNarration(true); setError("");
    try { await narration.onUse({ jobId: job.id, fileUrl: resultUrl, localAssetId: remoteJob?.local_asset_id,
      name: text.trim().slice(0, 40) || "口播配音", duration: remoteJob?.result?.durationSeconds ?? job.output?.duration }); }
    catch (reason) { fail(reason); }
    finally { narrationUseLock.current = false; if (alive.current) setUsingNarration(false); }
  }
  const activeClones = (cloud.context?.jobs || []).filter(item => item.operation === "voice_clone" && ["queued", "submitting", "running", "reconciliation_required"].includes(item.status));
  const feedback = <>{error && <div className="mgmt-alert mgmt-alert-error" role="alert">{error}</div>}
    {notice && <div className="mgmt-alert mgmt-alert-success" role="status">{notice}</div>}</>;
  return <div className={`mgmt-page mgmt-voice${narration ? " mgmt-voice-embedded" : ""}`}>
    <h1 className="mgmt-visually-hidden">声音管理</h1>
    {narration && view !== "synthesis" && <button type="button" className="text-button" disabled={narrationBusy} onClick={() => setView("synthesis")}>返回口播配音</button>}
    <div className="mgmt-view-bar" hidden={Boolean(narration)}><div className="mgmt-view-tabs" role="tablist" aria-label="声音管理功能">
      {views.map((item, index) => <button type="button" key={item.id} role="tab" id={`${viewId}-${item.id}-tab`}
        aria-selected={view === item.id} aria-controls={`${viewId}-${item.id}-panel`} tabIndex={view === item.id ? 0 : -1}
        disabled={busy || recording || recordStarting} onKeyDown={event => viewKeys(event, index)} onClick={() => setView(item.id)}>{item.label}{item.id === "library" && <span>{voices.length}</span>}</button>)}
    </div></div>
    <div role="tabpanel" id={`${viewId}-add-panel`} aria-labelledby={`${viewId}-add-tab`} hidden={view !== "add"} className="mgmt-voice-add">

      <section className="mgmt-panel"><div className="mgmt-panel-heading"><span className="mgmt-panel-icon">↑</span><div><h2>声音样本</h2><p>上传或录制清晰的人声，截取 30 秒以内的片段</p></div></div>
        <div className="mgmt-panel-body">
          <div className="mgmt-tabs" role="tablist" aria-label="声音来源"><button type="button" role="tab" aria-selected={tab === "upload"} onClick={() => setTab("upload")}>上传音频</button><button type="button" role="tab" aria-selected={tab === "record"} onClick={() => setTab("record")}>直接录音</button></div>
          {tab === "upload" ? <div className="mgmt-drop" onDragOver={event => event.preventDefault()} onDrop={drop}>
            <span className="mgmt-drop-icon" aria-hidden="true">♫</span><strong>点击或拖拽音频、视频文件到这里</strong><small>支持 MP3、WAV、M4A、MP4、MOV 等格式 · 不超过 50 MB</small><small>云端克隆请选择 10–30 秒清晰人声</small>
            <button type="button" className="mgmt-outline-button" disabled={busy || recording} onClick={() => input.current?.click()}>选择本机文件</button>
            <input ref={input} hidden type="file" accept="audio/*,video/*,.mp3,.wav,.m4a,.mp4,.mov,.webm" onChange={event => choose(event.target.files?.[0])} />
          </div> : <div className="mgmt-record"><span className={"mgmt-record-orb" + (recording ? " is-recording" : "")} aria-hidden="true">●</span><strong>{recording ? "正在录音…" : "使用麦克风录制声音"}</strong><span>{recording ? time(recordSeconds) : "录音结束后可试听和截取"}</span><button type="button" className={recording ? "mgmt-danger-button" : "mgmt-outline-button"} disabled={busy || recordStarting} onClick={() => recording ? recorder.current?.stop() : void beginRecording()}>{recording ? "停止录音" : recordStarting ? "正在打开麦克风…" : "开始录音"}</button></div>}
          {file && <div className="mgmt-sample-editor">
            <div className="mgmt-file-line"><strong>{file.name}</strong><span>{size(file.size)} · {time(duration)}</span><button type="button" disabled={busy} onClick={() => { setFile(null); setDuration(0); setName(""); }}>移除</button></div>
            <AudioPreview ref={audio} controls preload="metadata" src={fileUrl} aria-label="声音原文件试听"
              onLoadedMetadata={event => { const total = decodedPreview?.duration ?? event.currentTarget.duration; if (Number.isFinite(total) && total > 0) { setEnd(previous => audioSelectionEnd(total, previous, duration)); setDuration(total); } }}
              onTimeUpdate={event => { if (event.currentTarget.currentTime >= end && end > start) event.currentTarget.pause(); }} />
            <div className="mgmt-sample-help">声音预览与裁剪 <span>拖动下面的起点和终点，保存时只提取选中片段。</span></div>
            {peaks && <div className="mgmt-wave" aria-hidden="true"><div className="mgmt-wave-selection" style={{ left: (duration ? start / duration * 100 : 0) + "%", width: (duration ? (end - start) / duration * 100 : 0) + "%" }} />{peaks.map((peak, index) => <i key={index} style={{ height: Math.max(5, peak * 100) + "%" }} />)}</div>}
            <div className="mgmt-trim-inputs"><label>起点 <input type="range" min="0" max={Math.max(0.1, duration)} step="0.1" value={start} disabled={!duration || busy} onChange={event => selectStart(Number(event.target.value))} /><input className="mgmt-time-number" type="number" aria-label="起点秒数" min="0" max={duration} step="0.1" value={start.toFixed(1)} disabled={!duration || busy} onChange={event => selectStart(Number(event.target.value))} /> 秒</label><label>终点 <input type="range" min="0" max={Math.max(0.1, duration)} step="0.1" value={end} disabled={!duration || busy} onChange={event => selectEnd(Number(event.target.value))} /><input className="mgmt-time-number" type="number" aria-label="终点秒数" min="0" max={duration} step="0.1" value={end.toFixed(1)} disabled={!duration || busy} onChange={event => selectEnd(Number(event.target.value))} /> 秒</label></div>
            <div className="mgmt-selection-row"><button type="button" className="mgmt-outline-button" disabled={!sampleValid || busy} onClick={() => void previewSelection()}>▶ 试听选区</button><span className={sampleValid ? "mgmt-valid-duration" : "mgmt-invalid-duration"}>选中 {(end - start).toFixed(1)} 秒 / 最长 30 秒</span></div>
          </div>}
          <label className="mgmt-field">声音名称 <input value={name} maxLength={100} disabled={busy || recording} placeholder="例如：我的声音" onChange={event => setName(event.target.value)} /></label>
          <p className="mgmt-field-help">保存的是可供配音使用的声音样本，不会训练新模型。</p>
          {view === "add" && feedback}
          {view === "add" && busy && phase && <GenerationStatus action="保存声音样本" status="running" stage={phase} startedAt={actionStartedAt} active={active} />}
          <button type="button" className="mgmt-primary-button" disabled={!canPrepareSample || busy || recording} onClick={() => void saveVoice()}>{busy && phase ? phase : duration ? "保存声音样本" : "上传并读取时长"}</button>
          {busy && upload.current && <button type="button" className="mgmt-text-button" onClick={() => upload.current?.abort()}>取消上传</button>}
        </div>
      </section>
    </div>
    <div role="tabpanel" id={`${viewId}-synthesis-panel`} aria-labelledby={`${viewId}-synthesis-tab`} hidden={view !== "synthesis"}>
      <section className="mgmt-panel mgmt-voice-synthesis"><div className="mgmt-panel-heading"><span className="mgmt-panel-icon mgmt-icon-pink">♩</span><div><h2>{narration ? "口播内容与声音" : "声音合成"}</h2></div></div>
        <div className="mgmt-panel-body">
          {<CloudSpeechModelSelect context={cloud.context} value={cloudSpeech.modelCode} onChange={cloudSpeech.setModelCode} disabled={busy || cloud.busy || synthesisPending} />}
          <VoicePicker assets={voices} value={selectedVoice} disabled={busy || cloud.busy || synthesisPending}
            onChange={setSelectedVoice} onAdd={() => setView("add")} active={active && view === "synthesis"} />
          <label className="mgmt-field">{narration ? "口播内容" : "输入文本"}<textarea aria-label={narration ? "口播内容" : "输入文本"} rows={5} aria-invalid={textLength > maxTextLength || undefined} value={text} disabled={busy || cloud.busy || synthesisPending} placeholder="输入要生成配音的文字…" onChange={event => setText(event.target.value)} /></label><div className="mgmt-count" role="status">{textLength} / {maxTextLength} 字</div>
          <SpeechControls profile={profile} values={speechValues} text={text} disabled={busy || cloud.busy || synthesisPending} onChange={setSpeechValues} emotionAudioOptions={emotionAudioOptions} />
          {cloudSpeech.requiresVoiceClone && selectedVoice && !readyVoice && <div className="mgmt-voice-prepare"><p>首次使用需先克隆声音。</p><button type="button" className="mgmt-outline-button" disabled={busy || cloud.busy || cloning || cloud.uncertain || !cloudOperationReady(cloud.context, "voice_clone")} onClick={() => void cloneVoice()}>{cloning ? "正在克隆声音…" : cloudGenerationActions.voice_clone}</button></div>}
          {view === "synthesis" && feedback}
          {trackingError && <p className="mgmt-result-error" role="alert">{trackingError}<button type="button" className="mgmt-outline-button" disabled={checkingExecution || cloud.busy} onClick={() => void checkCurrentExecution()}>重新核对</button></p>}
          {synthesisPending && !cloud.busy && <GenerationStatus action="生成声音" status={pointerPending ? "reconciliation_required" : currentExecution!.status}
            stage={pointerPending || currentExecution?.status === "reconciliation_required" ? "原声音任务正在核对，暂不能再次生成。" : currentExecution?.stage}
            startedAt={pointerPending ? undefined : currentExecution?.created_at} active={active && view === "synthesis"}
            progress={pointerPending ? undefined : currentExecution?.execution === "cloud" ? currentExecution.remote?.progress?.phase === "running" ? currentExecution.remote.progress.percent : undefined : currentExecution?.progress}
            error={pointerPending ? undefined : currentExecution?.error?.message}
            actions={<><button type="button" className="mgmt-outline-button" disabled={checkingExecution || cloud.busy} onClick={() => void checkCurrentExecution()}>{checkingExecution ? "正在核对原任务…" : "核对原任务"}</button>
              {currentExecution && running(currentExecution) && currentExecution.execution !== "cloud" && <button type="button" className="mgmt-outline-button" disabled={checkingExecution} onClick={() => void cancelSynthesis(currentExecution)}>取消生成</button>}</>}>
            {!pointerPending && <CloudBillingNotice billing={currentExecution?.remote?.result?.billing} jobId={currentExecution?.cloudDirect ? currentExecution.id : currentExecution?.cloud_job_id} />}
          </GenerationStatus>}
          {<CloudFeedback cloud={cloud} hiddenRequestIds={executionPointer ? [executionPointer.requestId] : []} />}
          {view === "synthesis" && busy && phase && <GenerationStatus action={cloudAction === "voice_clone" ? "克隆声音" : "生成声音"} status="preparing"
            stage={phase} startedAt={actionStartedAt} active={active} />}
          {activeClones.map(item => <div key={item.id}>
            {item.progress ? <CloudTaskProgress progress={item.progress} action="克隆声音" resultLabel="声音" active={active && view === "synthesis"} />
              : <GenerationStatus action="克隆声音" status={item.status === "submitting" ? "preparing" : item.status} stage={item.stage}
                  startedAt={item.created_at || item.createdAt} error={item.error?.message} active={active && view === "synthesis"} />}
            <CloudBillingNotice billing={item.result?.billing} jobId={item.id} />
          </div>)}
          <button type="button" className="mgmt-primary-button" disabled={busy || cloud.busy || synthesisPending || !canGenerate || !selectedVoice || !text.trim()} onClick={() => void synthesize()}>{busy && phase ? phase : cloud.busy ? "正在确认生成…" : pointerPending || currentExecution?.status === "reconciliation_required" ? "正在核对原声音任务" : synthesisPending ? "正在生成声音…" : "生成声音"}</button>
          {job && (!synthesisPending || pointerPending || job.id !== currentExecution?.id) && <div className="mgmt-result"><strong>配音结果</strong>
            <p className="mgmt-field-help" data-testid="voice-result-model">声音模型：{voiceJobModelLabel(job, remoteJob)}</p>
            {running(job) && remoteJob?.progress ? <><CloudTaskProgress progress={remoteJob.progress} action="生成声音" resultLabel="声音" active={active && view === "synthesis"} />{job.error?.message && <p className="mgmt-result-error" role="alert">{job.error.message}</p>}</>
              : <GenerationStatus action="生成声音" status={job.status} stage={job.stage} startedAt={job.created_at}
                  progress={job.execution === "cloud" ? undefined : job.progress} error={job.error?.message} active={active && view === "synthesis"} />}
            <CloudBillingNotice billing={remoteJob?.result?.billing} jobId={remoteJob?.id || job.cloud_job_id} />
            {remoteJob && !remoteJob.result?.billing?.status && <p className="mgmt-field-help">{cloudSettlement(remoteJob)}</p>}
            {job.cloudDirect && job.status === "succeeded" && <CloudMediaDownloadProgress jobId={job.id} active={active && view === "synthesis"} downloading={archivingId === job.id} onAuthError={onAuthError} />}
            {running(job) && job.execution !== "cloud" && <button type="button" className="mgmt-outline-button" onClick={() => void cancelSynthesis()}>取消生成</button>}{job.execution === "cloud" && running(job) && !remoteJob?.progress && <p className="mgmt-field-help">离开此页面不会中断生成。</p>}{job.status === "reconciliation_required" && <p className="mgmt-result-error">任务结果待确认，请在原服务核对。</p>}{job.cloudDirect && job.status === "succeeded" && !resultUrl && <><p>云端已完成，保存到本机后可试听和下载，不会再次生成或扣点。</p>{job.archive_error?.message && <p className="mgmt-result-error">{job.archive_error.message}</p>}<button type="button" className="mgmt-outline-button" disabled={Boolean(archivingId)} onClick={() => void saveCloudResult()}>{archivingId === job.id ? "正在保存到本机…" : job.archive_status === "failed" ? "重试保存到本机" : "保存到本机"}</button></>}{job.status === "succeeded" && resultUrl && <><AudioPreview controls preload="metadata" src={resultUrl} aria-label="生成的配音" /><FileDownloadLink fileUrl={resultUrl}>另存音频</FileDownloadLink></>}</div>}
          {narration && job?.status === "succeeded" && resultUrl && <div className="replica-narration-use">
            {!narrationMatches && <p className="mgmt-field-help">文案、声音或参数与这段配音不一致。需要继续使用旧配音时，请从已有配音中选择。</p>}
            <button type="button" className="mgmt-primary-button" disabled={narration.disabled || narrationBusy || !narrationMatches} onClick={() => void useNarration()}>{usingNarration ? "正在选用配音…" : "使用这段配音"}</button>
          </div>}
          {!!history.length && <label className="mgmt-field">历史配音 <select aria-label="历史配音" value={job?.id || ""} onChange={event => setJob(history.find(item => item.id === event.target.value) || null)}><option value="">选择历史配音</option>{history.map(item => <option key={item.id} value={item.id}>{voiceJobModelLabel(item, cloud.context?.jobs.find(remote => remote.id === item.cloud_job_id))} · {new Date(item.created_at || Date.now()).toLocaleString("zh-CN")} · {item.status === "succeeded" ? "已完成" : item.status === "failed" ? "失败" : item.status === "running" ? "生成中" : item.status === "queued" ? "等待中" : item.status === "cancelled" ? "已取消" : item.status === "reconciliation_required" ? "待管理员核对" : "已中断"}</option>)}</select></label>}
        </div>
      </section>
    </div>
    <section role="tabpanel" id={`${viewId}-library-panel`} aria-labelledby={`${viewId}-library-tab`} hidden={view !== "library"} className="mgmt-panel mgmt-library"><div className="mgmt-panel-heading"><span className="mgmt-panel-icon">♫</span><div><h2>我的声音库</h2><p>保存在工作目录，可用于云端配音和历史音频管理</p></div><button type="button" className="mgmt-outline-button" disabled={busy} onClick={() => setView("add")}>＋ 添加声音</button><button type="button" className="mgmt-refresh-button" disabled={loading || busy} onClick={() => void refresh()}>{loading ? "读取中…" : "↻ 刷新"}</button></div>
      <div className="mgmt-library-body">{view === "library" && feedback}{loading && !voices.length ? <p className="mgmt-empty">正在读取声音库…</p> : !voices.length ? <div className="mgmt-empty"><strong>还没有声音样本</strong><p>上传一段清晰人声或直接录音，保存后即可试听和合成配音。</p><button type="button" className="mgmt-outline-button" onClick={() => setView("add")}>添加第一个声音</button></div> : <div className="mgmt-voice-grid">{voices.map(asset => <article className={"mgmt-voice-card" + (asset.id === selectedVoice ? " is-selected" : "")} key={asset.id}><span className="mgmt-card-icon">◖))</span><div className="mgmt-card-content">{editingId === asset.id ? <div className="mgmt-inline-edit"><input aria-label="编辑声音名称" maxLength={100} value={editingName} onChange={event => setEditingName(event.target.value)} /><button type="button" disabled={busy} onClick={() => void saveEdit(asset)}>保存</button><button type="button" onClick={() => setEditingId("")}>取消</button></div> : <strong title={asset.name}>{asset.name}</strong>}<small>{asset.notes || "声音样本"} · {asset.duration ? time(asset.duration) : "时长待读取"} {size(asset.size)}</small><AudioPreview controls preload="none" aria-label={"试听" + asset.name} src={managedAssetUrl(asset)} /><div className="mgmt-card-actions"><button type="button" disabled={busy} onClick={() => { setSelectedVoice(asset.id); setView("synthesis"); }}>用于合成</button><button type="button" disabled={busy} onClick={() => { setEditingId(asset.id); setEditingName(asset.name); }}>编辑</button><button type="button" disabled={busy} onClick={() => void remove(asset)}>移除</button></div></div></article>)}</div>}</div>
    </section>
  </div>;
}
