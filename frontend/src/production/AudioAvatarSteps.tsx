import { assetFitsAspect } from "../video-aspect";
import AvatarVideoComposer from "../generation/AvatarVideoComposer";
import AvatarVideoResult, { productionAvatarResult } from "../generation/AvatarVideoResult";
import AvatarRenameDialog from "./AvatarRenameDialog";
import VoicePicker from "../generation/VoicePicker";
import ImportedNarrationPicker, { currentImportedNarration } from "../generation/ImportedNarrationPicker";
import { useEffect, useState } from "react";
import { AudioPreview } from "../MediaPreview";
import { capabilityReady, productionAssetFile, productionFile, type ProductionContext, type ProductionJob, type ProductionKind } from "../production-api";
import { JobPreview } from "./common";
import type { DraftChange, ProductionDraft } from "./types";
import { narrationDraftValues, narrationDraftOptions } from "./types";
import { cloudOperationReady } from "../cloud-media-api";
import { CloudFeedback, ExecutionStatus, useCloudProduction } from "./CloudProduction";
import useMediaExecution from "../useMediaExecution";
import LocalComputeNotice from "../LocalComputeNotice";
import SpeechControls from "../SpeechControls";
import { speechConflicts, speechTextLength } from "../speech-controls";
import { cloudGenerationActions } from "../cloud-user-copy";
import CloudSpeechModelSelect, { cloudSpeechQuoteFields, selectedCloudSpeechModel } from "../CloudSpeechModelSelect";

