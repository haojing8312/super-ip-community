import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, type MediaJob } from "./api";
import MediaDialog from "./MediaDialog";
import { LocalScheduleInput } from "./PublishQueueControls";
import PlatformPublishSettings from "./PlatformPublishSettings";
import { resolvePublishContent, type PublishContentMetadata } from "./publish-content";
import { composeTopics, channelIssues, type ChannelRule } from "./channel-copy";
import { biliOptions, biliTagIssue, splitBiliTags } from "./bilibili-publish-options";

type Choice = { value: string | number; label: string; disabled?: boolean; children?: Choice[] };
type Field = { name: string; label: string; required: boolean; value_type: "list" | "tree" | "text" | "number" | "boolean"; min_length?: number; max_length?: number; pattern?: string; choices?: Choice[] };
type Value = string | number | boolean;
type Account = { id: string; platform: string; nickname: string; group?: string; selectable: boolean };
type Batch = { id: string; version: number; status: string; snapshot_hash: string; title: string; cover_url?: string; publish_at?: string;
  checks: { level: string; message: string }[]; targets: { id: string; platform?: string; option?: Record<string, Value>; platform_name?: string; account_name: string; title: string; body: string; cover_url?: string }[] };
type Prepared = { request_id: string; batch?: Batch; error?: { message: string } };

