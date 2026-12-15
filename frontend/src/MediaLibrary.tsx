import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import MediaPreview, { AudioPreview } from "./MediaPreview";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, type MediaAsset, type MediaConfig } from "./api";
import MediaDialog from "./MediaDialog";
import { useConfirmDialog } from "./ConfirmDialog";
import "./media-library.css";

type Kind = Exclude<MediaAsset["kind"], "reference_audio">;
const names: Record<Kind, string> = { avatar: "形象", avatar_image: "人物照片", voice: "声音", reference_video: "参考视频" };
function managedDownload(asset: MediaAsset) {
  const source = (asset as MediaAsset & { source?: { download_job_id?: string } }).source;
  return asset.kind === "reference_video" && Boolean(source?.download_job_id);
}
type Editor = { id?: string; version?: number; kind: Kind; name: string; notes: string; path: string };
export interface MediaLibraryProps {
  kind: Kind; assets: MediaAsset[]; config: MediaConfig | null; selectedId: string;
  onSelect: (asset: MediaAsset) => void; onChanged: () => Promise<void>;
  onClose: () => void; onAuthError: (error: unknown) => void;
  active?: boolean;
  loading?: boolean;
  loadError?: string;
}

export default function MediaLibrary({ kind, assets, config, selectedId, onSelect, onChanged, onClose, onAuthError, active = true, loading = false, loadError = "" }: MediaLibraryProps) {
  const confirm = useConfirmDialog(active);
  const [tab, setTab] = useState(kind);
  useEffect(() => { setTab(kind); }, [kind]);
  const [editor, setEditor] = useState<Editor | null>(null);
  const initial = useRef("");
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  function fail(reason: unknown) {
    if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
    else setError(reason instanceof Error ? reason : "操作未完成，请重试。");
  }
  async function discard() {
    return !editor || (!file && JSON.stringify(editor) === initial.current) || await confirm({
      title: "放弃素材修改？",
      message: "本次尚未保存的素材名称、备注和文件选择会丢失，已保存的素材记录与本机文件会保留。",
      confirmLabel: "放弃修改", cancelLabel: "继续编辑", tone: "danger",
    });
  }
  async function close() { if (!busy && await discard()) onClose(); }
  async function cancelEdit() {
    if (busy || !await discard()) return;
    setEditor(null); setFile(null); setError("");
  }
  async function remove(asset: MediaAsset) {
    if (managedDownload(asset)) {
      if (busy || !await confirm({
        title: "删除下载的本地视频？", message: `将从素材库移除“${asset.name}”并清理工作台下载的本地视频。`,
        note: "已提取的发布文案、转写文字和写稿历史会保留。", confirmLabel: "删除本地视频", tone: "danger",
      })) return;
      setBusy(true); setError(""); setNotice("");
      try {
        const downloadJobId = (asset as MediaAsset & { source?: { download_job_id?: string } }).source?.download_job_id;
        if (!downloadJobId) throw new Error("无法定位视频的下载任务，请刷新后重试。");
        const download = await api<{ job: { video_source_id?: string } }>(`/media/video-downloads/${encodeURIComponent(downloadJobId)}`);
        if (!download.job.video_source_id) throw new Error("无法定位视频来源，请刷新后重试。");
        const result = await api<{ source: { file_cleanup_status: "available" | "pending" | "removed" } }>(`/media/video-sources/${encodeURIComponent(download.job.video_source_id)}/file`, { method: "DELETE" });
        await onChanged();
        setNotice(result.source.file_cleanup_status === "removed" ? "本地下载视频已删除，来源文字和写稿历史保留。" : "视频文件暂时被占用，工作台会在下次启动时继续清理。");
      } catch (reason) { fail(reason); } finally { setBusy(false); }
      return;
    }
    if (busy || !await confirm({
      title: "移除素材记录？", message: `将从素材库移除“${asset.name}”。`,
      note: "仅移除素材记录，本机源文件会保留。", confirmLabel: "移除记录", tone: "danger",
    })) return;
    await mutate(() => api(`/media/assets/${encodeURIComponent(asset.id)}`, { method: "DELETE" }), "已移除素材记录，源文件保留。");
  }
  function openEditor(asset?: MediaAsset) {
    if (asset?.kind === "reference_audio") return;
    if (asset && managedDownload(asset)) {
      setError("此视频由“对标视频写稿”管理。请到对应历史任务中查看来源和本地文件。");
      return;
    }
    const value: Editor = asset ? { id: asset.id, version: asset.version, kind: asset.kind, name: asset.name, notes: asset.notes, path: asset.path } : { kind: tab, name: "", notes: "", path: "" };
    initial.current = JSON.stringify(value); setEditor(value); setFile(null); setError(""); setNotice("");
  }
  function acceptFile(value?: File) {
    if (!value || !editor) return;
    const max = editor.kind === "avatar_image" ? 20 : editor.kind === "voice" ? 50 : 500;
    if (value.size > max * 1024 * 1024) { setError(`文件过大，请选择 ${max} MB 以内的文件。`); return; }
    setFile(value); setError(""); setEditor({ ...editor, path: "", name: editor.name || value.name.replace(/\.[^.]+$/, "") });
  }
  async function chooseFile() {
    if (window.pywebview?.api.choose_media_file && editor) {
      try { const path = await window.pywebview.api.choose_media_file(editor.kind); if (path) { setEditor({ ...editor, path }); setFile(null); } } catch (reason) { fail(reason); }
    } else input.current?.click();
  }
  async function mutate(action: () => Promise<unknown>, message: string) {
    setBusy(true); setError(""); setNotice("");
    try { await action(); await onChanged(); setNotice(message); } catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  async function refresh() {
    if (busy) return;
    setBusy(true);
    try { await onChanged(); } catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  async function save() {
    if (!editor) return;
    if (!editor.path && !file) { setError("请先选择素材文件。"); return; }
    const value = editor;
    await mutate(async () => {
      if (file) {
        const query = new URLSearchParams({ kind: value.kind, name: value.name.trim(), notes: value.notes });
        if (value.id) { query.set("asset_id", value.id); query.set("expected_version", String(value.version)); }
        const response = await fetch(`/api/media/import?${query}`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, body: file });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new ApiError(response.status, body.error?.code || "import_failed", body.error?.message || "素材导入失败，请重试。");
      } else await api(`/media/assets${value.id ? `/${encodeURIComponent(value.id)}` : ""}`, { method: value.id ? "PUT" : "POST", body: JSON.stringify({ kind: value.kind, name: value.name.trim(), notes: value.notes, path: value.path.trim(), ...(value.id ? { expected_version: value.version } : {}) }) });
      setEditor(null); setFile(null);
    }, "素材已保存。");
  }
  return <MediaDialog title="素材库" onClose={close}>
    {loadError && <div className="ml-error" role="alert"><p>{loadError}</p><button className="secondary" disabled={busy} onClick={() => void refresh()}>重新读取素材</button></div>}
    {error && <p className="ml-error" role="alert">{error}</p>}
    {notice && <p className="ml-notice" role="status">{notice}</p>}
    {editor ? <form className="ml-editor" onSubmit={event => { event.preventDefault(); void save(); }}>
      <h3>{editor.id ? "编辑" : "添加"}{names[editor.kind]}</h3>
      <fieldset disabled={busy}>
        <label htmlFor="ml-name">素材名称</label><input id="ml-name" required maxLength={120} value={editor.name} onChange={event => setEditor({ ...editor, name: event.target.value })}/>
        <div className="ml-drop" onDragOver={event => event.preventDefault()} onDrop={event => { event.preventDefault(); if (!busy) acceptFile(event.dataTransfer.files[0]); }}>
          <button type="button" className="primary" onClick={() => void chooseFile()}>{editor.id ? "更换素材文件" : "选择本机文件"}</button>
          <input ref={input} type="file" hidden aria-label="选择素材文件" accept={editor.kind === "avatar_image" ? "image/jpeg,image/png,image/webp" : editor.kind === "voice" ? "audio/*,.wav,.mp3,.m4a,.flac" : "video/*,.mp4,.mov,.webm"} onChange={event => acceptFile(event.target.files?.[0])}/>
          <p>{file?.name || (editor.path ? editor.path.split(/[\\/]/).pop() : "也可将文件拖到这里")}</p>
          <small>{editor.kind === "voice" ? "上传清晰的人声音频，最大 50 MB。" : "上传包含人物的真实视频，最大 500 MB。"}</small>
        </div>
        <label htmlFor="ml-notes">备注（选填）</label><textarea id="ml-notes" rows={3} value={editor.notes} onChange={event => setEditor({ ...editor, notes: event.target.value })}/>
        <details className="ml-advanced"><summary>已有文件路径（高级）</summary><label htmlFor="ml-path">工作台所在电脑的文件路径</label><input id="ml-path" value={editor.path} onChange={event => { setEditor({ ...editor, path: event.target.value }); setFile(null); }}/></details>
        <div className="ml-actions"><button type="submit" className="primary">{busy ? (file ? "正在上传并校验…" : "正在保存…") : "保存素材"}</button><button type="button" className="secondary" onClick={() => void cancelEdit()}>取消</button></div>
      </fieldset>
    </form> : <>
      <nav className="ml-tabs" aria-label="素材分类">{[kind].map(value => <button key={value} type="button" aria-pressed={tab === value} onClick={() => { setTab(value); setError(""); }}>{names[value]} <span>{assets.filter(asset => asset.kind === value).length}</span></button>)}</nav>
      <div className="ml-toolbar"><div className="ml-toolbar-actions"><button type="button" className="text-button" disabled={busy || loading} onClick={() => void refresh()}>刷新素材</button><button type="button" className="primary" disabled={busy} onClick={() => openEditor()}>＋ 添加{names[tab]}</button></div></div>
      {loading && <p className="ml-help" role="status">正在读取素材…</p>}
      <div className="ml-grid">{assets.filter(asset => asset.kind === tab).map(asset => {
        const isDefault = asset.id === config?.default_avatar_id || asset.id === config?.default_voice_id;
        const url = `/api/media/assets/${encodeURIComponent(asset.id)}/file?v=${asset.version}`;
        return <article className={`ml-card${asset.id === selectedId ? " ml-card-selected" : ""}`} key={asset.id}>
          {asset.kind === "avatar_image" ? <img alt={asset.name} src={url} style={{ width: "100%", height: 180, objectFit: "contain" }} /> : asset.kind === "voice" ? <div className="ml-voice"><span aria-hidden="true">♫</span><p>音色试听</p><AudioPreview controls preload="none" aria-label={`试听${asset.name}`} src={url}/></div> : <MediaPreview controls playsInline preload="metadata" aria-label={`预览${asset.name}`} src={url} onLoadedMetadata={event => { const video = event.currentTarget; if (Number.isFinite(video.duration) && video.duration > 0) video.currentTime = Math.min(0.2, video.duration / 2); }}/>}
          <div className="ml-card-body"><h3>{asset.name}</h3><div className="ml-badges">{asset.id === selectedId && <span>本次已选</span>}{isDefault && <span>默认{names[tab]}</span>}</div>
            {asset.notes && <p className="ml-notes">{asset.notes}</p>}
            <div className="ml-actions"><button type="button" className="primary" disabled={busy || tab !== kind} onClick={() => { onSelect(asset); onClose(); }}>{asset.id === selectedId ? "使用此素材" : `选择${names[tab]}`}</button><button type="button" className="secondary" disabled={busy} onClick={() => openEditor(asset)}>编辑</button></div>
            <div className="ml-actions">{(asset.kind === "avatar" || asset.kind === "voice") && !isDefault && <button type="button" className="text-button" disabled={busy || !config} onClick={() => void mutate(() => api("/media/config", { method: "PUT", body: JSON.stringify({ ...config, [asset.kind === "avatar" ? "default_avatar_id" : "default_voice_id"]: asset.id }) }), "默认素材已更新。")}>设为默认</button>}<button type="button" className="text-button" disabled={busy} onClick={() => void remove(asset)}>移除</button></div>
          </div>
        </article>;
      })}</div>
      {!loading && !loadError && !assets.some(asset => asset.kind === tab) && <div className="ml-empty"><h3>还没有{names[tab]}素材</h3><p>{tab === "avatar_image" ? "添加一张清晰的单人人物照片，用于云端图片数字人。" : tab === "voice" ? "添加一段清晰的人声音频，用作口播音色。" : tab === "reference_video" ? "添加要学习结构和画面的视频，再返回参考视频改编。" : "添加一段人物视频，用作数字人的画面素材。"}</p><button className="primary" type="button" onClick={() => openEditor()}>添加第一个{names[tab]}</button></div>}
      {tab !== kind && <p className="ml-help">当前正在选择{names[kind]}；其他分类可在这里添加和管理。</p>}
    </>}
  </MediaDialog>;
}
