import { useFeedbackNotice, useScopedError } from "./Notifications";
import { isAuthenticationError } from "./feedback-policy";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { customerApi, generateCustomerReply, importKnowledge, type CustomerInquiry, type KnowledgeDocument, type ReceptionPolicy } from "./customer-service-api";
import "./customer-service.css";
import CustomerNativeControls from "./CustomerNativeControls";

type Props = { active: boolean; mode: "knowledge" | "customer-service"; onAuthError: (error: unknown) => void; onSettings: () => void; onNativeNavigate: (entry: "updates" | "settings" | "knowledge") => void };
const emptyPolicy: ReceptionPolicy = { version: 0, name: "企业客服", instructions: "礼貌、简洁地回答；信息不足时转交人工。", document_ids: [] };
const docState = (doc: KnowledgeDocument) => doc.expired ? "已过期" : doc.enabled ? doc.has_unpublished_changes ? "已启用 · 有未发布修改" : "已启用" : "未启用";

export default function CustomerServiceWorkspace({ active, mode, onAuthError, onSettings, onNativeNavigate }: Props) {
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]); const [selectedDoc, setSelectedDoc] = useState<KnowledgeDocument | null>(null);
  const [title, setTitle] = useState(""); const [content, setContent] = useState(""); const [expiry, setExpiry] = useState(""); const [dirty, setDirty] = useState(false);
  const [policy, setPolicy] = useState<ReceptionPolicy>(emptyPolicy); const [policyDirty, setPolicyDirty] = useState(false);
  const [inquiries, setInquiries] = useState<CustomerInquiry[]>([]); const [selected, setSelected] = useState<CustomerInquiry | null>(null);
  const [label, setLabel] = useState(""); const [incoming, setIncoming] = useState(""); const [replyDraft, setReplyDraft] = useState("");
  const [busy, setBusy] = useState(false); const [generating, setGenerating] = useState(false); const [message, setMessage] = useFeedbackNotice(active); const [failure, setFailure] = useScopedError(); const [status, setStatus] = useState("");
  const [loaded, setLoaded] = useState(false); const [runtimePresent, setRuntimePresent] = useState(false);
  const controller = useRef<AbortController | null>(null); const mounted = useRef(true); const revision = useRef(0); const policyDirtyRef = useRef(false); policyDirtyRef.current = policyDirty;
  const confirm = useConfirmDialog(active);
  function error(value: unknown) { if (!mounted.current) return; setFailure(value instanceof Error ? value : "操作未完成，请重试。"); if (value instanceof ApiError && isAuthenticationError(value)) onAuthError(value); }
  function selectDoc(doc: KnowledgeDocument | null) { setSelectedDoc(doc); setTitle(doc?.title || ""); setContent(doc?.content || ""); setExpiry(doc?.expires_at?.slice(0, 10) || ""); setDirty(false); }
  function selectInquiry(item: CustomerInquiry) { setSelected(item); setReplyDraft(item.reply?.answer || ""); }
  async function refresh() {
    const version = ++revision.current;
    const [docs, settings, history, state] = await Promise.all([customerApi.documents(), customerApi.policy(), customerApi.inquiries(), api<{ runtime_present: boolean }>("/customer-service/status")]);
    if (!mounted.current || version !== revision.current) return;
    setDocuments(docs.items); setInquiries(history.items); setSelected(current => current ? history.items.find(item => item.id === current.id) || current : null); setRuntimePresent(state.runtime_present); if (!policyDirtyRef.current) setPolicy(settings); setLoaded(true);
  }
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; revision.current++; controller.current?.abort(); }; }, []);
  useEffect(() => { if (active && !loaded) void refresh().catch(error); }, [active, loaded]);
  useEffect(() => { if (!active) controller.current?.abort(); }, [active]);
  async function action(task: () => Promise<void>) { setBusy(true); setFailure(""); setMessage(""); try { await task(); } catch (value) { error(value); } finally { if (mounted.current) setBusy(false); } }
  async function openDoc(doc: KnowledgeDocument | null) {
    if (dirty && !await confirm({ title: "放弃未保存的资料修改？", message: "已保存的知识资料会保留。", confirmLabel: "放弃修改", cancelLabel: "继续编辑" })) return;
    await action(async () => selectDoc(doc ? await customerApi.document(doc.id) : null));
  }
  async function saveDoc() { await action(async () => {
    const doc = await customerApi.saveDocument(selectedDoc?.id || null, { title, content, expires_at: expiry ? new Date(`${expiry}T23:59:59`).toISOString() : null, expected_version: selectedDoc?.version || 0 });
    selectDoc(doc); await refresh(); setMessage("资料已保存。检查内容后，点击启用供客服使用。");
  }); }
  async function publish(doc: KnowledgeDocument, kind: "publish" | "withdraw") {
    if (dirty) { setFailure("请先保存当前资料修改，再启用或停用。"); return; }
    if (!await confirm({ title: kind === "publish" ? "启用这份企业知识？" : "停用这份企业知识？", message: kind === "publish" ? "接待设置中选用这份资料的客服可依据其内容生成回复。请核对价格、规则与有效期。" : "停用后不再用于新的回复，历史咨询与引用仍保留。", confirmLabel: kind === "publish" ? "启用" : "停用", cancelLabel: "返回检查" })) return;
    await action(async () => { selectDoc(await customerApi.publish(doc, kind)); await refresh(); setMessage(kind === "publish" ? "资料已启用。请在接待设置中选用。" : "资料已停用。"); });
  }
  async function upload(file: File | undefined) {
    if (!file) return;
    if (dirty && !await confirm({ title: "放弃未保存的资料修改？", message: "导入后将打开新的资料草稿。", confirmLabel: "导入新资料", cancelLabel: "继续编辑" })) return;
    await action(async () => { const result = await importKnowledge(file); selectDoc(result.document); await refresh(); setMessage.failure(result.warnings.length ? `资料已导入，尚未启用。${result.warnings.join("；")}` : "资料已导入，尚未启用。请检查文字后再启用。"); });
  }
  async function generate(item: CustomerInquiry) {
    if (policyDirty) { setFailure("请先保存接待设置，再生成回复。"); return; }
    const abort = new AbortController(); controller.current = abort; setGenerating(true); setFailure(""); setMessage("");
    try { const result = await generateCustomerReply(item, abort.signal, text => { if (mounted.current) setStatus(text); }); if (mounted.current) { selectInquiry(result); await refresh(); setMessage.failure(result.reply?.handoff ? "资料不足或需要人工判断，请接管这条咨询。" : "回复建议已保存，请核对后复制给客户。"); } }
    catch (value) { if (abort.signal.aborted) { if (mounted.current) setMessage("已停止生成，原咨询和已保存回复均保留。"); } else error(value); if (mounted.current) { try { setSelected(await customerApi.inquiry(item.id)); await refresh(); } catch (refreshError) { error(refreshError); } } }
    finally { if (mounted.current) { setGenerating(false); setStatus(""); } controller.current = null; }
  }
  return <section className="cs-workspace" hidden={!active} aria-label={mode === "knowledge" ? "企业知识" : "客户服务"}>
    <header className="cs-heading"><div><p className="eyebrow">{mode === "knowledge" ? "BUSINESS KNOWLEDGE" : "CUSTOMER CARE"}</p><h1>{mode === "knowledge" ? "企业知识" : "客户服务"}</h1><p className="muted">{mode === "knowledge" ? "添加客服回答问题时可参考的企业资料，可查看修改记录和资料来源。" : "依据企业知识准备回复，核对后由你发给客户。"}</p></div><button type="button" disabled={busy || generating} onClick={() => void action(refresh)}>刷新</button></header>
    {failure && <p className="cs-alert cs-error" role="alert">{failure}</p>}{message && <p className="cs-alert" role="status">{message}</p>}{!loaded && <p role="status">正在读取资料…</p>}
    <div hidden={mode !== "customer-service"}><CustomerNativeControls active={active} onAuthError={onAuthError} onNavigate={onNativeNavigate} /></div>
    {mode === "knowledge" ? <div className="cs-knowledge-layout">
      <aside className="cs-panel cs-document-list"><header><h2>知识资料</h2><button type="button" disabled={busy} onClick={() => void openDoc(null)}>新增资料</button></header>
        <label className="cs-import">{busy ? "正在处理…" : "导入文件"}<input type="file" aria-label="导入知识文件" accept=".pdf,.docx,.txt,.md,.csv" disabled={busy} onChange={event => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; void upload(file); }} /></label>
        <p className="cs-hint">PDF、DOCX、TXT、Markdown、CSV；单份不超过 20 MB。扫描件请先转成文字。</p>
        {documents.length === 0 && loaded && <p className="muted">还没有企业知识。新增资料或导入文件开始。</p>}
        <div className="cs-scroll">{documents.map(doc => <button type="button" className={`cs-row${selectedDoc?.id === doc.id ? " selected" : ""}`} key={doc.id} disabled={busy} onClick={() => void openDoc(doc)}><strong>{doc.title}</strong><span>{docState(doc)} · 第 {doc.version} 版</span></button>)}</div>
      </aside>
      <form className="cs-panel cs-editor" onSubmit={event => { event.preventDefault(); void saveDoc(); }}><h2>{selectedDoc ? "编辑知识资料" : "新增知识资料"}</h2>
        <label>资料名称<input aria-label="资料名称" value={title} maxLength={200} disabled={busy} onChange={event => { setTitle(event.target.value); setDirty(true); }} required /></label>
        <label>有效期（可选）<input aria-label="资料有效期" type="date" value={expiry} disabled={busy} onChange={event => { setExpiry(event.target.value); setDirty(true); }} /></label>
        <label>资料正文<textarea aria-label="资料正文" className="cs-document-text" value={content} maxLength={1000000} disabled={busy} onChange={event => { setContent(event.target.value); setDirty(true); }} required placeholder="写清产品信息、价格、服务规则与适用条件。" /></label>
        {selectedDoc && <p className="cs-hint">{docState(selectedDoc)}。{selectedDoc.has_unpublished_changes && selectedDoc.enabled ? "当前回复仍使用此前启用的版本，启用新版后才会更新。" : "保存后需启用，并在接待设置中选用，才会用于回复。"}</p>}
        <footer><button className="primary" disabled={busy || !title.trim() || !content.trim()} type="submit">保存资料</button>{selectedDoc && <><button type="button" disabled={busy || dirty || selectedDoc.expired} onClick={() => void publish(selectedDoc, "publish")}>启用当前版本</button>{Boolean(selectedDoc.enabled) && <button type="button" disabled={busy || dirty} onClick={() => void publish(selectedDoc, "withdraw")}>停用资料</button>}</>}</footer>
      </form>
    </div> : <>
      <div className="cs-connection"><div><strong>手工咨询与回复</strong><p>也可直接粘贴咨询，核对回复后复制给客户。</p></div><button type="button" onClick={onSettings}>本机 AI 设置</button></div>
      <div className="cs-assist-layout">
        <aside className="cs-panel cs-reception"><h2>接待设置</h2>
          <label>客服名称<input value={policy.name} maxLength={100} disabled={busy || generating} onChange={event => { setPolicy({ ...policy, name: event.target.value }); setPolicyDirty(true); }} /></label>
          <label>回复风格<textarea value={policy.instructions} maxLength={3000} disabled={busy || generating} onChange={event => { setPolicy({ ...policy, instructions: event.target.value }); setPolicyDirty(true); }} /></label>
          <fieldset><legend>选用企业知识</legend>{documents.length === 0 && <p className="cs-hint">先到企业知识新增资料并启用。</p>}{documents.map(doc => <label className="cs-check" key={doc.id}><input type="checkbox" checked={policy.document_ids.includes(doc.id)} disabled={busy || generating || (!doc.enabled && !policy.document_ids.includes(doc.id))} onChange={event => { setPolicy({ ...policy, document_ids: event.target.checked ? [...policy.document_ids, doc.id] : policy.document_ids.filter(id => id !== doc.id) }); setPolicyDirty(true); }} /><span>{doc.title}<small>{docState(doc)}</small></span></label>)}</fieldset>
          <button type="button" disabled={busy || generating || !policy.name.trim() || policy.document_ids.length > 20} onClick={() => void action(async () => { setPolicy(await customerApi.savePolicy(policy)); setPolicyDirty(false); setMessage("接待设置已保存。"); })}>保存接待设置</button>
          <p className="cs-hint">最多选用 20 份。未启用、停用或过期资料不会用于新回复。{policyDirty ? "有未保存修改。" : ""}</p>
        </aside>
        <div className="cs-panel cs-consultation"><h2>客户咨询</h2>
          <form onSubmit={event => { event.preventDefault(); void action(async () => { const item = await customerApi.createInquiry(label.trim() || "客户咨询", incoming); selectInquiry(item); setIncoming(""); setLabel(""); await refresh(); }); }}>
            <label>咨询备注<input aria-label="咨询备注" value={label} maxLength={100} placeholder="客户称呼或咨询主题（可选）" disabled={busy || generating} onChange={event => setLabel(event.target.value)} /></label>
            <label>客户的问题<textarea aria-label="客户的问题" value={incoming} maxLength={8000} placeholder="粘贴客户发来的咨询内容…" disabled={busy || generating} onChange={event => setIncoming(event.target.value)} required /></label>
            <button type="submit" className="primary" disabled={busy || generating || !incoming.trim()}>保存咨询</button>
          </form>
          {selected && <div className="cs-current"><h3>{selected.label}</h3><p className="cs-incoming">{selected.incoming}</p>
            <div className="cs-reply-actions"><button type="button" className="primary" disabled={busy || generating || policyDirty || !runtimePresent} onClick={() => void generate(selected)}>{selected.reply ? "重新生成回复" : "生成回复建议"}</button>{generating && <button type="button" onClick={() => controller.current?.abort()}>停止生成</button>}</div>
            {!runtimePresent && <p className="cs-hint">客服 AI 组件尚不可用，请检查安装或更新工作台。</p>}{generating && <p className="cs-hint" role="status">{status || "正在准备回复…"}</p>}
            {selected.reply && <><p className="cs-hint">{selected.reply.handoff ? "建议转交人工处理" : "回复建议已保存 · 尚未发送"}</p>{selected.knowledge_changed && <p className="cs-alert">此回复的知识依据已变化，请重新生成后使用。</p>}
              <label>回复草稿<textarea aria-label="回复草稿" value={replyDraft} disabled={generating} onChange={event => setReplyDraft(event.target.value)} /></label>
              <button type="button" disabled={generating || !replyDraft.trim() || selected.knowledge_changed} onClick={() => void action(async () => { const current = await customerApi.inquiry(selected.id); if (current.knowledge_changed) { setSelected(current); throw new Error("知识依据已变化，请重新生成回复。"); } await navigator.clipboard.writeText(replyDraft); setMessage("回复已复制，请到对应客户会话核对后发送。"); })}>复制回复</button>
              <p className="cs-hint">对草稿的手工修改仅用于此次复制，已保存的 AI 回复保持原样。</p>
              <details className="cs-references" open><summary>知识依据（{selected.reply.references.length} 条）</summary>{selected.reply.references.map((ref, index) => <div key={`${ref.id}-${index}`}><strong>{ref.title} · 第 {ref.version} 版 · 段落 {ref.paragraph}</strong><blockquote>{ref.quote}</blockquote></div>)}</details>
            </>}
          </div>}
        </div>
        <aside className="cs-panel cs-history"><h2>咨询记录</h2><p className="cs-hint">最近 100 条</p>{inquiries.length === 0 && <p className="muted">暂无咨询记录。</p>}<div className="cs-scroll">{inquiries.map(item => <button type="button" className={`cs-row${selected?.id === item.id ? " selected" : ""}`} key={item.id} disabled={busy || generating} onClick={() => void action(async () => selectInquiry(await customerApi.inquiry(item.id)))}><strong>{item.label}</strong><span>{item.incoming}</span><small>{item.reply ? item.reply.handoff ? "需人工处理" : "已保存回复" : "待回复"}</small></button>)}</div></aside>
      </div>
    </>}
  </section>;
}
