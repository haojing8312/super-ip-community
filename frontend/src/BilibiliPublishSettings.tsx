import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { api } from "./api";
import { biliChoice, biliOptions, commonBiliFields, mergeBiliPreferences, splitBiliTags, type BiliField, type BiliOptions, type BiliValue } from "./bilibili-publish-options";
import "./bilibili-publish.css";

type Preferences = { option: BiliOptions; invalid_fields: string[]; saved: boolean };

export default function BilibiliPublishSettings({ accountId, userId, fields, option, bodies, automaticOptions, onChange, renderOption }: {
  accountId: string; userId: string; fields: BiliField[]; option: BiliOptions; bodies: string[];
  automaticOptions?: BiliOptions[];
  onChange: (value: BiliOptions) => void;
  renderOption: (id: string, field: BiliField, value: BiliValue | undefined, onChange: (value: BiliValue | undefined) => void) => ReactNode;
}) {
  const fieldPrefix = useId();
  const latest = useRef({ option, fields, onChange }); latest.current = { option, fields, onChange };
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState<boolean>();
  const [readVersion, setReadVersion] = useState(0);
  const endpoint = `/publishing/preferences/${encodeURIComponent(accountId)}`;
  const scope = `${userId}\0${accountId}`;
  const scopeRef = useRef(scope); scopeRef.current = scope;
  useEffect(() => {
    let active = true;
    setPrefs(null); setError(""); setMessage(""); setBusy(false); setExpanded(undefined);
    void api<Preferences>(endpoint).then(value => {
      if (!active) return;
      setPrefs(value);
      const current = latest.current;
      const next = mergeBiliPreferences(current.option, value.option, current.fields);
      if (JSON.stringify(next) !== JSON.stringify(current.option)) current.onChange(next);
      if (value.invalid_fields.length) setMessage("部分常用设置已失效，请展开后重新选择并保存。");
      else if (value.saved) setMessage("已带入此账号常用设置，版权和创作声明请核对本次视频。");
    }).catch(reason => { if (active) setError(`常用设置未读取：${reason instanceof Error ? reason.message : "请重试"}。当前填写仍可使用。`); });
    return () => { active = false; };
  }, [endpoint, scope, readVersion]);
  const common = fields.filter(field => commonBiliFields.includes(field.name));
  const complete = common.every(field => !field.required || !!biliChoice(field.choices, option[field.name]));
  const update = (name: string, value: BiliValue | undefined) => {
    const next = { ...latest.current.option };
    if (value === undefined && name === "tags") delete next[name]; else next[name] = value ?? "";
    latest.current.onChange(next);
  };
  const fieldInput = (field: BiliField, value = option[field.name]) => <label key={field.name}>{field.label}{field.required && <em>必填</em>}{renderOption(`${fieldPrefix}-bili-${encodeURIComponent(accountId)}-${field.name}`, field, value, next => update(field.name, next))}</label>;
  const persist = async (forget: boolean) => {
    if (busy) return;
    setBusy(true); setError(""); const requestScope = scope;
    try {
      const saved = Object.fromEntries(common.filter(field => option[field.name] !== undefined).map(field => [field.name, option[field.name]]));
      const value = await api<Preferences>(endpoint, { method: forget ? "DELETE" : "PUT", ...(!forget && { body: JSON.stringify({ option: saved }) }) });
      if (scopeRef.current !== requestScope) return;
      setPrefs(value); setMessage(forget ? "已忘记此账号常用设置，当前视频的填写保留。" : "已记住此账号的分区、内容分类和视频类型。创作声明仍需逐条核对。");
      if (!forget) setExpanded(false);
    } catch (reason) { if (scopeRef.current === requestScope) setError(reason instanceof Error ? reason.message : "保存失败，请重试"); }
    finally { if (scopeRef.current === requestScope) setBusy(false); }
  };
  const previews = (bodies.length ? bodies : [""]).map((body,index) => !Object.hasOwn(option,"tags") && automaticOptions?.[index] ? automaticOptions[index] : biliOptions("bilibili", accountId, option, body));
  return <section className="bili-publish-settings" aria-label="B站发布设置">
    <details className="publish-more" open={expanded ?? !complete}>
      <summary onClick={event => { event.preventDefault(); setExpanded(!(expanded ?? !complete)); }}>常用设置 · {common.filter(field => field.name !== "copyright").map(field => biliChoice(field.choices, option[field.name]) || `请选择${field.label}`).join(" / ")}</summary>
      <div className="publish-option-fields">{common.filter(field => field.name !== "copyright").map(field => fieldInput(field))}</div>
    </details>
    <div className="publish-option-fields bili-confirm-fields">{fields.filter(field => ["copyright", "creation_statement"].includes(field.name)).map(field => fieldInput(field))}</div>
    <p className="publish-muted">{bodies.length > 1 ? "本批视频共用版权和 AI 生成合成声明，请逐条核对；需要不同声明时请分别发布。声明不作为常用设置保存。" : "请核对本次视频的版权和 AI 生成合成声明；声明按视频确认，不作为常用设置保存。"}</p>
    {String(option.copyright) === "2" && fields.filter(field => field.name === "source").map(field => fieldInput(field))}
    <div className="bili-preference-actions"><button type="button" className="text-button" disabled={busy || !complete} onClick={() => void persist(false)}>{busy ? "正在处理…" : "记住为此账号常用设置"}</button>{prefs?.saved && <button type="button" className="text-button" disabled={busy} onClick={() => void persist(true)}>忘记常用设置</button>}</div>
    {message && <p className="publish-muted" role="status">{message}</p>}
    {error && <p className="publish-field-error" role="alert">{error} <button type="button" className="text-button" onClick={() => setReadVersion(value => value + 1)}>重新读取常用设置</button></p>}
    <details className="publish-more bili-tags"><summary>投稿标签 · {Object.hasOwn(option, "tags") ? "手动填写" : "从本视频文案自动带入"} · {previews.length === 1 ? `${splitBiliTags(String(previews[0].tags || "")).length}/10个` : `${previews.length}条视频`}</summary>
      {!Object.hasOwn(option, "tags") && previews.map((value, index) => <p key={index} className="publish-muted">{previews.length > 1 && `视频${index + 1}：`}{String(value.tags || "正文没有 #话题，请手动填写标签。")}</p>)}
      {fields.filter(field => field.name === "tags").map(field => fieldInput(previews.length > 1 && !Object.hasOwn(option, "tags") ? { ...field, label: "统一填写标签（可选，覆盖本批视频）", required: false } : field, option.tags ?? (previews.length === 1 ? previews[0].tags : "")))}
      <p className="publish-muted">1至10个。支持 #话题，保留话题内的空格；手动填写后应用于当前所选视频。</p>
      {Object.hasOwn(option, "tags") && <button type="button" className="text-button" onClick={() => update("tags", undefined)}>恢复从本视频文案带入</button>}
    </details>
    {fields.filter(field => ![...commonBiliFields, "creation_statement", "source", "tags"].includes(field.name)).map(field => fieldInput(field))}
  </section>;
}
