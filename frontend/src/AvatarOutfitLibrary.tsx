import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { avatarOutfitApi, type AvatarStyleItem, type AvatarStyleState } from "./avatar-style-api";
import { filterOutfits, outfitInventory, type OutfitFilter } from './avatar-library-metadata';

type Props = {
  compact?: boolean; active: boolean; ownerKey: string; disabled: boolean; ratio: string; allowUpload: boolean;
  publicItems: AvatarStyleItem[]; state: AvatarStyleState | null; selected: AvatarStyleItem | null;
  onState: (state: AvatarStyleState | null) => void; onSelect: (item: AvatarStyleItem | null) => void;
  onError: (error: unknown) => void; renderChoices: (items: AvatarStyleItem[], disabled: boolean) => ReactNode;
};

/** Uploading and browsing are free; generation remains in the parent quote flow. */
function markOutfits(state: AvatarStyleState): AvatarStyleState { return { ...state, catalog: state.catalog ? { ...state.catalog, outfits: state.catalog.outfits.map(item => ({ ...item, personal: true, referenceKind: "outfit" })) } : null }; }

export default function AvatarOutfitLibrary(props: Props) {
  const latest = useRef(props); latest.current = props;
  const [mine, setMine] = useState(false); const [search, setSearch] = useState("");
  const [category, setCategory] = useState<OutfitFilter>('all');
  const [style, setStyle] = useState(''); const [season, setSeason] = useState('');
  const [loading, setLoading] = useState(false); const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(""); const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false); const [file, setFile] = useState<File | null>(null);
  const [url, setUrl] = useState(""); const [name, setName] = useState("");
  const [renaming, setRenaming] = useState(false); const [rename, setRename] = useState("");
  const request = useRef<{ file: File; name: string; ratio: string; id: string } | null>(null);
  const sequence = useRef(0); const controller = useRef<AbortController | null>(null);
  const modal = useRef<HTMLDialogElement>(null); const fileInput = useRef<HTMLInputElement>(null);
  const id = useId(); const confirm = useConfirmDialog(props.active);
  const items = props.state?.catalog?.outfits || [];
  const own = props.selected?.personal ? items.find(x => x.id === props.selected?.id && x.revision === props.selected?.revision) : null;
  const fail = (reason: unknown) => {
    if (reason instanceof ApiError && [401, 403].includes(reason.status)) latest.current.onError(reason);
    setError(reason instanceof Error ? reason.message : "服装操作未完成，请重试。");
  };
  async function load(refresh = false) {
    if (!latest.current.active || !latest.current.ownerKey) return;
    const current = ++sequence.current; const owner = latest.current.ownerKey; setLoading(true);
    try {
      const value = await (refresh ? avatarOutfitApi.refresh() : avatarOutfitApi.catalog());
      if (current === sequence.current && latest.current.active && owner === latest.current.ownerKey) latest.current.onState(value);
    } catch (reason) { if (current === sequence.current && latest.current.active) fail(reason); }
    finally { if (current === sequence.current) setLoading(false); }
  }
  useEffect(() => {
    sequence.current++; controller.current?.abort(); props.onState(null); setFile(null); setUploading(false);
    setError(""); setMessage(""); setRenaming(false); setBusy(false); setLoading(false); setName(""); setMine(false); setSearch(""); setCategory('all'); setStyle(''); setSeason(''); request.current = null;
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
    if (!/\.(png|jpe?g|webp)$/i.test(candidate.name) || candidate.size > 10 * 1024 * 1024) { setError("请选择10MB以内的JPG、PNG或WebP服装图片。"); return; }
    setFile(candidate); setName(candidate.name.replace(/\.[^.]+$/, "").slice(0, 80) || "我的服装"); setError(""); request.current = null;
  }
  async function saveUpload() {
    if (busy || !file || !name.trim()) return;
    const owner = props.ownerKey; const current = ++sequence.current;
    if (!request.current || request.current.file !== file || request.current.name !== name.trim() || request.current.ratio !== props.ratio)
      request.current = { file, name: name.trim(), ratio: props.ratio, id: crypto.randomUUID() };
    setBusy(true); setError(""); controller.current = new AbortController();
    try {
      const result = await avatarOutfitApi.upload(file, name.trim(), props.ratio, request.current.id, owner, controller.current.signal);
      if (current !== sequence.current || owner !== latest.current.ownerKey || !latest.current.active) return;
      props.onState(markOutfits(result.library)); setMine(true); setSearch(""); setCategory('all'); setStyle(''); setSeason('');
      const saved = result.library.catalog?.outfits.find(x => x.id === result.item.id);
      if (saved) props.onSelect({ ...saved, referenceKind: "outfit" });
      setUploading(false); setFile(null); request.current = null;
      setMessage(saved ? "服装已保存并选中，仅当前账号可见。" : "服装已上传，列表暂未更新，请点击刷新后选择。");
    } catch (reason) { if (current === sequence.current && latest.current.active) fail(reason); }
    finally { if (current === sequence.current) setBusy(false); }
  }
  async function mutate(remove: boolean) {
    if (!own || busy) return;
    if (remove && !await confirm({ title: "移除这个服装？", message: "移除后不能用于新任务，已经生成的形象仍会保留。", confirmLabel: "移除服装", tone: "danger" })) return;
    const owner = props.ownerKey; const current = ++sequence.current; setBusy(true); setError("");
    try {
      const state = await (remove ? avatarOutfitApi.remove(own) : avatarOutfitApi.rename(own, rename.trim()));
      if (current !== sequence.current || owner !== latest.current.ownerKey || !latest.current.active) return;
      props.onState(markOutfits(state)); setRenaming(false);
      props.onSelect(remove ? null : markOutfits(state).catalog?.outfits.find(x => x.id === own.id) || own);
      setMessage(remove ? "服装已移除，已生成的形象不受影响。" : "服装名称已更新。");
    } catch (reason) { if (current === sequence.current) fail(reason); }
    finally { if (current === sequence.current) setBusy(false); }
  }
  const chooseSource = (own: boolean) => { setMine(own); setCategory('all'); setStyle(''); setSeason(''); setSearch(''); };
  const sourceItems = mine ? items : props.publicItems;
  const visible = filterOutfits(sourceItems, category, style, season, search);
  const inventory = outfitInventory(sourceItems);
  const styles = [...new Set(sourceItems.flatMap(item => item.styleTags || []))].sort();
  return <div className="avatar-background-library">
    <div className="avatar-background-toolbar"><div role="tablist" aria-label="服装来源"><button type="button" role="tab" aria-selected={!mine} disabled={props.disabled || busy} onClick={() => chooseSource(false)}>服装库</button><button type="button" role="tab" aria-selected={mine} disabled={props.disabled || busy} onClick={() => chooseSource(true)}>我的服装（{items.length}）</button></div><button type="button" disabled={props.disabled || busy || !props.allowUpload} onClick={() => { setError(""); setUploading(true); }}>＋ 上传服装</button></div>
    <div className="avatar-background-search"><input aria-label="搜索服装" value={search} onChange={e => setSearch(e.target.value)} placeholder="搜索服装、风格或搭配" /><button type="button" disabled={loading || busy || props.disabled} onClick={() => void load(true)}>{loading ? "正在更新…" : "刷新我的服装"}</button></div>
    <details className="avatar-library-extra-filters" open={!props.compact}><summary>更多服装筛选</summary><div className="avatar-library-metadata-filters">
      <label>服装类型<select aria-label="服装类型" value={category} onChange={e => setCategory(e.target.value as OutfitFilter)}><option value="all">全部</option><option value="male">男装（{inventory.male}套）</option><option value="female">女装（{inventory.female}套）</option><option value="unisex">中性（{inventory.unisex}套）</option><option value="male-inclusive">男装＋中性</option><option value="female-inclusive">女装＋中性</option><option value="unclassified">未标注（{inventory.unclassified}套）</option></select></label>
      <label>风格<select aria-label="服装风格" value={style} onChange={e => setStyle(e.target.value)}><option value="">全部风格</option>{styles.map(tag => <option key={tag}>{tag}</option>)}</select></label>
      <label>季节<select aria-label="服装季节" value={season} onChange={e => setSeason(e.target.value)}><option value="">全部季节</option><option value="spring">春</option><option value="summer">夏</option><option value="autumn">秋</option><option value="winter">冬</option></select></label>
      <button type="button" onClick={() => { setCategory('all'); setStyle(''); setSeason(''); setSearch(''); }}>清除服装筛选</button>
    </div></details>
    {mine && <p className="avatar-background-note">仅当前账号可见；{props.state?.state === "stale" ? "正在使用上次缓存，生成前会重新核对。" : "上传和选图不产生生成费用。"}</p>}
    {error && <p className="avatar-scene-feedback is-error" role="alert">{error}</p>}{message && <p className="avatar-scene-feedback" role="status">{message}</p>}
    <p className="avatar-library-count">筛选匹配 {visible.length} / 共 {(mine ? items : props.publicItems).length} 项；不适合当前构图的素材会注明原因。</p>
    {props.renderChoices(visible, props.disabled || busy || mine && !props.state?.catalog)}
    {mine && !items.length && !loading && <p className="avatar-background-note">上传衣架、平铺或穿搭照片；有模特时仅参考服装，不采用模特的脸。</p>}
    {mine && own && <div className="avatar-background-actions"><button type="button" disabled={busy || props.disabled} onClick={() => { setRename(own.name); setRenaming(true); }}>重命名当前服装</button><button type="button" disabled={busy || props.disabled} onClick={() => void mutate(true)}>移除当前服装</button></div>}
    {renaming && own && <form className="avatar-background-rename" onSubmit={e => { e.preventDefault(); void mutate(false); }}><input aria-label="新的服装名称" maxLength={80} value={rename} onChange={e => setRename(e.target.value)} /><button disabled={busy || !rename.trim()}>保存名称</button><button type="button" disabled={busy} onClick={() => setRenaming(false)}>取消</button></form>}
    {uploading && props.active && createPortal(<dialog ref={modal} className="avatar-background-dialog" aria-labelledby={`${id}-title`} onCancel={e => { e.preventDefault(); if (!busy) setUploading(false); }}><form onSubmit={e => { e.preventDefault(); void saveUpload(); }}><header><div><h3 id={`${id}-title`}>上传自己的服装</h3><p>用于参考服装款式、颜色和细节</p></div><button type="button" aria-label="关闭服装上传" disabled={busy} onClick={() => setUploading(false)}>×</button></header><div className="avatar-background-upload-grid"><div><button type="button" className="avatar-background-upload-preview" disabled={busy} onClick={() => fileInput.current?.click()}>{url ? <img src={url} alt="服装完整预览" /> : <span>选择服装图片<br />JPG / PNG / WebP，最大10MB</span>}</button><input ref={fileInput} hidden type="file" accept="image/jpeg,image/png,image/webp" onChange={e => chooseFile(e.target.files?.[0])} /><button type="button" disabled={busy} onClick={() => fileInput.current?.click()}>选择或更换图片</button></div><div><label htmlFor={`${id}-name`}>服装名称</label><input id={`${id}-name`} maxLength={80} value={name} disabled={busy} placeholder="例如：我的办公室" onChange={e => setName(e.target.value)} /><p>仅自己可见，不加入公共服装库。</p><p>衣架、平铺或穿搭照片均可；只参考服装，不采用照片中模特的身份。</p><p>未展示的服装部位沿用人物原照片；上传不会立即生成或扣费。</p></div></div>{error && <p className="avatar-scene-feedback is-error" role="alert">{error}</p>}<footer><span>服装仅保存在本机</span><button type="button" disabled={busy} onClick={() => setUploading(false)}>取消</button><button className="avatar-scene-primary" disabled={busy || !file || !name.trim()}>{busy ? "正在保存…" : "保存并使用"}</button></footer></form></dialog>, document.body)}
  </div>;
}
