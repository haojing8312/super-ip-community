import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import MediaPreview from "./MediaPreview";
import AvatarImagePrompts from "./AvatarImagePrompts";
import { notifyFailure, useTransientNotice } from "./Notifications";
import { useCallback, useEffect, useId, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import useMediaExecution from "./useMediaExecution";
import { ExecutionStatus } from "./production/CloudProduction";
import { importManagedAsset, managedAssetUrl, managementApi, type ManagedAsset } from "./management-api";
import "./management-pages.css";
import "./avatar-mode-switch.css";

export interface AvatarManagementProps {
  initialSceneBatchId?: string; initialRequestKey?: string;
  active?: boolean;
  onAuthError: (error: unknown) => void;
  onOpenSettings?: () => void;
  onUseAvatar?: (id: string) => void;
}

const size = (bytes: number) => bytes >= 1024 * 1024 ? (bytes / 1024 / 1024).toFixed(1) + " MB" : (bytes / 1024).toFixed(0) + " KB";
const time = (seconds: number) => Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");

export default function AvatarManagement({ active = true, onAuthError, onOpenSettings, onUseAvatar, initialSceneBatchId, initialRequestKey }: AvatarManagementProps) {
  const confirm = useConfirmDialog(active);
  const mode = useMediaExecution(active, onAuthError);
  const [view, setView] = useState<"library" | "add">("library");
  const handledHistory = useRef("");
  useEffect(() => { const key = initialRequestKey || initialSceneBatchId; if (active && initialSceneBatchId && handledHistory.current !== key) { setView("add"); setAssetKind("avatar_image"); handledHistory.current = key || ""; } }, [active, initialSceneBatchId, initialRequestKey]);
  const viewId = useId();
  const views = [{ id: "library", label: "形象库" }, { id: "add", label: "添加形象" }] as const;
  const [assetKind, setAssetKind] = useState<"avatar" | "avatar_image">("avatar");
  const [kindFilter, setKindFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [assets, setAssets] = useState<ManagedAsset[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [loadError, setLoadError] = useScopedError();
  const [notice, setNotice] = useTransientNotice(active);
  const [file, setFile] = useState<File | null>(null);
  const [fileUrl, setFileUrl] = useState("");
  const [duration, setDuration] = useState(0);
  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");
  const [editing, setEditing] = useState<ManagedAsset | null>(null);
  const [editName, setEditName] = useState("");
  const [editNotes, setEditNotes] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController | null>(null);
  const alive = useRef(true);
  const enabled = useRef(active); enabled.current = active;
  const readSequence = useRef(0);
  const editDialog = useRef<HTMLDialogElement>(null);

  function viewKeys(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (busy) return;
    const next = ["ArrowRight", "ArrowLeft"].includes(event.key) ? 1 - index : event.key === "Home" ? 0 : event.key === "End" ? 1 : null;
    if (next === null) return;
    event.preventDefault(); setView(views[next].id);
    document.getElementById(`${viewId}-${views[next].id}-tab`)?.focus();
  }

  function fail(reason: unknown) {
    if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
    else if (enabled.current && alive.current) notifyFailure(reason);
  }
  const refresh = useCallback(async () => {
    const current = ++readSequence.current;
    setLoading(true); setLoadError("");
    try { const result = await managementApi.assets(); if (alive.current && current === readSequence.current) setAssets(result.items); }
    catch (reason) { if (alive.current && current === readSequence.current) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else { setLoadError("无法读取形象库，请重新加载。"); if (enabled.current) notifyFailure(reason, "无法读取形象库，请重试。"); }
    } }
    finally { if (alive.current && current === readSequence.current) setLoading(false); }
  }, [onAuthError]);

  useEffect(() => { alive.current = true; return () => { alive.current = false; controller.current?.abort(); }; }, []);
  useEffect(() => { if (active) void refresh(); }, [active, refresh]);
  useEffect(() => {
    const dialog = editDialog.current;
    if (!editing || !active || !dialog) return;
    const opener = document.activeElement;
    if (!dialog.open) dialog.showModal();
    dialog.querySelector<HTMLInputElement>("input")?.focus();
    return () => {
      if (dialog.open) dialog.close();
      if (enabled.current && opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, [editing, active]);
  useEffect(() => {
    if (!file) { setFileUrl(""); return; }
    const url = URL.createObjectURL(file); setFileUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  function choose(value?: File) {
    if (!value) return;
    if (assetKind === "avatar_image") {
      if (!/\.(png|jpe?g|webp)$/i.test(value.name)) { setError("请选择 JPG、PNG 或 WebP 人物照片。"); return; }
      if (value.size > 20 * 1024 * 1024) { setError("人物照片不能超过 20 MB。"); return; }
    } else if (!value.type.startsWith("video/") && !/\.(mp4|mov|webm|mkv|avi)$/i.test(value.name)) { setError("请选择 MP4、MOV、WebM、MKV 或 AVI 等视频文件。"); return; }
    if (value.size > 500 * 1024 * 1024) { setError("形象视频不能超过 500 MB。"); return; }
    setFile(value); setName(previous => previous || value.name.replace(/\.[^.]+$/, "").slice(0, 50));
    setDuration(0); setError(""); setNotice("");
  }
  function drop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    if (!busy) choose(event.dataTransfer.files[0]);
  }
  function clear() {
    setFile(null); setName(""); setNotes(""); setDuration(0);
    if (input.current) input.current.value = "";
  }
  async function save() {
    if (!file || !name.trim() || busy) return;
    const upload = new AbortController(); controller.current = upload;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await importManagedAsset(file, assetKind, name.trim(), notes.trim(), upload.signal);
      if (!alive.current) return;
      await refresh(); clear(); setQuery(""); setKindFilter("all"); setSelectedId(result.asset.id); setView("library");
      setNotice("形象已保存，可在形象库中预览或用于制作视频。");
    } catch (reason) { fail(reason); }
    finally { controller.current = null; if (alive.current) setBusy(false); }
  }
  async function saveEdit() {
    if (!editing || !editName.trim() || busy) return;
    setBusy(true); setError("");
    try { await managementApi.updateAsset(editing, editName.trim(), editNotes.trim()); await refresh(); setEditing(null); setNotice("形象信息已更新。"); }
    catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }
  async function remove(asset: ManagedAsset) {
    if (!await confirm({ title: "移除形象？", message: `从形象库移除“${asset.name}”？`, note: "电脑上的源文件和已有成片会保留。", confirmLabel: "移除形象", cancelLabel: "保留", tone: "danger" })) return;
    setBusy(true); setError("");
    try { await managementApi.removeAsset(asset); await refresh(); if (selectedId === asset.id) setSelectedId(""); setNotice("形象记录已移除，源文件保留。"); }
    catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }
  const avatars = assets.filter(asset => asset.kind === "avatar" || asset.kind === "avatar_image");
  const matches = avatars.filter(asset => (kindFilter === "all" || asset.kind === kindFilter) && `${asset.name} ${asset.notes || ""}`.toLowerCase().includes(query.trim().toLowerCase()));
  const ImportContainer = assetKind === "avatar_image" ? "details" : "div";
  return <div className="mgmt-page mgmt-avatar">
    <h1 className="mgmt-visually-hidden">形象管理</h1>
    {error && <div className="mgmt-alert mgmt-alert-error" role="alert">{error}</div>}
    {notice && <div className="mgmt-alert mgmt-alert-success" role="status">{notice}</div>}
    <div className="mgmt-view-bar"><div className="mgmt-view-tabs" role="tablist" aria-label="形象管理功能">
      {views.map((item, index) => <button type="button" key={item.id} role="tab" id={`${viewId}-${item.id}-tab`} aria-controls={`${viewId}-${item.id}-panel`}
        aria-selected={view === item.id} tabIndex={view === item.id ? 0 : -1} disabled={busy} onKeyDown={event => viewKeys(event, index)} onClick={() => setView(item.id)}>{item.label}{item.id === "library" && <span aria-hidden="true">{avatars.length}</span>}</button>)}
    </div><p>使用有权处理的形象，生成前会请你确认。</p></div>
    {(view !== "add" || assetKind !== "avatar_image") && <ExecutionStatus mode={mode} onSettings={onOpenSettings} disabled={busy} purpose="视频生成" />}
    <section role="tabpanel" id={`${viewId}-add-panel`} aria-labelledby={`${viewId}-add-tab`} hidden={view !== "add"} className={`mgmt-panel mgmt-avatar-add${assetKind === "avatar_image" ? " mgmt-avatar-add--photo" : ""}`}>{assetKind !== "avatar_image" && <div className="mgmt-panel-heading"><span className="mgmt-panel-icon">＋</span><div><h2>添加数字人形象</h2></div></div>}
      <div className="avatar-mode-switch" aria-label="上传形象类型">{(["avatar", "avatar_image"] as const).map(kind => <button type="button" key={kind} disabled={busy} aria-pressed={assetKind === kind} onClick={() => { clear(); setError(""); setAssetKind(kind); }}>{kind === "avatar" ? "视频形象" : "照片形象"}</button>)}</div>
      <div hidden={assetKind !== "avatar_image"}><AvatarImagePrompts mode="generate" initialBatchId={initialSceneBatchId} initialRequestKey={initialRequestKey} active={active && view === "add" && assetKind === "avatar_image"}
        onAuthError={onAuthError} onAssetsChanged={refresh} onAssetsSaved={saved => { if (saved[0]) { setSelectedId(saved[0].id); setKindFilter("avatar_image"); setView("library"); } }}
        referenceAssetId={assets.some(asset => asset.id === selectedId && asset.kind === "avatar_image") ? selectedId : undefined} /></div>
      <ImportContainer className={assetKind === "avatar_image" ? "avatar-image-prompts" : undefined}>
      {assetKind === "avatar_image" && <summary>直接上传已有照片</summary>}
      <div className="mgmt-avatar-form">
        <div className="mgmt-avatar-preview" onDragOver={event => event.preventDefault()} onDrop={drop}>
          {file ? <>{assetKind === "avatar_image" ? <img src={fileUrl} alt="待保存人物照片" style={{width:"100%",height:280,objectFit:"contain"}} /> : <MediaPreview controls playsInline preload="metadata" src={fileUrl} aria-label="待保存形象预览" onLoadedMetadata={event => { if (Number.isFinite(event.currentTarget.duration)) setDuration(event.currentTarget.duration); }} />}<button type="button" className="mgmt-remove-preview" disabled={busy} aria-label="移除待保存素材" onClick={() => setFile(null)}>×</button><span className="mgmt-video-meta">{size(file.size)}　{assetKind === "avatar_image" ? "人物照片" : duration ? time(duration) : "时长待读取"}</span></> :
            <><span className="mgmt-drop-icon" aria-hidden="true">▣</span><strong>点击或拖拽文件上传形象</strong><small>{assetKind === "avatar_image" ? "单人 JPG / PNG / WebP，最大 20 MB" : "选择包含人物的本机视频文件，最大 500 MB"}</small><button type="button" className="mgmt-outline-button" disabled={busy} onClick={() => input.current?.click()}>{assetKind === "avatar_image" ? "选择人物照片" : "选择本机视频"}</button></>}
          <input ref={input} hidden type="file" accept={assetKind === "avatar_image" ? "image/jpeg,image/png,image/webp" : "video/*,.mp4,.mov,.webm,.mkv,.avi"} onChange={event => choose(event.target.files?.[0])} />
        </div>
        <div className="mgmt-avatar-fields">
          <label className="mgmt-field">数字人名称 <span className="mgmt-required">*</span><input value={name} required maxLength={50} disabled={busy} placeholder="给形象起一个方便识别的名称" onChange={event => setName(event.target.value)} /><small>{name.length} / 50</small></label>
          <label className="mgmt-field">描述信息 <span className="mgmt-optional">可选</span><textarea rows={4} value={notes} maxLength={200} disabled={busy} placeholder="例如：夜间街景、正面口播。描述仅供查找和记忆。" onChange={event => setNotes(event.target.value)} /><small>{notes.length} / 200</small></label>
          <div className="mgmt-avatar-save"><button type="button" className="mgmt-primary-button" disabled={!file || !name.trim() || busy} onClick={() => void save()}>{busy ? "正在上传并校验…" : "保存数字人形象"}</button>{busy && <button type="button" className="mgmt-text-button" onClick={() => controller.current?.abort()}>取消上传</button>}</div>
        </div>
      </div>
      </ImportContainer>
    </section>
    <section role="tabpanel" id={`${viewId}-library-panel`} aria-labelledby={`${viewId}-library-tab`} hidden={view !== "library"} className="mgmt-panel mgmt-library"><div className="mgmt-panel-heading"><span className="mgmt-panel-icon">▣</span><div><h2>我的形象库</h2></div><button type="button" className="mgmt-outline-button" disabled={busy} onClick={() => setView("add")}>＋ 添加形象</button><button type="button" className="mgmt-refresh-button" disabled={loading || busy} onClick={() => void refresh()}>{loading ? "读取中…" : "↻ 刷新"}</button></div>
      <div className="mgmt-library-body"><div className="avatar-mode-switch" aria-label="形象类型筛选">{[["all","全部"],["avatar_image","照片形象"],["avatar","视频形象"]].map(([kind,label]) => <button type="button" key={kind} aria-pressed={kindFilter === kind} onClick={() => setKindFilter(kind)}>{label}</button>)}</div>
        {!!avatars.length && <div className="mgmt-avatar-search"><input type="search" aria-label="搜索形象" placeholder="按名称或描述查找形象" value={query} onChange={event => setQuery(event.target.value)} /><span>显示 {matches.length} / {avatars.length} 个形象</span>{query && <button type="button" className="mgmt-text-button" onClick={() => setQuery("")}>清除搜索</button>}</div>}
        {loadError && <div className="mgmt-avatar-load-error" role="alert">{loadError}<button type="button" className="mgmt-outline-button" disabled={loading} onClick={() => void refresh()}>重新加载</button></div>}
        {loading && !avatars.length ? <p className="mgmt-empty">正在读取形象库…</p> : !avatars.length && !loadError ? <div className="mgmt-empty"><strong>还没有数字人形象</strong><button type="button" className="mgmt-outline-button" onClick={() => setView("add")}>添加第一个形象</button></div> : !matches.length && !!avatars.length ? <div className="mgmt-empty"><strong>没有找到匹配的形象</strong><p>换一个名称或描述关键词，或清除搜索查看全部形象。</p><button type="button" className="mgmt-outline-button" onClick={() => setQuery("")}>查看全部形象</button></div> : <div className="mgmt-avatar-grid">{matches.map(asset => <article className={`mgmt-avatar-card${selectedId === asset.id ? " is-selected" : ""}`} key={asset.id}>{asset.kind === "avatar_image" ? <img alt={"预览" + asset.name} src={managedAssetUrl(asset)} style={{width:"100%",height:200,objectFit:"contain"}} /> : <MediaPreview controls playsInline preload="metadata" aria-label={"预览" + asset.name} src={managedAssetUrl(asset)} />}<div className="mgmt-avatar-card-body"><strong title={asset.name}>{asset.name}</strong><p title={asset.notes}>{asset.notes || "尚无描述"}</p><small>{asset.kind === "avatar_image" ? "照片形象" : "视频形象 · " + (asset.duration ? time(asset.duration) : "时长待读取")} {asset.size != null ? "· " + size(asset.size) : ""}</small><div className="mgmt-card-actions">{onUseAvatar && <button type="button" disabled={busy} onClick={() => { setSelectedId(asset.id); onUseAvatar(asset.id); }}>用于制作</button>}<button type="button" disabled={busy} onClick={() => { setEditing(asset); setEditName(asset.name); setEditNotes(asset.notes || ""); setError(""); }}>编辑</button><button type="button" disabled={busy} onClick={() => void remove(asset)}>移除</button></div></div></article>)}</div>}
      </div>
    </section>
    {editing && active && createPortal(<dialog ref={editDialog} className="mgmt-edit-dialog mgmt-avatar-dialog" aria-labelledby={`${viewId}-edit-title`}
      onCancel={event => { event.preventDefault(); if (!busy) setEditing(null); }}>
      <div className="mgmt-dialog-heading"><h2 id={`${viewId}-edit-title`}>编辑形象信息</h2><button type="button" aria-label="关闭编辑形象" disabled={busy} onClick={() => setEditing(null)}>×</button></div>
      <form onSubmit={event => { event.preventDefault(); void saveEdit(); }}>
        <label className="mgmt-field">数字人名称<input autoFocus value={editName} maxLength={50} required disabled={busy} onChange={event => setEditName(event.target.value)} /></label>
        <label className="mgmt-field">描述信息<textarea value={editNotes} maxLength={200} rows={4} disabled={busy} onChange={event => setEditNotes(event.target.value)} /></label>
        <div className="mgmt-edit-actions"><button type="button" className="mgmt-outline-button" disabled={busy} onClick={() => setEditing(null)}>取消</button><button type="submit" className="mgmt-primary-button" disabled={busy || !editName.trim()}>{busy ? "保存中…" : "保存修改"}</button></div>
      </form>
    </dialog>, document.body)}
  </div>;
}
