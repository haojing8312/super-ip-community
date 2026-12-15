import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError } from "./api";
import MediaDialog from "./MediaDialog";
import { LocalScheduleInput } from "./PublishQueueControls";
import { useLocalDraft } from "./localDraft";
import PlatformPublishSettings from "./PlatformPublishSettings";
import { composeTopics, channelIssues, type ChannelRule } from "./channel-copy";
import { biliOptions, biliTagIssue, splitBiliTags } from "./bilibili-publish-options";

type Value = string | number | boolean;
type Choice = { value: string | number; label: string; disabled?: boolean; children?: Choice[] };
type Field = { name: string; label: string; required: boolean; value_type: "list" | "tree" | "text" | "number" | "boolean"; min_length?: number; max_length?: number; pattern?: string; choices?: Choice[] };
type Target = { id: string; platform: string; platform_name?: string; account_id: string; account_name: string; title: string; body: string; option: Record<string, Value> };
type Batch = { id: string; status: string; version: number; snapshot_hash: string; publish_at?: string; targets: Target[]; checks: { level: string; message: string }[] };
type Form = { targets: Target[]; schedule: string; expected_version: number; snapshot_hash: string };
function isForm(value: unknown): value is Form {
  const form = value as Partial<Form> | null;
  return !!form && typeof form.schedule === "string" && typeof form.expected_version === "number" && typeof form.snapshot_hash === "string"
    && Array.isArray(form.targets) && form.targets.every(target => typeof target.id === "string" && typeof target.title === "string" && typeof target.body === "string" && !!target.option && typeof target.option === "object");
}

function localTime(value?: string) {
  if (!value) return "";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "";
  date.setMinutes(date.getMinutes() - date.getTimezoneOffset());
  return date.toISOString().slice(0, 16);
}