export interface MediaStepProps {
  context: ProductionContext; form: ProductionDraft; change: DraftChange; blocked: boolean;
  result?: ProductionJob; selectedId?: string; onSelect: (job: ProductionJob) => void;
  onRun: (kind: ProductionKind, options: Record<string, unknown>, sourceId?: string) => Promise<void> | void;
  onImport: (kind: "voice" | "avatar" | "avatar_image" | "reference_audio") => void;
  onImportAudio?: () => void;
  active: boolean; onAuthError: (error: unknown) => void;
  pendingRequestIds?: string[];
  onOpenSettings?: () => void;
  onAssetsChanged?: () => Promise<void>;
}
export function NarrationStep({ context, form, change, blocked: parentBlocked, result, selectedId, onSelect, onRun, onImport, onImportAudio, active, onAuthError, pendingRequestIds }: MediaStepProps) {
  const voices = context.assets.filter(asset => asset.kind === "voice");
  const voice = voices.find(asset => asset.id === form.voiceId);
  const [cloudAction, setCloudAction] = useState<"narration" | "clone" | null>(null);
  const cloud = useCloudProduction(active, onAuthError);
  const blocked = parentBlocked || !cloud.context || cloud.busy || cloud.uncertain;
  const modelCode = form.speechModelCode || "provider-default";
  const model = selectedCloudSpeechModel(cloud.context, modelCode);
  const profile = model.speech;
  const values = narrationDraftValues(form);
  const maxText = profile.max_text_length || 5000;
  const textLength = speechTextLength(context.creation?.body || "");
  const textTooLong = textLength > maxText;
  const incompatible = speechConflicts(profile, values, context.creation?.body || "").length > 0;
  const requiresClone = model.requires_voice_clone;
  const readyVoice = cloud.context?.voices.some(item => item.voice_asset_id === form.voiceId && item.status === "ready");
  const cloning = cloud.context?.jobs.some(item => item.operation === "voice_clone" && ["queued", "submitting", "running", "reconciliation_required"].includes(item.status));
  async function generateCloud() {
    if (incompatible || textTooLong) return;
    setCloudAction("narration");
    try {
      await cloud.quote({ operation: "tts", project_id: context.project_id, voice_asset_id: form.voiceId, text: context.creation?.body || "", ...cloudSpeechQuoteFields(modelCode, values) }, async quote => {
        await onRun("narration", { execution: "cloud", quote_id: quote.id, accepted_points: quote.points, ...narrationDraftOptions(form) });
      });
    } finally { setCloudAction(null); }
  }
  async function cloneVoice() {
    if (!voice) return;
    setCloudAction("clone");
    try { await cloud.clone(voice.id, voice.name); }
    finally { setCloudAction(null); }
  }
  return <div className="pd-narration-layout"><section className="pd-panel pd-final-script"><div className="pd-panel-heading"><h3>最终文案</h3><span className="pd-badge">{`${textLength} / ${maxText}`} 字</span></div><pre>{context.creation?.body || "请先保存并确认口播稿。"}</pre><p className="pd-muted">配音使用当前已确认的第 {context.creation?.revision || "—"} 版稿件。</p></section><div className="pd-right-stack"><section className="pd-panel"><ImportedNarrationPicker context={context} value={form.sourceAudioAssetId || ""} onChange={id => change("sourceAudioAssetId", id)} blocked={parentBlocked} active={active} onImport={onImportAudio} onUse={options => onRun("narration", options)} /></section><section className="pd-panel"><div className="pd-panel-heading"><h3>声音配置</h3></div>
    {<><CloudFeedback cloud={cloud} hiddenRequestIds={pendingRequestIds} /><CloudSpeechModelSelect context={cloud.context} value={modelCode} onChange={value => change("speechModelCode", value)} disabled={blocked} /></>}
    <VoicePicker assets={voices} value={form.voiceId} active={active} disabled={blocked} onChange={id => change("voiceId", id)} onAdd={() => onImport("voice")} />
    {requiresClone && voice && !readyVoice && <div className="pd-config-block"><p className="pd-muted">使用前需用 10–30 秒样本克隆声音。</p><button type="button" className="pd-secondary" aria-busy={cloudAction === "clone"} disabled={blocked || cloning || !cloudOperationReady(cloud.context, "voice_clone")} onClick={() => void cloneVoice()}>{cloudAction === "clone" && cloud.phase ? `${cloud.phaseLabel}…` : cloning ? "正在克隆声音…" : cloudGenerationActions.voice_clone}</button></div>}
    <SpeechControls profile={profile} values={values} text={context.creation?.body || ""} disabled={blocked}
      emotionAudioOptions={context.assets.filter(asset => asset.kind === "voice" || asset.kind === "reference_audio").map(asset => ({id:asset.id,name:asset.name,url:productionAssetFile(asset)}))}
      onChange={({ speed, emotion, ...settings }) => { change("speed", speed); change("emotion", emotion); change("speechSettings", settings); }} />
    {profile.controls.emotion_reference?.supported && <button type="button" className="pd-text-button" disabled={blocked} onClick={() => onImport("reference_audio")}>添加情绪参考</button>}
    <button type="button" className="pd-primary pd-full-button" aria-busy={cloudAction === "narration"} disabled={blocked || incompatible || !context.creation?.approved || !voice || (textTooLong || requiresClone && !readyVoice || !model.enabled)} onClick={() => void generateCloud()}>{cloudAction === "narration" && cloud.phase ? `${cloud.phaseLabel}…` : "生成声音"}</button></section>
<JobPreview job={result} kind="narration" placeholder="暂无配音结果" onSelect={onSelect} selected={selectedId === result?.id} blocked={blocked} /></div></div>;
}
export function AvatarStep({ context, form, change, blocked: parentBlocked, result, selectedId, onSelect, onRun, onImport, onImportAudio, narration, active, onAuthError, pendingRequestIds, onOpenSettings, onAssetsChanged }: MediaStepProps & { narration?: ProductionJob }) {
  const mode = useMediaExecution(active, onAuthError);
  const cloud = useCloudProduction(active && mode.ready && mode.execution === "cloud", onAuthError);
  const blocked = parentBlocked || !mode.ready || cloud.busy || (mode.execution === "cloud" && cloud.uncertain);
  const avatar = context.assets.find(asset => asset.id === form.avatarId);
  const importedJob = currentImportedNarration(context, form.sourceAudioAssetId || "");
  const [type, setType] = useState<"avatar" | "avatar_image">("avatar");
  const [rename, setRename] = useState(false);
  useEffect(() => {
    const weights = form.shotWeights;
    const duration = narration?.output?.duration;
    if (!active || blocked || !weights?.length || !duration || weights.length !== form.shots.length || form.shotWeightsAudioId === narration?.id) return;
    const total = weights.reduce((sum, weight) => sum + weight, 0);
    const shots = form.shots.map((shot, index) => ({ ...shot, duration: duration * weights[index] / total }));
    shots[shots.length - 1].duration += duration - shots.reduce((sum, shot) => sum + shot.duration, 0);
    if (change("shots", shots) !== false) change("shotWeightsAudioId", narration!.id);
  }, [active, blocked, narration?.id, narration?.output?.duration, form.shotWeights, form.shotWeightsAudioId]);
  const importing = importedJob && ["queued", "running"].includes(importedJob.status);
  useEffect(() => { if (avatar) setType(avatar.kind === "avatar_image" ? "avatar_image" : "avatar"); }, [avatar?.id, avatar?.kind]);
  const remote = cloud.context?.jobs.find(job => job.id === result?.cloud_job_id);
  return <>
    <AvatarVideoComposer aspectFiltered={Boolean(form.videoAspect)} assets={context.assets.filter(a => assetFitsAspect(a,form.videoAspect))} active={active} execution={mode.execution} capability={context.capabilities.avatar} cloud={cloud.context}
      settings={{ avatarId: form.avatarId, type: avatar?.kind === "avatar_image" ? "avatar_image" : type, mode: form.avatarMode, quality: form.avatarQuality, shots: form.shots }}
      onChange={value => {
        if (value.type) setType(value.type);
        if (value.avatarId !== undefined) change("avatarId", value.avatarId);
        if (value.mode) change("avatarMode", value.mode);
        if (value.quality) change("avatarQuality", value.quality);
        if (value.shots) { change("shotWeights", undefined); change("shotWeightsAudioId", undefined); change("shots", value.shots.map(shot => ({ ...shot, duration: shot.duration ?? 0 }))); }
      }}
      audio={{ id: narration?.id, duration: narration?.output?.duration, valid: !!narration && !importing, url: narration ? productionFile(narration) : undefined, revision: narration?.revision }}
      blocked={blocked} stage={cloud.phase ? cloud.phaseLabel : result?.status === "reconciliation_required" ? "正在核对原视频任务" : undefined}
      running={context.jobs.some(job => job.kind === "avatar" && ["queued", "running", "reconciliation_required"].includes(job.status))}
      audioControls={<>
        {narration ? <><AudioPreview controls preload="none" aria-label="驱动配音试听" src={productionFile(narration)} /><p className="pd-muted">{narration.output?.duration?.toFixed(2)} 秒 · {narration.inputs?.options?.source_audio_asset_id ? "导入配音" : `稿件 v${narration.revision}`}</p></> : <p className="pd-muted">先生成配音，或选择已有音频。</p>}
        <ImportedNarrationPicker context={context} value={form.sourceAudioAssetId || ""} onChange={id => change("sourceAudioAssetId", id)} blocked={blocked} active={active} onImport={onImportAudio} onUse={options => onRun("narration", options)} />
      </>}
      header={<><ExecutionStatus mode={mode} onSettings={onOpenSettings} disabled={parentBlocked || cloud.busy} />{mode.execution === "cloud" && <CloudFeedback cloud={cloud} hiddenRequestIds={pendingRequestIds} />}{mode.execution === "local" && !capabilityReady(context.capabilities.avatar) && <LocalComputeNotice />}</>}
      onAdd={onImport} onRename={onAssetsChanged ? () => setRename(true) : undefined}
      onGenerate={async plan => {
        if (!plan.available || !narration) return;
        if (plan.execution === "cloud") await cloud.quote({ operation: plan.operation!, project_id: context.project_id, source_job_id: narration.id, avatar_asset_id: plan.shots[0].avatar_id }, async quote => {
          await onRun("avatar", { execution: "cloud", quote_id: quote.id, accepted_points: quote.points, shots: plan.shots, economy_avatar: plan.economy }, narration.id);
        }, { durationSeconds: plan.audio.duration });
        else await onRun("avatar", { execution: "local", shots: plan.shots }, narration.id);
      }}
      result={<AvatarVideoResult value={productionAvatarResult(result, remote)} active={active} blocked={blocked} selected={selectedId === result?.id} onSelect={result ? () => onSelect(result) : undefined} onRefresh={async () => { await cloud.refresh(); await onAssetsChanged?.(); }} onSaved={onAssetsChanged} />}
    />
    {rename && avatar && onAssetsChanged && <AvatarRenameDialog asset={avatar} onClose={() => setRename(false)} onSaved={onAssetsChanged} onAuthError={onAuthError} />}
  </>;
}
