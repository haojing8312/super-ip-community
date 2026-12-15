import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { avatarBackgroundApi, type AvatarStyleItem, type AvatarStyleState } from "./avatar-style-api";
import { groupScenes } from './avatar-library-metadata';

type Props = {
  compact?: boolean; active: boolean; ownerKey: string; disabled: boolean; ratio: string; allowUpload: boolean;
  publicItems: AvatarStyleItem[]; state: AvatarStyleState | null; selected: AvatarStyleItem | null;
  onState: (state: AvatarStyleState | null) => void; onSelect: (item: AvatarStyleItem | null) => void;
  onError: (error: unknown) => void; renderChoices: (items: AvatarStyleItem[], disabled: boolean) => ReactNode;
};

/** Uploading and browsing are free; generation remains in the parent quote flow. */
export default function AvatarBackgroundLibrary(props: Props) {
  const latest = useRef(props); latest.current = props;
  const [mine, setMine] = useState(false); const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false); const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(""); const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false); const [file, setFile] = useState<File | null>(null);
  const [url, setUrl] = useState(""); const [name, setName] = useState("");
  const [renaming, setRenaming] = useState(false); const [rename, setRename] = useState("");
  const request = useRef<{ file: File; name: string; ratio: string; id: string } | null>(null);
  const sequence = useRef(0); const controller = useRef<AbortController | null>(null);
  const modal = useRef<HTMLDialogElement>(null); const fileInput = useRef<HTMLInputElement>(null);
  const id = useId(); const confirm = useConfirmDialog(props.active);
  const items = props.state?.catalog?.scenes || [];
  const own = props.selected?.personal ? items.find(x => x.id === props.selected?.id && x.revision === props.selected?.revision) : null;
  const fail = (reason: unknown) => {
    if (reason instanceof ApiError && [401, 403].includes(reason.status)) latest.current.onError(reason);
    setError(reason instanceof Error ? reason.message : "背景操作未完成，请重试。");
  };
  async function load(refresh = false) {
    if (!latest.current.active || !latest.current.ownerKey) return;
    const current = ++sequence.current; const owner = latest.current.ownerKey; setLoading(true);
    try {
      const value = await (refresh ? avatarBackgroundApi.refresh() : avatarBackgroundApi.catalog());
      if (current === sequence.current && latest.current.active && owner === latest.current.ownerKey) latest.current.onState(value);
    } catch (reason) { if (current === sequence.current && latest.current.active) fail(reason); }
    finally { if (current === sequence.current) setLoading(false); }
  }
  useEffect(() => {
    sequence.current++; controller.current?.abort(); props.onState(null); setFile(null); setUploading(false);
    setError(""); setMessage(""); setRenaming(false); setBusy(false); setLoading(false); setName(""); setMine(false); setSearch(""); request.current = null;
    if (props.active && props.ownerKey) void load();
    return () => { sequence.current++; controller.current?.abort(); };
  }, [props.active, props.ownerKey]);
  useEffect(() => {
    if (props.active && props.state?.state === "refreshing") { const t = setTimeout(() => void load(), 1500); return () => clearTimeout(t); }
  }, [props.active, props.state?.state]);
  useEffect(() => {
    if (!file) { setUrl(""); return; }
    const next = URL.createObjectURL(file); setUrl(next); return () => URL.revokeObjectURL(next);
  }, [file]);
  useEffect(() => {
    if (!uploading || !props.active) return;
    const previous = document.activeElement; modal.current?.showModal();
    return () => { modal.current?.close(); if (previous instanceof HTMLElement && previous.isConnected) previous.focus(); };
  }, [uploading, props.active]);
  function chooseFile(candidate?: File) {
    if (!candidate) return;
    if (!/\.(png|jpe?g|webp)$/i.test(candidate.name) || candidate.size > 10 * 1024 * 1024) { setError("请选择10MB以内的JPG、PNG或WebP背景图片。"); return; }
    setFile(candidate); setName(candidate.name.replace(/\.[^.]+$/, "").slice(0, 80) || "我的背景"); setError(""); request.current = null;
  }
  async function saveUpload() {
    if (busy || !file || !name.trim()) return;
    const owner = props.ownerKey; const current = ++sequence.current;
    if (!request.current || request.current.file !== file || request.current.name !== name.trim() || request.current.ratio !== props.ratio)
      request.current = { file, name: name.trim(), ratio: props.ratio, id: crypto.randomUUID() };
    setBusy(true); setError(""); controller.current = new AbortController();
    try {
      const result = await avatarBackgroundApi.upload(file, name.trim(), props.ratio, request.current.id, owner, controller.current.signal);
      if (current !== sequence.current || owner !== latest.current.ownerKey || !latest.current.active) return;
      props.onState(result.library); setMine(true); setSearch("");
      const saved = result.library.catalog?.scenes.find(x => x.id === result.item.id);
      if (saved) props.onSelect(saved);
      setUploading(false); setFile(null); request.current = null;
      setMessage(saved ? "背景已保存并选中，仅当前账号可见。" : "背景已上传，列表暂未更新，请点击刷新后选择。");
    } catch (reason) { if (current === sequence.current && latest.current.active) fail(reason); }
    finally { if (current === sequence.current) setBusy(false); }
  }
  async function mutate(remove: boolean) {
    if (!own || busy) return;
    if (remove && !await confirm({ title: "移除这个背景？", message: "移除后不能用于新任务，已经生成的形象仍会保留。", confirmLabel: "移除背景", tone: "danger" })) return;
    const owner = props.ownerKey; const current = ++sequence.current; setBusy(true); setError("");
    try {
      const state = await (remove ? avatarBackgroundApi.remove(own) : avatarBackgroundApi.rename(own, rename.trim()));
      if (current !== sequence.current || owner !== latest.current.ownerKey || !latest.current.active) return;
      props.onState(state); setRenaming(false);
      props.onSelect(remove ? null : state.catalog?.scenes.find(x => x.id === own.id) || own);
      setMessage(remove ? "背景已移除，已生成的形象不受影响。" : "背景名称已更新。");
    } catch (reason) { if (current === sequence.current) fail(reason); }
    finally { if (current === sequence.current) setBusy(false); }
  }
  const visible = (mine ? items : props.publicItems).filter(x => (!search.trim() || [x.name, x.themeName, ...(x.styleTags || [])].filter(Boolean).join(' ').toLocaleLowerCase().includes(search.trim().toLocaleLowerCase())));
  return <div className="avatar-background-library">
    <div className="avatar-background-toolbar"><div role="tablist" aria-label="背景来源"><button type="button" role="tab" aria-selected={!mine} disabled={props.disabled || busy} onClick={() => setMine(false)}>场景库</button><button type="button" role="tab" aria-selected={mine} disabled={props.disabled || busy} onClick={() => setMine(true)}>我的背景（{items.length}）</button></div><button type="button" disabled={props.disabled || busy || !props.allowUpload} onClick={() => { setError(""); setUploading(true); }}>＋ 上传背景</button></div>
    {true && <div className="avatar-background-search"><input aria-label="搜索背景" value={search} onChange={e => setSearch(e.target.value)} placeholder="搜索背景名称" /><button type="button" disabled={loading || busy || props.disabled} onClick={() => void load(true)}>{loading ? "正在更新…" : "刷新我的背景"}</button></div>}
    {mine && <p className="avatar-background-note">仅当前账号可见；{props.state?.state === "stale" ? "正在使用上次缓存，生成前会重新核对。" : "上传和选图不产生生成费用。"}</p>}
    {error && <p className="avatar-scene-feedback is-error" role="alert">{error}</p>}{message && <p className="avatar-scene-feedback" role="status">{message}</p>}
    <p className="avatar-library-count">筛选匹配 {groupScenes(visible).length} 个场景主题 · {visible.length} 个构图 / 共 {(mine ? items : props.publicItems).length} 个构图；不适合当前构图的素材会注明原因。</p>
    {props.renderChoices(visible, props.disabled || busy || mine && !props.state?.catalog)}
    {mine && !items.length && !loading && <p className="avatar-background-note">上传正面拍摄的办公室、教室或门店空景，并给人物、座椅或双脚留出位置。</p>}
    {mine && own && <div className="avatar-background-actions"><button type="button" disabled={busy || props.disabled} onClick={() => { setRename(own.name); setRenaming(true); }}>重命名当前背景</button><button type="button" disabled={busy || props.disabled} onClick={() => void mutate(true)}>移除当前背景</button></div>}
    {renaming && own && <form className="avatar-background-rename" onSubmit={e => { e.preventDefault(); void mutate(false); }}><input aria-label="新的背景名称" maxLength={80} value={rename} onChange={e => setRename(e.target.value)} /><button disabled={busy || !rename.trim()}>保存名称</button><button type="button" disabled={busy} onClick={() => setRenaming(false)}>取消</button></form>}
    {uploading && props.active && createPortal(<dialog ref={modal} className="avatar-background-dialog" aria-labelledby={`${id}-title`} onCancel={e => { e.preventDefault(); if (!busy) setUploading(false); }}><form onSubmit={e => { e.preventDefault(); void saveUpload(); }}><header><div><h3 id={`${id}-title`}>上传自己的背景</h3><p>当前用于{props.ratio === "16:9" ? "横版16:9坐姿" : "竖版9:16站姿"}口播</p></div><button type="button" aria-label="关闭背景上传" disabled={busy} onClick={() => setUploading(false)}>×</button></header><div className="avatar-background-upload-grid"><div><button type="button" className="avatar-background-upload-preview" disabled={busy} onClick={() => fileInput.current?.click()}>{url ? <img src={url} alt="背景完整预览" /> : <span>选择背景图片<br />JPG / PNG / WebP，最大10MB</span>}</button><input ref={fileInput} hidden type="file" accept="image/jpeg,image/png,image/webp" onChange={e => chooseFile(e.target.files?.[0])} /><button type="button" disabled={busy} onClick={() => fileInput.current?.click()}>选择或更换图片</button></div><div><label htmlFor={`${id}-name`}>背景名称</label><input id={`${id}-name`} maxLength={80} value={name} disabled={busy} placeholder="例如：我的办公室" onChange={e => setName(e.target.value)} /><p>仅自己可见，不加入公共场景库。</p><p>{props.ratio === "16:9" ? "坐姿背景要给原椅和双手留位，前景不要被茶几或课桌占满。" : "站姿背景要有开阔前景，保留头顶、手势和脚部落地空间。"}</p><p>保存的是环境参考。生成时会调整光线与透视，上传不会立即合成图片。</p></div></div>{error && <p className="avatar-scene-feedback is-error" role="alert">{error}</p>}<footer><span>背景仅保存在本机</span><button type="button" disabled={busy} onClick={() => setUploading(false)}>取消</button><button className="avatar-scene-primary" disabled={busy || !file || !name.trim()}>{busy ? "正在保存…" : "保存并使用"}</button></footer></form></dialog>, document.body)}
  </div>;
}