export default function PublishDraftEditor({ userId, batch, onClose, onSaved, onError, renderOption }: {
  userId: string; batch: Batch; onClose: () => void; onSaved: (value: Batch) => void; onError: (error: unknown) => void;
  renderOption: (id: string, field: Field, value: Value | undefined, onChange: (value: Value | undefined) => void) => ReactNode;
}) {
  const form = useLocalDraft<Form>({userId,kind:`publish-record-edit-${batch.id}`,
    initialValue:()=>({targets:batch.targets.map(target=>({...target,option:{...target.option}})),schedule:localTime(batch.publish_at),expected_version:batch.version,snapshot_hash:batch.snapshot_hash}),validate:isForm});
  const {targets,schedule,expected_version,snapshot_hash}=form.value;
  const setSchedule=(value:string)=>form.update(previous=>({...previous,schedule:value}));
  const [fields, setFields] = useState<Record<string, Field[]>>({});
  const [copyRules,setCopyRules]=useState<Record<string,ChannelRule>>({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [checks, setChecks] = useState<Batch["checks"]>([]);
  const [currentSaved, setCurrentSaved] = useState<Batch | null>(null);
  const inFlight = useRef(false);
  const latestError = useRef(onError);
  latestError.current = onError;
  useEffect(() => {
    let active = true;
    void Promise.all(batch.targets.map(async target => {
      const value = await api<{ fields: Field[]; copy_rules?:ChannelRule }>(`/publishing/options?platform=${encodeURIComponent(target.platform)}&account_id=${encodeURIComponent(target.account_id)}${target.account_id.startsWith("browser:") && ["douyin", "wxSph", "xhs", "kuaishou"].includes(target.platform) ? "&mode=official_page" : ""}`);
      if(value.copy_rules)setCopyRules(previous=>({...previous,[target.id]:value.copy_rules!}));
      return [target.id, value.fields.filter(field => field.name !== "publish_method")] as const;
    })).then(values => { if (active) setFields(Object.fromEntries(values)); })
      .catch(reason => { if (active) { setError(reason instanceof Error ? reason : "无法读取平台设置，请关闭后重新打开"); latestError.current(reason); } })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [batch.id]);
  const update = (id: string, change: Partial<Target>) => form.update(previous => ({...previous,targets:previous.targets.map(target => target.id === id ? { ...target, ...change } : target)}));
  const issues: string[] = [];
  if (schedule && (!Number.isFinite(new Date(schedule).getTime()) || new Date(schedule).getTime() < Date.now() + 60000 || new Date(schedule).getTime() > Date.now() + 30 * 86400000)) issues.push("请选择未来一分钟至30天内的时间，或改为立即提交。");
  for (const target of targets) {
    if (!fields[target.id]) { issues.push(`${target.account_name}的发布设置尚未读取完成。`); continue; }
    if (!["wxSph", "wechat_channels"].includes(target.platform) && !target.title.trim()) issues.push(`${target.account_name}的标题不能为空。`);
    const option = biliOptions(target.platform, target.account_id, target.option, target.body);
    if(copyRules[target.id]) for(const issue of channelIssues({title:target.title,description:target.body,short_title:String(option.short_title||""),tags:copyRules[target.id].tag_mode==="separate"?splitBiliTags(String(option.tags||"")):[]},copyRules[target.id])) issues.push(`${target.account_name}：${issue}`);
    if (target.platform === "bilibili" && target.account_id.startsWith("browser:") && biliTagIssue(option)) issues.push(`${target.account_name}：${biliTagIssue(option)}`);
    for (const field of fields[target.id]) {
      const value = option[field.name];
      if (field.pattern && typeof value === "string" && value && !new RegExp(field.pattern,"u").test(value)) issues.push(`平台选项${field.label}包含不支持的字符。`);
      if (field.required && (value === undefined || value === "")) issues.push(`${target.account_name}：请填写${field.label}。`);
      if (field.value_type === "text" && typeof value === "string" && value.length) {
        if (field.max_length !== undefined && value.length > field.max_length) issues.push(`${target.account_name}：${field.label}最多${field.max_length}字，当前${value.length}字。`);
        if (field.min_length !== undefined && value.length < field.min_length) issues.push(`${target.account_name}：${field.label}至少${field.min_length}字，当前${value.length}字。`);
      }
    }
  }
  const save = async () => {
    if (inFlight.current || loading || issues.length) return;
    inFlight.current = true; setBusy(true); setError("");
    try {
      const value = await api<{ batch: Batch }>(`/publishing/batches/${encodeURIComponent(batch.id)}`, {
        method: "PATCH", body: JSON.stringify({ expected_version,snapshot_hash, publish_at: schedule ? new Date(schedule).toISOString() : null,
          targets: targets.map(target => ({ id: target.id, title: target.title, body: target.body, option: biliOptions(target.platform, target.account_id, target.option, target.body) })) }), signal: AbortSignal.timeout(180000),
      });
      form.update(previous=>({...previous,expected_version:value.batch.version,snapshot_hash:value.batch.snapshot_hash}));
      setChecks(value.batch.checks);
      onSaved(value.batch);
      if (!value.batch.checks.some(check => check.level === "error")) { form.discard("发布修改已保存。"); onClose(); }
    } catch (reason) {
      setError(reason instanceof Error ? reason : "保存未完成，你的输入仍保留");
      if (reason instanceof ApiError && reason.code === "version_conflict") {
        try { const fresh=await api<{batch:Batch}>(`/publishing/batches/${encodeURIComponent(batch.id)}`); setCurrentSaved(fresh.batch); } catch { /* Preserve current input on read failure. */ }
      }
      onError(reason);
    }
    finally { inFlight.current = false; setBusy(false); }
  };
  return <MediaDialog title="修改发布内容" onClose={() => { if (!busy) onClose(); }}><div className="publish-bulk publish-fields">
    <p className="publish-muted">修改这份尚未提交的草稿。保存后重新核对，确认提交才会开始上传；视频和所选封面保留。</p>
    {loading && <p role="status">正在读取平台设置…</p>}
    {targets.map(target => <fieldset key={target.id} disabled={busy}><legend>{target.platform_name || target.platform} · {target.account_name}</legend>
      {!["wxSph", "wechat_channels"].includes(target.platform) && <label>标题<input maxLength={500} value={target.title} onChange={event => update(target.id, { title: event.target.value })} /></label>}
      <label>正文<textarea aria-label="正文" rows={4} maxLength={20000} value={target.body} onChange={event => update(target.id, { body: event.target.value })} /></label>
      {target.account_id.startsWith("browser:") && fields[target.id] ? <PlatformPublishSettings platform={target.platform} onApplyTags={tags => update(target.id,{body:composeTopics(target.body,tags)})} userId={userId} accountId={target.account_id} fields={fields[target.id]} option={target.option} bodies={[target.body]} onChange={option => update(target.id, { option })} renderOption={renderOption} /> : (fields[target.id] || []).map(field => <label key={field.name}>{field.label}{field.required && " · 必填"}{renderOption(`draft-edit-${target.id}-${field.name}`, field, target.option[field.name], value => {
        const option = { ...target.option }; if (value === undefined) delete option[field.name]; else option[field.name] = value; update(target.id, { option });
      })}</label>)}
    </fieldset>)}
    <fieldset disabled={busy}><LocalScheduleInput value={schedule} onChange={setSchedule} /></fieldset>
    {form.status.state !== "empty" && <p className="publish-muted" role="status">{form.status.message}</p>}
    {currentSaved && <div className="publish-bulk-review"><p>这份草稿已有新的保存内容。当前输入已保留，请核对后再决定是否用当前输入替换。</p><details><summary>查看当前保存内容</summary>{currentSaved.targets.map(target=><div key={target.id}><strong>{target.account_name}</strong><p>{target.title}</p><p>{target.body}</p></div>)}</details>
      <button type="button" className="secondary" disabled={currentSaved.status !== "draft" || busy} onClick={()=>{form.update(previous=>({...previous,expected_version:currentSaved.version,snapshot_hash:currentSaved.snapshot_hash}));setCurrentSaved(null);setError("");}}>保留当前输入，使用最新版本重新检查</button></div>}
    {!!issues.length && <ul className="publish-local-issues">{issues.map(issue => <li key={issue}>{issue}</li>)}</ul>}
    {checks.map((check,index) => <p key={index} role={check.level === "error" ? "alert" : "status"}>{check.message}</p>)}
    {error && <p className="alert error" role="alert">{error}</p>}
    <button type="button" className="primary" disabled={busy || loading || !!issues.length} onClick={() => void save()}>{busy ? "正在保存并检查…" : "保存并重新检查"}</button>
  </div></MediaDialog>;
}