export default function PublishBulkDialog({ userId, onClose, onChanged, onError, renderOption, onSubmitted }: {
  userId: string; onClose: () => void; onChanged: () => void; onError: (error: unknown) => void;
  onSubmitted?: (batchId: string) => void;
  renderOption: (id: string, field: Field, value: Value | undefined, onChange: (value: Value | undefined) => void) => ReactNode;
}) {
  const [jobs, setJobs] = useState<MediaJob[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [platforms, setPlatforms] = useState<Record<string, string>>({});
  const [selectedJobs, setSelectedJobs] = useState<string[]>([]);
  const [selectedAccounts, setSelectedAccounts] = useState<string[]>([]);
  const [content, setContent] = useState<Record<string, { title: string; body: string; edited?: boolean; titleEdited?: boolean; bodyEdited?: boolean }>>({});
  const [jobCopies,setJobCopies]=useState<Record<string,PublishContentMetadata>>({});
  const [copyReads,setCopyReads]=useState<Record<string,"loading"|"loaded"|"failed">>({});
  const requestedCopies=useRef(new Set<string>());
  const [accountBodies,setAccountBodies]=useState<Record<string,Record<string,string>>>({});
  const [fields, setFields] = useState<Record<string, Field[]>>({});
  const [copyRules,setCopyRules]=useState<Record<string,ChannelRule>>({});
  const [options, setOptions] = useState<Record<string, Record<string, Value>>>({});
  const [groupFilter, setGroupFilter] = useState("");
  const [schedule, setSchedule] = useState("");
  const [prepared, setPrepared] = useState<Prepared[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const stableRequests = useRef<{ fingerprint: string; ids: string[] } | null>(null);
  const inFlight = useRef(false);
  const review = useRef<HTMLElement | null>(null);
  const latestError = useRef(onError);
  latestError.current = onError;
  useEffect(() => {
    let active = true;
    void Promise.all([api<{ items: MediaJob[] }>("/media/jobs"),
      api<{ accounts: Account[]; platforms: { id: string; name: string }[] }>("/publishing/browser/catalog")]).then(([media, catalog]) => {
      if (!active) return;
      setJobs(media.items.filter(job => job.status === "succeeded"));
      setAccounts(catalog.accounts);
      setPlatforms(Object.fromEntries(catalog.platforms.map(platform => [platform.id, platform.name])));
    }).catch(reason => { if (active) { setError(reason instanceof Error ? reason : "读取作品和账号失败"); latestError.current(reason); } })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);
  const selectAccount = async (account: Account) => {
    if (selectedAccounts.includes(account.id)) { setSelectedAccounts(previous => previous.filter(id => id !== account.id)); return; }
    setSelectedAccounts(previous => [...previous, account.id]);
    if (fields[account.id]) return;
    try {
      const result = await api<{ fields: Field[]; copy_rules?:ChannelRule }>(`/publishing/options?platform=${encodeURIComponent(account.platform)}&account_id=${encodeURIComponent(account.id)}${account.id.startsWith("browser:") && ["douyin", "wxSph", "xhs", "kuaishou"].includes(account.platform) ? "&mode=official_page" : ""}`);
      if(result.copy_rules)setCopyRules(previous=>({...previous,[account.id]:result.copy_rules!}));
      setFields(previous => ({ ...previous, [account.id]: result.fields.filter(field => field.name !== "publish_method") }));
    } catch (reason) { setSelectedAccounts(previous => previous.filter(id => id !== account.id)); onError(reason); }
  };
  const selectJob = async (id:string,checked:boolean) => {
    setSelectedJobs(previous=>checked?[...new Set([...previous,id])]:previous.filter(value=>value!==id));
    if(!checked||requestedCopies.current.has(id))return;
    requestedCopies.current.add(id);
    setCopyReads(previous=>({...previous,[id]:"loading"}));
    try {
      const value=await api<{metadata:PublishContentMetadata|null}>(`/publishing/media/${encodeURIComponent(id)}/copy`);
      if(value.metadata){
        const metadata=value.metadata;
        setJobCopies(previous=>({...previous,[id]:metadata}));
        setContent(previous=>({...previous,[id]:{...previous[id],title:previous[id]?.titleEdited?previous[id].title:metadata.title||jobs.find(job=>job.id===id)?.title||"",body:previous[id]?.bodyEdited?previous[id].body:composeTopics(metadata.body||"",metadata.tags||[])}}));
      }
      setCopyReads(previous=>({...previous,[id]:"loaded"}));
    } catch(reason){requestedCopies.current.delete(id);setCopyReads(previous=>({...previous,[id]:"failed"}));onError(reason);}
  };
  const targets = accounts.filter(account => selectedAccounts.includes(account.id));
  const payloads = selectedJobs.map(id => {
    const title=content[id]?.title??jobs.find(job=>job.id===id)?.title??"", body=content[id]?.body??"";
    return {media_job_id:id,title,body,...(schedule&&Number.isFinite(new Date(schedule).getTime())?{publish_at:new Date(schedule).toISOString()}:{}),
      targets:targets.map(account=>{
        const option=options[account.id]||{};
        const resolved=resolvePublishContent({platform:account.platform,title,body,metadata:jobCopies[id],edit:{override:false,title,body,option}});
        if(content[id]?.titleEdited && copyRules[account.id]?.title_field!==false) resolved.title=title;
        if(content[id]?.bodyEdited) {resolved.body=body;if(account.platform==="bilibili"&&!Object.hasOwn(option,"tags"))delete resolved.option.tags;}
        if(Object.hasOwn(accountBodies[account.id]||{},id))resolved.body=accountBodies[account.id][id];
        return {platform:account.platform,account_id:account.id,title:resolved.title,body:resolved.body,option:biliOptions(account.platform,account.id,resolved.option,resolved.body)};
      })};
  });
  const fingerprint = JSON.stringify(payloads);
  const preparedFingerprint = useRef("");
  const hasReady = preparedFingerprint.current === fingerprint && prepared.some(item => item.batch && !item.batch.checks.some(check => check.level === "error"));
  useEffect(()=>{if(hasReady)review.current?.scrollIntoView({block:"start"});},[hasReady,prepared]);
  const issues: string[] = [];
  if(selectedJobs.some(id=>copyReads[id]==="loading"))issues.push("正在读取所选视频的渠道文案，请稍候再准备清单。");
  if (!selectedJobs.length) issues.push("请选择视频，每批最多5条。");
  if (!targets.length || targets.length > 20) issues.push("请选择1至20个账号。");
  if (payloads.some(item => item.targets.some(target=>copyRules[target.account_id]?.title_field!==false&&!target.title.trim()))) issues.push("有标题字段的渠道需要填写发布标题。");
  if (schedule && (!Number.isFinite(new Date(schedule).getTime()) || new Date(schedule).getTime() < Date.now() + 60000 || new Date(schedule).getTime() > Date.now() + 30 * 86400000)) issues.push("定时提交须提前一分钟至30天。");
  if (targets.some(account => !fields[account.id])) issues.push("正在读取平台设置，请稍候。");
  for (const account of targets) for (const [index, payload] of payloads.entries()) {
    const target=payload.targets.find(target=>target.account_id===account.id)!;
    const option=target.option;
    if(copyRules[account.id]) for(const issue of channelIssues({title:target.title,description:target.body,short_title:String(option.short_title||""),tags:copyRules[account.id].tag_mode==="separate"?splitBiliTags(String(option.tags||"")):[]},copyRules[account.id])) issues.push(`视频${index+1} · ${account.nickname}：${issue}`);
    if (account.platform === "bilibili" && account.id.startsWith("browser:") && biliTagIssue(option)) issues.push(`视频${index + 1} · ${account.nickname}：${biliTagIssue(option)}`);
    for (const field of fields[account.id] || []) {
      const value = option[field.name];
      if (field.pattern && typeof value === "string" && value && !new RegExp(field.pattern,"u").test(value)) issues.push(`平台选项${field.label}包含不支持的字符。`);
      if (field.required && (value === undefined || value === "")) issues.push(`视频${index + 1} · ${account.nickname}：请填写${field.label}。`);
      if (typeof value === "string" && value.length && ((field.min_length !== undefined && value.length < field.min_length) || (field.max_length !== undefined && value.length > field.max_length))) issues.push(`视频${index + 1} · ${account.nickname}：${field.label}字数超出范围。`);
    }
  }
  const prepare = async () => {
    if (inFlight.current || issues.length) return;
    inFlight.current = true; setBusy(true); setError("");
    try {
      if (stableRequests.current?.fingerprint !== fingerprint) stableRequests.current = { fingerprint, ids: payloads.map(() => crypto.randomUUID()) };
      const result = await api<{ items: Prepared[] }>("/publishing/batches/prepare-many", {
        method: "POST", body: JSON.stringify({ items: payloads.map((payload, index) => ({ ...payload, request_id: stableRequests.current!.ids[index] })) }), signal: AbortSignal.timeout(660000),
      });
      preparedFingerprint.current = fingerprint; setPrepared(result.items); onChanged();
    } catch (reason) { setError(reason instanceof Error ? reason : "批量准备失败，请重试"); onError(reason); }
    finally { inFlight.current = false; setBusy(false); }
  };
  const confirm = async () => {
    if (inFlight.current || !hasReady) return;
    inFlight.current = true; setBusy(true); setError("");
    try {
      const ready = prepared.flatMap(item => item.batch && !item.batch.checks.some(check => check.level === "error") ? [item.batch] : []);
      const result = await api<{ items: { batch?: Batch; error?: { message: string } }[] }>("/publishing/batches/confirm-many", {
        method: "POST", body: JSON.stringify({ items: ready.map(batch => ({ batch_id: batch.id, expected_version: batch.version, snapshot_hash: batch.snapshot_hash, confirm: true })) }), signal: AbortSignal.timeout(180000),
      });
      onChanged();
      const failures = result.items.flatMap(item => item.error ? [item.error.message] : []);
      if (failures.length) setError(`部分任务未提交：${failures.join("；")}。已确认任务请到发布记录查看。`);
      else { onClose(); onSubmitted?.(result.items.find(item => item.batch)?.batch?.id || ready[0]?.id || ""); }
    } catch (reason) { setError(reason instanceof Error ? reason : "确认结果待核对，请查看发布记录"); onError(reason); }
    finally { inFlight.current = false; setBusy(false); }
  };
  const ready = prepared.flatMap(item => item.batch && !item.batch.checks.some(check => check.level === "error") ? [item.batch] : []);
  return <MediaDialog title="批量发布视频" onClose={() => { if (!busy) onClose(); }}>
    <div className="publish-bulk publish-fields">
      <p className="publish-muted">选择最近100条生成记录中已完成的视频。每批最多5条、每条最多20个账号；封面默认从各自的视频提取。准备后先核对逐条内容，再确认提交。</p>
      {loading ? <p role="status">正在读取作品和账号…</p> : <>
        <div className="publish-bulk-jobs">{jobs.map(job => <label key={job.id}><span><input type="checkbox" checked={selectedJobs.includes(job.id)} disabled={busy || (!selectedJobs.includes(job.id) && selectedJobs.length >= 5)} onChange={event => void selectJob(job.id,event.target.checked)} />{job.title || "未命名视频"}</span></label>)}</div>
        {!jobs.length && <p>当前没有已完成的视频，请先制作视频。</p>}
        <label>账号分组<select aria-label="账号分组" value={groupFilter} onChange={event => setGroupFilter(event.target.value)}><option value="">全部分组</option>{[...new Set(accounts.map(account => account.group || "未分组"))].map(group => <option key={group} value={group}>{group}</option>)}</select></label>
        <div className="publish-bulk-accounts">{accounts.filter(account => !groupFilter || (account.group || "未分组") === groupFilter).map(account => <label key={account.id}><span><input type="checkbox" disabled={busy || !account.selectable || (!selectedAccounts.includes(account.id) && selectedAccounts.length >= 20)} checked={selectedAccounts.includes(account.id)} onChange={() => void selectAccount(account)} />{platforms[account.platform] || account.platform} · {account.nickname}</span></label>)}</div>
        {selectedJobs.map(id => <fieldset key={id} disabled={busy}><legend>{jobs.find(job => job.id === id)?.title || "视频内容"}</legend><p className="publish-muted" role="status" style={{minHeight:"1.5em"}}>{copyReads[id]==="loading"?"正在读取已有渠道文案…":copyReads[id]==="failed"?<>已有渠道文案暂未读取，当前手动填写保留。 <button type="button" className="text-button" onClick={()=>void selectJob(id,true)}>重新读取文案</button></>:jobCopies[id]?"已带入各渠道文案；修改统一标题或正文只覆盖对应字段。":"可直接填写本视频的发布文案。"}</p><label>标题<input value={content[id]?.title ?? jobs.find(job => job.id === id)?.title ?? ""} maxLength={500} onChange={event => setContent(previous => ({ ...previous, [id]: { title: event.target.value, body: previous[id]?.body || "", edited: true, titleEdited: true, bodyEdited: previous[id]?.bodyEdited } }))} /></label><label>正文<textarea aria-label="正文" rows={3} maxLength={20000} value={content[id]?.body || ""} onChange={event => {setAccountBodies(previous=>Object.fromEntries(Object.entries(previous).map(([account,bodies])=>{const next={...bodies};delete next[id];return [account,next];})));setContent(previous => ({ ...previous, [id]: { title: previous[id]?.title ?? jobs.find(job => job.id === id)?.title ?? "", body: event.target.value, edited: true, bodyEdited: true, titleEdited:previous[id]?.titleEdited } }));}} /></label></fieldset>)}
        {targets.filter(account => fields[account.id]?.length).map(account => <fieldset key={account.id} disabled={busy || selectedJobs.some(id=>copyReads[id]==="loading")}><legend>{account.nickname}的发布设置（用于本批视频）</legend>{account.id.startsWith("browser:") ? <PlatformPublishSettings platform={account.platform} onApplyTags={tags => setAccountBodies(previous=>({...previous,[account.id]:{...previous[account.id],...Object.fromEntries(payloads.map(payload=>[payload.media_job_id,composeTopics(payload.targets.find(target=>target.account_id===account.id)!.body,tags)]))}}))} userId={userId} accountId={account.id} fields={fields[account.id]} option={options[account.id] || {}} bodies={payloads.map(payload=>payload.targets.find(target=>target.account_id===account.id)!.body)} automaticOptions={payloads.map(payload=>payload.targets.find(target=>target.account_id===account.id)!.option)} onChange={option => setOptions(previous => ({ ...previous, [account.id]: option }))} renderOption={renderOption} /> : (fields[account.id] || []).map(field => <label key={field.name}>{field.label}{field.required && " · 必填"}{renderOption(`bulk-${account.id}-${field.name}`, field, options[account.id]?.[field.name], value => setOptions(previous => {
          const next = { ...(previous[account.id] || {}) }; if (value === undefined) delete next[field.name]; else next[field.name] = value; return { ...previous, [account.id]: next };
        }))}</label>)}</fieldset>)}
        <LocalScheduleInput value={schedule} onChange={setSchedule} />
        {!!issues.length && <ul className="publish-local-issues">{issues.map(issue => <li key={issue}>{issue}</li>)}</ul>}
        <button type="button" className="secondary" disabled={busy || !!issues.length} onClick={() => void prepare()}>{busy ? "正在处理…" : "准备并核对批量清单"}</button>
        {hasReady && <section ref={review} className="publish-bulk-review-heading" aria-label="本批最终发布清单"><h3>核对最终发布内容</h3><p>已准备{ready.length}条视频、{ready.reduce((sum,item)=>sum+item.targets.length,0)}个账号任务，请逐条核对后确认。</p></section>}
        {preparedFingerprint.current === fingerprint && prepared.map(item => <article className="publish-bulk-review" key={item.request_id}>
          {item.error ? <p role="alert">{item.error.message}</p> : item.batch && <><h3>{item.batch.title}</h3>{item.batch.publish_at && <p>定时提交：{new Date(item.batch.publish_at).toLocaleString("zh-CN")}</p>}{item.batch.targets.map(target => <div key={target.id}>{target.cover_url && <img src={target.cover_url} alt="此账号发布封面" />}<strong>{target.platform_name} · {target.account_name}</strong><p>{target.title}</p><p>{target.body || "（正文为空）"}</p>{target.platform!=="bilibili"&&<p className="publish-bili-confirm">版权：请核对素材授权与原创归属 · AI声明：{({ai:"含 AI 生成合成内容",none:"不含需声明的 AI 内容",manual:"在官方页面核对"} as Record<string,string>)[String(target.option?.creation_statement)]||"请核对本次作品"}</p>}{target.platform === "bilibili" && <p className="publish-bili-confirm">版权：{String(target.option?.copyright) === "1" ? "自制" : String(target.option?.copyright) === "2" ? "转载" : "尚未选择"} · 创作声明：{String(target.option?.creation_statement || "尚未选择")}</p>}</div>)}{item.batch.checks.map((check, index) => <p key={index} role={check.level === "error" ? "alert" : "status"}>{check.message}</p>)}</>}
        </article>)}
        {hasReady && <button type="button" className="primary" disabled={busy} onClick={() => void confirm()}>确认提交清单中的{ready.length}条视频、{ready.reduce((sum, batch) => sum + batch.targets.length, 0)}个账号任务</button>}
      </>}
      {error && <p className="alert error" role="alert">{error}</p>}
    </div>
  </MediaDialog>;
}
