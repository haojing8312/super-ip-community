import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { writingApi, type PromptCategory, type PromptTemplate, type PromptTemplateInput } from "./writing-api";
import "./writing-tools.css";

export interface PromptTemplateManagerProps {
  onClose: () => void;
  onChanged: () => void;
  onAuthError: (error: unknown) => void;
}
type TemplateForm = PromptTemplateInput & { id: string; version: number; builtin: boolean };
const blank = (category: PromptCategory): TemplateForm => ({ id: "", version: 0, category, name: "", description: "", content: "", model: "", builtin: false });
const fields = (item: PromptTemplate): TemplateForm => ({ id: item.id, version: item.version, category: item.category, name: item.name, description: item.description, content: item.content, model: item.model || "", builtin: item.builtin });
const errorMessage = (error: unknown) => error instanceof Error ? error.message : "操作未完成，请重试。";

/** <PromptTemplateManager onClose={close} onChanged={reloadTemplates} onAuthError={handleAuth} /> */
export default function PromptTemplateManager({ onClose, onChanged, onAuthError }: PromptTemplateManagerProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const headingId = useId();
  const confirm = useConfirmDialog();
  const alive = useRef(true);
  const locked = useRef(false);
  const stopped = useRef(false);
  const readSequence = useRef(0);
  const request = useRef<{ payload: string; id: string } | null>(null);
  const [category, setCategory] = useState<PromptCategory>("writing");
  const [items, setItems] = useState<PromptTemplate[]>([]);
  const [form, setForm] = useState<TemplateForm>(() => blank("writing"));
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(true);
  const [conflict, setConflict] = useState(false);
  const fail = useCallback((failure: unknown) => {
    if (failure instanceof ApiError && isAuthenticationError(failure)) { stopped.current = true; onAuthError(failure); }
    else if (alive.current) { setError(failure); if (failure instanceof ApiError && failure.status === 409) setConflict(true); }
  }, [onAuthError]);
  const load = useCallback(async (nextCategory: PromptCategory) => {
    const sequence = ++readSequence.current;
    setLoading(true);
    try {
      const result = await writingApi.templates(nextCategory);
      if (!alive.current || sequence !== readSequence.current) return;
      setItems(result.items.filter(item => !item.archived));
    } catch (failure) { if (sequence === readSequence.current) fail(failure); }
    finally { if (alive.current && sequence === readSequence.current) setLoading(false); }
  }, [fail]);
  useEffect(() => {
    alive.current = true;
    const element = dialog.current;
    const trigger = document.activeElement;
    element?.showModal();
    return () => { alive.current = false; readSequence.current++; element?.close(); if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus(); };
  }, []);
  useEffect(() => { void load(category); }, [category, load]);
  useEffect(() => {
    if (!loading && !form.id && !dirty && items.length) setForm(fields(items[0]));
  }, [items, loading]);
  async function mayDiscard() {
    return !dirty || await confirm({ title: "放弃尚未保存的模板修改？", message: "已保存的模板版本会保留。", confirmLabel: "放弃修改", cancelLabel: "继续编辑" });
  }
  async function close() { if (!busy && await mayDiscard()) onClose(); }
  async function changeCategory(next: PromptCategory) {
    if (category === next || busy || !await mayDiscard()) return;
    setCategory(next); setItems([]); setForm(blank(next)); setDirty(false); setError(""); setNotice(""); setConflict(false);
  }
  async function select(item: PromptTemplate) {
    if (busy || !await mayDiscard()) return;
    setForm(fields(item)); setDirty(false); setError(""); setNotice(""); setConflict(false);
  }
  async function newTemplate(copy = false) {
    if (busy || !await mayDiscard()) return;
    setForm(copy ? { ...form, id: "", version: 0, builtin: false, name: `${form.name}（副本）` } : blank(category));
    setDirty(true); setError(""); setNotice(""); setConflict(false);
  }
  function update<K extends keyof PromptTemplateInput>(key: K, value: PromptTemplateInput[K]) {
    setForm(previous => ({ ...previous, [key]: value })); setDirty(true); setNotice("");
  }
  async function save() {
    if (locked.current || stopped.current || form.builtin || !form.name.trim() || !form.content.trim()) return;
    locked.current = true; setBusy("save"); setError("");
    const input: PromptTemplateInput = { category: form.category, name: form.name.trim(), description: form.description.trim(), content: form.content.trim(), model: form.model.trim() };
    const payload = JSON.stringify(input);
    if (!request.current || request.current.payload !== payload) request.current = { payload, id: crypto.randomUUID() };
    try {
      const result = form.id ? await writingApi.updateTemplate(form.id, { ...input, expected_version: form.version })
        : await writingApi.createTemplate({ ...input, request_id: request.current.id });
      if (!alive.current) return;
      request.current = null; setForm(fields(result.template)); setDirty(false); setConflict(false);
      setNotice("模板已保存。已有任务继续使用原先的模板版本，重新选择后才更新。");
      onChanged(); await load(category);
    } catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  async function archive() {
    if (locked.current || stopped.current || !form.id || form.builtin) return;
    if (!await confirm({ title: `归档「${form.name}」？`, message: "归档后不能再选择此模板；已有任务和历史稿件使用的模板会保留。", confirmLabel: "归档模板", cancelLabel: "保留模板" })) return;
    locked.current = true; setBusy("archive"); setError("");
    try {
      await writingApi.archiveTemplate(form.id, form.version);
      if (!alive.current) return;
      setForm(blank(category)); setDirty(false); setConflict(false); setNotice("模板已归档，已有任务使用的模板版本仍会保留。"); onChanged(); await load(category);
    } catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  async function reloadSelected() {
    if (!await mayDiscard()) return;
    try {
      const result = await writingApi.templates(category);
      if (!alive.current) return;
      setItems(result.items.filter(item => !item.archived));
      const latest = result.items.find(item => item.id === form.id && !item.archived);
      setForm(latest ? fields(latest) : blank(category)); setDirty(false); setConflict(false); setError("");
    } catch (failure) { fail(failure); }
  }
  return <dialog ref={dialog} className="writing-dialog prompt-manager" aria-labelledby={headingId} onCancel={event => { event.preventDefault(); void close(); }}>
    <header className="writing-dialog-heading"><div><h2 id={headingId}>提示词管理</h2></div><button type="button" className="writing-close" disabled={Boolean(busy)} onClick={() => void close()}>关闭</button></header>
    <nav className="prompt-category-tabs" aria-label="提示词分类"><button type="button" aria-pressed={category === "writing"} onClick={() => void changeCategory("writing")}>文案写作提示词</button><button type="button" aria-pressed={category === "title"} onClick={() => void changeCategory("title")}>标题写作提示词</button></nav>
    {error && <div className="writing-alert error" role="alert">{error}{conflict ? <button type="button" disabled={Boolean(busy)} onClick={() => void reloadSelected()}>重新载入最新模板</button> : <button type="button" disabled={Boolean(busy)} onClick={() => void load(category)}>重新读取</button>}</div>}
    {notice && <div className="writing-alert" role="status">{notice}</div>}
    <div className="prompt-manager-body"><aside className="prompt-library"><button type="button" className="writing-secondary" disabled={Boolean(busy)} onClick={() => void newTemplate()}>新增提示词</button><div className="prompt-library-list" aria-busy={loading}>{loading ? <p className="writing-muted">正在读取模板…</p> : !items.length ? <p className="writing-muted">此分类还没有模板。</p> : items.map(item => <button key={item.id} type="button" aria-current={form.id === item.id ? "true" : undefined} onClick={() => void select(item)}><strong>{item.name}</strong><small>{item.builtin ? "内置" : "自定义"} · v{item.version}</small></button>)}</div></aside>
      <form className="prompt-editor" onSubmit={event => { event.preventDefault(); void save(); }}>
        <div className="prompt-editor-heading"><strong>{form.id ? form.name : "新增提示词"}</strong><span>{form.builtin ? "内置 · 只读" : form.id ? `版本 ${form.version}` : "尚未保存"}</span></div>
        <div className="prompt-editor-fields"><label><span>名称 <em>*</em></span><input required maxLength={100} value={form.name} readOnly={form.builtin} disabled={Boolean(busy)} onChange={event => update("name", event.target.value)} placeholder="给模板起一个便于选择的名称" /></label><label><span>模型</span><input value={form.model} maxLength={128} readOnly={form.builtin} disabled={Boolean(busy)} onChange={event => update("model", event.target.value)} placeholder="留空则沿用 WorkBuddy 设置" /></label><label className="prompt-wide"><span>描述</span><input value={form.description} maxLength={1000} readOnly={form.builtin} disabled={Boolean(busy)} onChange={event => update("description", event.target.value)} placeholder="适用场景与写作目标（选填）" /></label><label className="prompt-content-field prompt-wide"><span>提示词内容 <em>*</em></span><textarea required maxLength={20000} value={form.content} readOnly={form.builtin} disabled={Boolean(busy)} onChange={event => update("content", event.target.value)} placeholder="描述写作风格、结构和需要保留的事实…" /></label></div>
        <footer className="prompt-editor-actions">{form.id && !form.builtin && <button type="button" className="writing-danger" disabled={Boolean(busy)} onClick={() => void archive()}>归档</button>}<span>{dirty ? "有未保存的修改" : ""}</span>{form.builtin ? <button type="button" className="writing-primary" disabled={Boolean(busy)} onClick={() => void newTemplate(true)}>另存为自定义模板</button> : <button type="submit" className="writing-primary" disabled={Boolean(busy) || !dirty || !form.name.trim() || !form.content.trim()}>{busy === "save" ? "正在保存…" : "保存模板"}</button>}</footer>
      </form></div>
  </dialog>;
}
