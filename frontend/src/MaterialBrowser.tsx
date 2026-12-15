import ArticleSourcePicker from "./ArticleSourcePicker";
import MediaPreview from "./MediaPreview";
import RawModelOutput from "./RawModelOutput";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { ProductionModal } from "./production/common";
import { materialApi, refs, type MaterialCategory, type MaterialItem, type MaterialRef } from "./material-library-api";
import "./material-library.css";

type Props = { active?: boolean; initial?: MaterialRef[]; selecting?: boolean; onChoose?: (items: MaterialRef[]) => boolean | void;
  onClose?: () => void; onOpenScript?: (projectId: string) => void; onUse?: (items: MaterialRef[]) => void; onAuthError: (error: unknown) => void };
export default function MaterialBrowser({ active = true, initial = [], selecting = false, onChoose, onClose, onUse, onOpenScript, onAuthError }: Props) {
  const confirm = useConfirmDialog(active);
  const [categories, setCategories] = useState<MaterialCategory[]>([]);
  const [items, setItems] = useState<MaterialItem[]>([]);
  const [chosen, setChosen] = useState<MaterialRef[]>(initial);
  const [category, setCategory] = useState("");
  const [query, setQuery] = useState("");
  const [tag, setTag] = useState<string[]>([]);
  const [kind, setKind] = useState("");
  const [tagQuery, setTagQuery] = useState("");
  const [tagDraft, setTagDraft] = useState("");
  const [pendingUpload, setPendingUpload] = useState<{ files: File[]; group: string }>();
  const [tags, setTags] = useState<{ tag: string; count: number }[]>([]);
  const [showTags, setShowTags] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [loading, setLoading] = useState(true);
  const [limit, setLimit] = useState(48);
  const [articleOpen, setArticleOpen] = useState(false);
  const [selected, setSelected] = useState<MaterialItem>();
  const [autoAnalyze, setAutoAnalyze] = useState(true);
  const [categoryEdit, setCategoryEdit] = useState<{ id?: string; name: string }>();
  const input = useRef<HTMLInputElement>(null);
  const uploading = useRef(false);
  const live = useRef(true);
  const readEpoch = useRef(0);
  const latest = useRef(onAuthError); latest.current = onAuthError;
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  useEffect(() => { if (!notice) return; const timer = setTimeout(() => setNotice(""), 3500); return () => clearTimeout(timer); }, [notice]);
  const fail = useCallback((reason: unknown) => {
    if (!live.current) return;
    setError(reason instanceof Error ? reason : "操作未完成，请重试。");
    if (reason instanceof ApiError && isAuthenticationError(reason)) latest.current(reason);
  }, []);
  const refresh = useCallback(async () => {
    const epoch = ++readEpoch.current;
    const [list, groups, tagList] = await Promise.all([materialApi.list(category, query, tag, kind), materialApi.categories(), materialApi.tags(category, kind)]);
    if (!live.current || epoch !== readEpoch.current) return;
    setItems(list.items); setCategories(groups.categories); setTags(tagList.items); setLoading(false);
  }, [category, query, tag, kind]);
  useEffect(() => {
    if (!active) return;
    let current = true;
    const timer = setTimeout(() => { if (current) void refresh().catch(fail); }, 200);
    const poll = setInterval(() => { if (current) void refresh().catch(fail); }, 4000);
    return () => { current = false; clearTimeout(timer); clearInterval(poll); };
  }, [active, refresh, fail]);
  useEffect(() => { void materialApi.settings().then(v => { if (live.current) setAutoAnalyze(v.auto_analyze); }).catch(fail); }, [fail]);
  useEffect(() => { setLimit(48); }, [category, query, tag, kind]);
  useEffect(() => { if (!active) setArticleOpen(false); }, [active]);
  const currentGroup = categories.find(c => c.id === category);
  const groupName = (group: MaterialCategory) => !group.is_system && group.name === "未分组" ? "未分组（已有分组）" : group.name;
  function prepareUpload(files: FileList | File[]) {
    if (busy || uploading.current) return;
    const entries = Array.from(files);
    if (entries.length) setPendingUpload({ files: entries, group: category || categories.find(c => c.is_system)?.id || "" });
  }
  const ids = new Set(chosen.map(i => i.id));
  const running = items.filter(i => ["queued", "running"].includes(i.analysis_status));
  const failed = items.filter(i => ["failed", "interrupted"].includes(i.analysis_status));
  const toggle = (item: MaterialItem) => setChosen(old => ids.has(item.id) ? old.filter(i => i.id !== item.id) : [...old, ...refs([item])]);
  async function action(key: string, fn: () => Promise<unknown>) {
    if (busy) return;
    setBusy(key); setError("");
    try { await fn(); await refresh(); } catch (reason) { fail(reason); } finally { if (live.current) setBusy(""); }
  }
  async function upload(files: FileList | File[], targetGroup: string) {
    if (busy || uploading.current) return;
    uploading.current = true;
    const entries = Array.from(files);
    setError("");
    for (let index = 0; index < entries.length; index++) {
      const file = entries[index]; setBusy(`正在上传 ${index + 1}/${entries.length}`);
      try {
        const params = new URLSearchParams({ request_id: crypto.randomUUID(), auto_analyze: String(autoAnalyze) });
        if (targetGroup) params.set("category_id", targetGroup);
        const response = await fetch(`/api/material-catalog/items/import?${params}`, { method: "POST", body: file,
          headers: { "content-type": file.type || "application/octet-stream", "x-filename": encodeURIComponent(file.name) }, signal: AbortSignal.timeout(420000) });
        const data = await response.json();
        if (!response.ok) throw new ApiError(response.status, data.error?.code || "upload_failed", data.error?.message || "上传未完成，请重试。");
        if (!live.current) { uploading.current = false; return; }
        if (selecting) setChosen(old => [...old.filter(i => i.id !== data.item.id), ...refs([data.item])]);
        setNotice(`已添加 ${file.name}`);
      } catch (reason) { fail(reason); }
    }
    uploading.current = false;
    if (live.current) { setBusy(""); await refresh().catch(fail); }
  }
  return <div className="ml-browser" onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); if (e.dataTransfer.files.length) prepareUpload(e.dataTransfer.files); }}>
    <header className="ml-top"><div><h2>{selecting ? "选择素材" : "素材库"}</h2>{!selecting && <p>直接上传照片和视频，按需创建产品、服务或项目分组。</p>}</div><button type="button" className="pd-primary" disabled={!!busy || loading} onClick={() => input.current?.click()}>上传素材</button>{!selecting && <button type="button" className="pd-secondary" onClick={() => setArticleOpen(true)}>从网页导入</button>}
      <input ref={input} type="file" multiple hidden accept=".mp4,.mov,.mkv,.avi,.png,.jpg,.jpeg,.webp" onChange={e => { if (e.target.files) prepareUpload(e.target.files); e.target.value = ""; }} /></header>
    <div className="ml-layout"><nav className="ml-categories" aria-label="素材分组"><button type="button" aria-pressed={!category} onClick={() => { setCategory(""); setTag([]); }}>全部素材</button>{categories.map(c => <button type="button" key={c.id} aria-pressed={category === c.id} onClick={() => { setCategory(c.id); setTag([]); }}>{groupName(c)}<small>{c.count}</small></button>)}
      {!selecting && <button type="button" onClick={() => setCategoryEdit({ name: "" })}>＋ 新建分组</button>}</nav>
    <section className="ml-content" aria-label="素材列表"><div className="ml-filters"><input className="ml-search" aria-label="搜索素材" value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索名称、标签或画面描述" />
      <select aria-label="媒体类型" value={kind} onChange={e => setKind(e.target.value)}><option value="">图片与视频</option><option value="image">仅图片</option><option value="video">仅视频</option></select></div>
    <div className="ml-tools"><button type="button" className="pd-text-button" onClick={() => setShowTags(!showTags)} aria-expanded={showTags}>按标签找{tag.length ? ` · ${tag.length}个` : ""}</button>
      {items.length > 0 && <button type="button" className="pd-text-button" disabled={!!busy} onClick={() => setChosen(old => [...old.filter(i => !items.some(v => v.id === i.id)), ...refs(items)])}>全选当前结果（{items.length}份）</button>}
      {!selecting && currentGroup && !currentGroup.is_system && <button type="button" className="pd-text-button" onClick={() => setCategoryEdit({ id: category, name: currentGroup.name })}>修改分组名称</button>}</div>
    {showTags && <div className="ml-tag-filter"><p>多个标签同时匹配</p><input aria-label="查找标签" placeholder="输入标签名称" value={tagQuery} onChange={e => setTagQuery(e.target.value)} /><div className="ml-tags"><button type="button" aria-pressed={!tag.length} onClick={() => setTag([])}>全部标签</button>{tags.filter(t => t.tag.includes(tagQuery.trim().toLowerCase())).map(t => <button type="button" key={t.tag} aria-pressed={tag.includes(t.tag)} onClick={() => setTag(old => old.includes(t.tag) ? old.filter(v => v !== t.tag) : [...old, t.tag])}>{t.tag}<small>{t.count}</small></button>)}{!tags.length && <span>素材整理后会自动出现标签。</span>}</div></div>}
    {!!tag.length && <div className="ml-tags ml-active-tags">{tag.map(t => <button type="button" key={t} onClick={() => setTag(old => old.filter(v => v !== t))}>{t} ×</button>)}<button type="button" onClick={() => setTag([])}>清除标签筛选</button></div>}
    {error && <p role="alert" className="pd-error-text">{error}</p>}
    {busy && <p role="status">{busy === "save" ? "正在保存…" : busy === "analyze" ? "正在安排整理…" : busy}</p>}
    {running.length > 0 && <p role="status" className="ml-status">正在整理 {running.length} 份素材…<button type="button" className="pd-text-button" disabled={!!busy} onClick={() => void action("正在停止整理…", () => Promise.all(running.filter(i => i.analysis_job_id).map(i => materialApi.cancel(i.analysis_job_id!))))}>停止整理</button></p>}
    {!!failed.length && <p className="ml-status">{failed.length} 份素材尚未整理完成。<button type="button" className="pd-text-button" disabled={!!busy} onClick={() => void action("analyze", () => materialApi.analyze(failed))}>重试</button></p>}
    {notice && <p role="status" className="ml-status">{notice}</p>}
    {loading ? <p>正在读取素材…</p> : !items.length ? <div className="ml-empty"><h3>{query || tag.length || kind ? "没有找到匹配素材" : "把自己的照片、视频放进来"}</h3><p>可以多选文件上传或拖入，无需先创建分组。</p></div> :
      <div className="ml-grid">{items.slice(0, limit).map(item => <article key={item.id} className={ids.has(item.id) ? "is-selected" : ""}>
        <label className="ml-check"><input type="checkbox" aria-label={`选择 ${item.name}`} checked={ids.has(item.id)} onChange={() => toggle(item)} /></label>
        <button type="button" className="ml-preview" aria-label={`预览 ${item.name}`} onClick={() => { setSelected(item); setTagDraft(item.tags.join("，")); }}>{item.kind === "image" ? <img loading="lazy" src={item.file_url} alt={item.name} /> : <MediaPreview preload="metadata" src={item.file_url + "#t=0.1"} muted />}</button>
        <div className="ml-card-caption"><strong title={item.name}>{item.name}</strong><small>{item.kind === "image" ? "图片" : `${item.duration.toFixed(1)} 秒`}</small></div><div className="ml-card-tags">{item.tags.slice(0, 2).map(t => <span key={t}>{t}</span>)}{item.tags.length > 2 && <span>+{item.tags.length - 2}</span>}</div></article>)}</div>}
    {items.length > limit && <button type="button" className="pd-secondary" onClick={() => setLimit(limit + 48)}>显示更多</button>}
    {chosen.length > 0 && <footer className="ml-selection"><strong>已选 {chosen.length} 份</strong><button type="button" className="pd-text-button" onClick={() => setChosen([])}>清空选择</button>
      {!selecting && onUse && <button type="button" className="pd-primary" disabled={!!busy} onClick={() => void action("save", async () => { const value = await materialApi.select(chosen); onUse(refs(value.items)); })}>用于剪辑</button>}
      {!selecting && <><select aria-label="批量移动分组" value="" disabled={!!busy} onChange={e => { const id = e.target.value; if (id) void action("save", async () => { const value = await materialApi.select(chosen, id); setChosen(refs(value.items)); }); }}><option value="">移动到分组</option>{categories.map(c => <option key={c.id} value={c.id}>{groupName(c)}</option>)}</select><button type="button" className="pd-secondary" disabled={!!busy} onClick={() => void action("analyze", () => materialApi.analyze(chosen))}>整理所选素材</button></>}
      {selecting && <button type="button" className="pd-primary" disabled={!!busy} onClick={() => void action("save", async () => { const value = await materialApi.select(chosen); if (onChoose?.(refs(value.items)) !== false) onClose?.(); })}>关联所选素材</button>}</footer>}
    {!selecting && <details className="ml-settings"><summary>整理设置</summary><p>素材看图使用独立视觉模型 hy3，通过 WorkBuddy 运行。AI 设置中的文字模型用于写稿与分析文字，不会替换这里的看图模型。视频会分批查看采样画面，可能有多次调用。</p><label><input type="checkbox" checked={autoAnalyze} onChange={e => { const checked = e.target.checked; void action("save", async () => { await materialApi.setAuto(checked); setAutoAnalyze(checked); }); }} />上传后自动整理</label><p>自动生成画面描述和内容标签，保留你指定的分组及人工标签。</p></details>}
    </section></div>
    {articleOpen && active && <ProductionModal title="从网页导入素材" wide onClose={() => setArticleOpen(false)}>
      <ArticleSourcePicker onAuthError={onAuthError} onImported={() => void refresh().catch(fail)} onOpenScript={onOpenScript} />
    </ProductionModal>}
    {pendingUpload && <ProductionModal title="上传素材" onClose={() => setPendingUpload(undefined)}><div className="ml-detail"><p>本次已选 {pendingUpload.files.length} 个文件，统一放入以下分组。</p><label>上传到<select aria-label="上传到分组" value={pendingUpload.group} onChange={e => setPendingUpload({ ...pendingUpload, group: e.target.value })}>{!categories.some(c => c.is_system) && <option value="">未分组</option>}{categories.map(c => <option key={c.id} value={c.id}>{groupName(c)}</option>)}</select></label><p>无需先建分组，上传后可批量归组。自动整理只补内容描述和标签。</p><button type="button" className="pd-primary" disabled={!!busy} onClick={() => { const pending = pendingUpload; setPendingUpload(undefined); void upload(pending.files, pending.group); }}>开始上传</button></div></ProductionModal>}
    {categoryEdit && <ProductionModal title={categoryEdit.id ? "修改分组名称" : "新建分组"} onClose={() => setCategoryEdit(undefined)}><p>用自己的产品、服务或项目名称。</p><input aria-label="分组名称" value={categoryEdit.name} maxLength={64} onChange={e => setCategoryEdit({ ...categoryEdit, name: e.target.value })} /><button type="button" className="pd-primary" disabled={!!busy || !categoryEdit.name.trim()} onClick={() => void action("save", async () => { await materialApi.category(categoryEdit.name, categoryEdit.id); setCategoryEdit(undefined); })}>保存</button></ProductionModal>}
    {selected && <ProductionModal title="素材详情" onClose={() => setSelected(undefined)}><div className="ml-detail">
      {selected.kind === "image" ? <img src={selected.file_url} alt={selected.name} /> : <MediaPreview controls src={selected.file_url} />}
      <label>名称<input value={selected.name} maxLength={200} onChange={e => setSelected({ ...selected, name: e.target.value })} /></label>
      <label>所属分组<select value={selected.category_id} onChange={e => setSelected({ ...selected, category_id: e.target.value })}>{categories.map(c => <option key={c.id} value={c.id}>{groupName(c)}</option>)}</select></label>
      <label>画面说明<textarea rows={3} maxLength={2000} value={selected.description} onChange={e => setSelected({ ...selected, description: e.target.value })} placeholder="可以不填，由AI自动整理" /></label>
      <label>标签<input value={tagDraft} onChange={e => setTagDraft(e.target.value)} placeholder="用逗号分隔，可增删AI标签" /></label>
      {selected.analysis_error && <RawModelOutput collapsed text={selected.analysis_raw_output} truncated={selected.analysis_raw_output_truncated} />}{selected.analysis_error && <p className="pd-error-text">{selected.analysis_error}</p>}
      <div className="ml-tools"><button type="button" className="pd-primary" disabled={!!busy || !selected.name.trim()} onClick={() => void action("save", async () => { const value = await materialApi.save({ ...selected, tags: tagDraft.split(/[,，]/).map(t => t.trim()).filter(Boolean).slice(0, 12) }); setChosen(old => old.map(i => i.id === value.item.id ? refs([value.item])[0] : i)); setSelected(undefined); })}>保存</button>
        <button type="button" className="pd-secondary" disabled={!!busy} onClick={() => void action("analyze", async () => { await materialApi.analyze([selected], true); setSelected(undefined); })}>重新整理</button>
        <button type="button" className="pd-text-button" disabled={!!busy} onClick={async () => { if (await confirm({ title: "移除素材？", message: `将从素材库移除“${selected.name}”。已保存的成片保留。`, confirmLabel: "移除", tone: "danger" })) void action("save", async () => { await materialApi.remove(selected.id); setChosen(old => old.filter(i => i.id !== selected.id)); setSelected(undefined); }); }}>移除素材</button></div></div></ProductionModal>}
  </div>;
}
