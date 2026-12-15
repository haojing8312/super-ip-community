import { isAuthenticationError } from "../feedback-policy";
import { useScopedError, useFeedbackNotice } from "../Notifications";
import MediaPreview, { AudioPreview } from "../MediaPreview";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "../api";
import { importProductionAsset, productionApi, type ProductionAsset } from "../production-api";
import { ProductionField, ProductionModal } from "./common";
import AvatarPreview from "./AvatarPreview";
import { audioSelectionEnd, useAudioSamplePreview } from "../audio-sample-preview";

export type ImportKind = "voice" | "avatar" | "avatar_image" | "reference_audio" | "image" | "bgm" | "reference_video";
const defaultNames: Record<ImportKind, string> = { voice: "声音", avatar: "人物视频", avatar_image: "人物照片", reference_audio: "驱动配音", image: "图片", bgm: "背景音乐", reference_video: "画面素材" };
export default function AssetImportDialog({ kind, label, onClose, onImported, onAuthError }: { kind: ImportKind; label?: string; onClose: () => void; onImported: (asset: ProductionAsset) => Promise<void>; onAuthError: (error: unknown) => void }) {
  const names = { ...defaultNames, [kind]: label || defaultNames[kind] };
  const [file, setFile] = useState<File | null>(null);
  const decodedPreview = useAudioSamplePreview(kind === "voice" ? file : null);
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const customName = useRef(false);
  const [start, setStart] = useState(0);
  const [end, setEnd] = useState(0);
  const [duration, setDuration] = useState(0);
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState<"upload" | "trim" | "">("");
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(true);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [recording, setRecording] = useState(false);
  const [recordStarting, setRecordStarting] = useState(false);
  const recordPending = useRef(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const controller = useRef<AbortController | null>(null);
  const importedSource = useRef<{ file: File; asset: ProductionAsset } | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; controller.current?.abort(); if (recorder.current?.state === "recording") recorder.current.stop(); stream.current?.getTracks().forEach(track => track.stop()); }; }, []);
  useEffect(() => { if (!file) { setUrl(""); return; } const value = URL.createObjectURL(file); setUrl(value); return () => URL.revokeObjectURL(value); }, [file]);
  useEffect(() => { if (decodedPreview) metadata(decodedPreview.duration); }, [decodedPreview]);
  useEffect(() => { if (!recording) return; const began = Date.now(); const timer = setInterval(() => setRecordSeconds(Math.floor((Date.now() - began) / 1000)), 500); return () => clearInterval(timer); }, [recording]);
  function choose(value: File) {
    const photo = kind === "avatar_image";
    if (photo && !/\.(jpe?g|png|webp)$/i.test(value.name)) { setError("请选择 JPG、PNG 或 WebP 人物照片。"); return; }
    if (kind === "avatar" && !value.type.startsWith("video/") && !/\.(mp4|mov|webm|mkv|avi)$/i.test(value.name)) { setError("请选择人物视频文件。"); return; }
    if (photo && value.size > 20 * 1024 * 1024) { setError("人物照片不能超过 20 MB。"); return; }
    if (kind === "avatar" && value.size > 500 * 1024 * 1024) { setError("人物视频不能超过 500 MB。"); return; }
    setFile(value);
    if (!customName.current) {
      const proposed = value.name.replace(/\.[^.]+$/, "").slice(0, 100);
      setName((kind === "avatar" || photo) && /^(?:exec[-_])?[a-f\d]{8}[-_a-f\d]{15,}$/i.test(proposed) ? "" : proposed);
    }
    setStart(0); setEnd(0); setDuration(0); setError(""); setNotice(""); importedSource.current = null;
  }
  async function record() {
    if (recordPending.current || recorder.current || recording || busy) return;
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") { setError("当前环境无法录音，请选择已有音频文件。"); return; }
    recordPending.current = true; setRecordStarting(true);
    let acquired: MediaStream | null = null;
    try {
      setError(""); const mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      acquired = mediaStream;
      if (!alive.current) { mediaStream.getTracks().forEach(track => track.stop()); return; }
      stream.current = mediaStream;
      const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find(type => MediaRecorder.isTypeSupported(type));
      const instance = new MediaRecorder(mediaStream, mime ? { mimeType: mime } : undefined);
      const chunks: BlobPart[] = [];
      instance.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
      instance.onstop = () => { mediaStream.getTracks().forEach(track => track.stop()); stream.current = null; recorder.current = null;
        if (alive.current) { setRecording(false); if (!chunks.length) { setError("没有录到声音，请重新录制。"); return; } const blob = new Blob(chunks, { type: instance.mimeType }); choose(new File([blob], `录制声音.${instance.mimeType.includes("mp4") ? "m4a" : "webm"}`, { type: instance.mimeType })); }
      };
      instance.onerror = () => { mediaStream.getTracks().forEach(track => track.stop()); if (alive.current) { setRecording(false); setError("录音中断，请重试或导入已有音频。"); } };
      recorder.current = instance; setRecordSeconds(0); setRecording(true); instance.start(250);
    } catch (failure) { acquired?.getTracks().forEach(track => track.stop()); stream.current = null; recorder.current = null; if (alive.current) { setRecording(false); setError(failure instanceof Error ? failure : "麦克风未能打开，请检查授权。"); } }
    finally { recordPending.current = false; if (alive.current) setRecordStarting(false); }
  }
  function metadata(total: number) { total = decodedPreview?.duration ?? total; if (Number.isFinite(total) && total > 0) { setEnd(previous => audioSelectionEnd(total, previous, duration)); setDuration(total); } }
  async function save() {
    if (!file || busy || recording || recordPending.current || !name.trim()) return;
    if (kind === "voice" && duration > 0 && (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start || end - start > 30 || end > duration + .001)) { setError("请核对声音片段的起止时间，样本需在文件范围内且不超过 30 秒。"); return; }
    const upload = new AbortController(); controller.current = upload; setBusy(true); setPhase("upload"); setError("");
    try {
      let asset: ProductionAsset;
      if (kind === "voice") {
        const source = importedSource.current?.file === file ? importedSource.current.asset : (await importProductionAsset(file, "reference_audio", name.trim(), upload.signal)).asset;
        importedSource.current = { file, asset: source };
        if (upload.signal.aborted) throw new Error("导入已取消。");
        if (!duration) {
          if (!source.duration || !Number.isFinite(source.duration)) throw new Error("无法读取声音时长，请选择其他音视频文件。");
          setDuration(source.duration); setEnd(Math.min(30, source.duration));
          setNotice("已读取声音时长，请核对起止位置后再保存。"); return;
        }
        controller.current = null; setPhase("trim");
        asset = (await productionApi.voiceSample({ asset_id: source.id, start, end, name: name.trim() })).asset;
      } else asset = (await importProductionAsset(file, kind, name.trim(), upload.signal)).asset;
      if (!alive.current) return;
      await onImported(asset); if (alive.current) onClose();
    } catch (failure) { if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure); else if (alive.current && !upload.signal.aborted) setError(failure); }
    finally { controller.current = null; if (alive.current) { setBusy(false); setPhase(""); } }
  }
  return <ProductionModal title={`添加${names[kind]}`} onClose={() => { if (!busy && !recording) onClose(); }}>
    {error && <div className="pd-alert error" role="alert">{error}</div>}
    {notice && <p className="pd-muted" role="status">{notice}</p>}
    {(kind === "avatar" || kind === "avatar_image") && <ProductionField label="形象名称" hint="支持中文，下拉列表会显示这个名称和缩略图。"><input maxLength={100} placeholder="例如：张老师 · 日常讲解" value={name} disabled={busy} onChange={event => { customName.current = true; setName(event.target.value); }} /></ProductionField>}
    <div className="pd-import-controls"><label className="pd-file-select"><span>选择{names[kind]}文件</span><input type="file" disabled={busy || recording || recordStarting} accept={kind === "avatar_image" ? "image/jpeg,image/png,image/webp" : kind === "image" ? "image/*" : kind === "avatar" || kind === "reference_video" ? "video/*" : "audio/*,video/*"} onChange={event => { if (event.target.files?.[0]) choose(event.target.files[0]); }} /></label>{kind === "voice" && <button type="button" className={recording ? "pd-danger" : "pd-secondary"} disabled={busy || recordStarting} onClick={() => recording ? recorder.current?.stop() : void record()}>{recording ? `停止录音 · ${recordSeconds}s` : recordStarting ? "正在打开麦克风…" : "使用麦克风录音"}</button>}</div>
    {recording && <p className="pd-recording" role="status">正在录音。停止后可试听并截取需要的片段。</p>}
    {file && (kind === "avatar" || kind === "avatar_image") && <button type="button" className="pd-text-button" onClick={() => setPreviewOpen(true)}>原尺寸预览</button>}
    {previewOpen && file && url && <AvatarPreview asset={{ id: "upload-preview", kind: kind === "avatar_image" ? "avatar_image" : "avatar", name: name || file.name }} sourceUrl={url} onClose={() => setPreviewOpen(false)} />}
    {file && <>{kind !== "avatar" && kind !== "avatar_image" && <ProductionField label="名称"><input maxLength={100} value={name} disabled={busy} onChange={event => setName(event.target.value)} /></ProductionField>}<div className="pd-import-preview">{(kind === "image" || kind === "avatar_image") ? <img src={url} alt="待导入图片" /> : kind === "avatar" || kind === "reference_video" ? <MediaPreview controls src={url} onLoadedMetadata={event => metadata(event.currentTarget.duration)} /> : <AudioPreview controls src={url} onLoadedMetadata={event => metadata(event.currentTarget.duration)} />}</div>{kind === "voice" && <div className="pd-field-grid"><ProductionField label="开始（秒）"><input type="number" min="0" step="0.1" value={start} disabled={busy} onChange={event => setStart(Number(event.target.value))} /></ProductionField><ProductionField label="结束（秒）"><input type="number" min="0" step="0.1" max={duration || undefined} value={end} disabled={busy} onChange={event => setEnd(Number(event.target.value))} /></ProductionField></div>}<p className="pd-muted">{file.name} · {(file.size / 1024 / 1024).toFixed(1)} MiB{kind === "voice" ? " · 截取后保存为声音库样本" : ""}</p></>}
    {kind === "voice" && <p className="pd-muted">声音样本最长 30 秒。录音结束后请试听并核对裁剪范围。</p>}
    <footer className="pd-dialog-actions">{busy && phase === "upload" && <button type="button" className="pd-secondary" onClick={() => controller.current?.abort()}>取消上传</button>}<button type="button" className="pd-primary" disabled={!file || !name.trim() || busy || recording || recordStarting} onClick={() => void save()}>{busy ? phase === "trim" ? "正在裁剪并保存…" : "正在保存…" : `保存${names[kind]}`}</button></footer>
  </ProductionModal>;
}
