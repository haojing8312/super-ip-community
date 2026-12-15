import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { workflowAutomationApi, type AutomationResumePlan } from "./workflow-automation-api";
import { workflowExecutionApi, type WorkflowExecution } from "./workflow-execution-api";
import "./workflow-automation.css";
import { useTemplateLibrary } from './useTemplateLibrary';
import TemplateBrowser from './TemplateBrowser';
import { ProductionModal } from './production/common';

// Remember the submitted version across panel remounts and reloads in this tab.
const pendingVersions = new Map<string, number>();
function pendingVersion(id: string): number | null {
  const cached = pendingVersions.get(id);
  if (cached !== undefined) return cached;
  try {
    const stored = sessionStorage.getItem(`workflow:resume:${id}`);
    return stored !== null && /^\d+$/.test(stored) ? Number(stored) : null;
  } catch { return null; }
}
function rememberVersion(id: string, version: number | null) {
  if (version === null) pendingVersions.delete(id);
  else pendingVersions.set(id, version);
  try {
    if (version === null) sessionStorage.removeItem(`workflow:resume:${id}`);
    else sessionStorage.setItem(`workflow:resume:${id}`, String(version));
  } catch { /* The in-memory guard still covers this window. */ }
}

export default function WorkflowAutomationResume({ execution, onResumed, onClose, onAuthError, active = true }: { execution: WorkflowExecution; onResumed: (execution: WorkflowExecution) => void; onClose: () => void; onAuthError?: (error: unknown) => void; active?: boolean }) {
  const [plan, setPlan] = useState<AutomationResumePlan | null>(null), [error, setError] = useScopedError();
  const [busy, setBusy] = useState(false), [reload, setReload] = useState(0);
  const [uncertain, setUncertain] = useState(() => pendingVersion(execution.id));
  const [templateOpen,setTemplateOpen]=useState(false),[replacement,setReplacement]=useState('');
  const library=useTemplateLibrary(`resume:${execution.id}`,active&&templateOpen,onAuthError||(()=>{}));
  const alive = useRef(true), locked = useRef(false), currentActive = useRef(active);
  currentActive.current = active;
  const previousActive = useRef(active), epoch = useRef(0);
  if (previousActive.current !== active) { if (!active) epoch.current++; previousActive.current = active; }
  const confirm = useConfirmDialog(active);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const controller = new AbortController(); setPlan(null); setError(""); setReplacement('');
    void workflowAutomationApi.resumePlan(execution.id, controller.signal).then(value => {
      if (!controller.signal.aborted) setPlan(value);
    }).catch(reason => {
      if (!controller.signal.aborted) {
        setError("暂时无法读取剩余制作步骤，请重试。");
        if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError?.(reason);
      }
    });
    return () => controller.abort();
  }, [execution.id, reload]);
  useEffect(() => {
    if (active && uncertain !== null && execution.version > uncertain) {
      if (pendingVersion(execution.id) === uncertain) rememberVersion(execution.id, null);
      setUncertain(null);
      onResumed(execution);
    }
  }, [active, execution, uncertain, onResumed]);

  async function readOriginal(version: number) {
    const readEpoch = epoch.current;
    try {
      const { execution: result } = await workflowExecutionApi.run(execution.id);
      if (!alive.current || !currentActive.current || epoch.current !== readEpoch) return;
      if (result.id === execution.id && result.version > version) {
        if (pendingVersion(execution.id) === version) rememberVersion(execution.id, null);
        setUncertain(null);
        onResumed(result);
      }
    } catch { if (alive.current) setError("暂时无法读取原任务，请稍后重试。"); }
  }
  async function resume(event: FormEvent) {
    event.preventDefault();
    if (locked.current || !plan || !currentActive.current) return;
    const pending = pendingVersion(execution.id);
    if (pending !== null) { setUncertain(pending); return; }
    locked.current = true; setBusy(true); setError("");
    const currentEpoch = epoch.current;
    const isCurrent = () => alive.current && currentActive.current && epoch.current === currentEpoch;
    try {
      let input: Parameters<typeof workflowAutomationApi.resume>[1];
      if (plan.needs_confirmation?.recover_original) {
        input = { expected_version: plan.version, recover_original: true };
      } else {
        if (!Array.isArray(plan.reused_steps) || !Array.isArray(plan.remaining_steps)) throw new Error("剩余步骤暂时无法读取，请重试。");
        const config = plan.configuration;
        const publishes = config.publishing.mode !== "generate_only";
        if (publishes && (plan.requires_authorization || plan.needs_confirmation?.publication)) {
          const accepted = await confirm({ title: "继续制作并发布？", message: "将采用当前选用的内容，完成剩余制作，并按原账号、版本与时间提交发布。",
            summary: [{ label: "当前稿件", value: plan.creation.title || "本次稿件" }, { label: "剩余步骤", value: plan.remaining_steps.map(step => step.label).join("、") }],
            confirmLabel: "继续制作并发布", cancelLabel: "返回修改" });
          if (!accepted || !isCurrent()) return;
        }
        const expiry = Math.max(Date.now() + 24 * 3600000, config.publishing.scheduled_at ? Date.parse(config.publishing.scheduled_at) + 24 * 3600000 : 0);
        input = { expected_version: plan.version, expected_workspace_version: plan.workspace_version, expected_creation_version: plan.creation.version,
          ...(replacement ? { editing: { ...config.editing,effect_ids:[replacement],primary_effect_id:replacement } } : {}),
          fee_policy: "automatic", authorization: { ...config.authorization, adopt_generated: true, expires_at: new Date(expiry).toISOString(), publish_scope: publishes } };
      }
      if (!isCurrent()) return;
      const writes = !("recover_original" in input);
      const version = input.expected_version;
      if (writes) {
        const other = pendingVersion(execution.id);
        if (other !== null) { setUncertain(other); return; }
        rememberVersion(execution.id, version);
      }
      try {
        const { execution: result } = await workflowAutomationApi.resume(execution.id, input);
        if (result?.id !== execution.id || (writes && !(result.version > version))) {
          throw new ApiError(502, "invalid_response", "提交结果暂时无法确认。");
        }
        if (writes && pendingVersion(execution.id) === version) rememberVersion(execution.id, null);
        if (isCurrent()) onResumed(result);
      } catch (reason) {
        if (!writes) throw reason;
        if (reason instanceof ApiError && reason.status >= 400 && reason.status < 500 && reason.status !== 408) {
          if (pendingVersion(execution.id) === version) rememberVersion(execution.id, null);
          throw reason;
        }
        if (alive.current) setUncertain(version);
        if (isCurrent()) await readOriginal(version);
      }
    } catch (reason) {
      if (alive.current) { setError(reason instanceof Error ? reason : "暂时无法继续，请重试。"); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError?.(reason); }
    } finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  return <section className="wa-panel we-resume" aria-label="继续自动制作">
    <div className="we-heading"><h3>{plan?.needs_confirmation?.recover_original ? "原任务处理情况" : "继续制作"}</h3><button type="button" className="text-button" disabled={busy} onClick={onClose}>关闭</button></div>
    {uncertain !== null ? <p role="status">{error || "上次提交结果待确认，请先读取原任务。"}<button type="button" className="text-button" disabled={busy} onClick={() => void readOriginal(uncertain)}>读取原任务</button></p> :
      error && <p className="wa-error" role="alert">{error}<button type="button" className="text-button" disabled={busy} onClick={() => setReload(value => value + 1)}>重新读取</button></p>}
    {!plan && !error && <p role="status">正在读取当前制作进度…</p>}
    {plan && <form onSubmit={event => void resume(event)}><fieldset disabled={busy} style={{ border: 0, padding: 0, margin: 0 }}>
      {plan.needs_confirmation?.recover_original ? <p className="wa-muted">继续查询原提交的进度和结果，不会发起新的生成。</p> : <>
        <dl className="task-facts"><div><dt>继续使用</dt><dd>{plan.reused_steps?.filter(step=>!replacement||!['edit','cover'].includes(step.kind)).map(step => step.label).join("、") || "当前稿件与制作配置"}</dd></div><div><dt>剩余步骤</dt><dd>{replacement?'重新剪辑并完成标题封面':plan.remaining_steps?.map(step => step.label).join("、") || "正在读取"}</dd></div></dl>
        {plan.editing_context&&<div><p>本次剪辑模板：{library.items?.find(item=>item.id===(replacement||plan.configuration.editing.primary_effect_id))?.name||plan.editing_context.current_template}</p>
          {plan.editing_context.aspect_message && <p role="status">{plan.editing_context.aspect_message}</p>}
          {plan.editing_context.can_replace&&<button type="button" className="secondary" onClick={()=>setTemplateOpen(true)}>更换本次剪辑模板</button>}
          {replacement&&<p role="status">将使用新模板另存剪辑版本；已有配音、人物视频和旧版本保留。</p>}</div>}
        {plan.configuration.execution === "cloud" && <p className="wa-muted">继续后自动完成剩余步骤，使用你配置的服务账号。</p>}
      </>}
      <button type="submit" className="primary" disabled={busy || uncertain !== null || !plan.reused_steps || !plan.remaining_steps}>{busy ? "正在继续…" : plan.needs_confirmation?.recover_original ? "查询原任务" : "继续制作"}</button>
    </fieldset></form>}
    {templateOpen&&plan&&<ProductionModal title="更换本次剪辑模板" wide onClose={()=>setTemplateOpen(false)}>
      {Boolean(library.readError)&&<p role="alert">模板目录暂时无法读取，请重试。</p>}
      <TemplateBrowser aspectLabel="原任务比例" items={library.items||[]} selected={[replacement||plan.configuration.editing.primary_effect_id]}
        onChoose={id=>{setReplacement(id===plan.configuration.editing.primary_effect_id?'':id);setTemplateOpen(false);}}
        hasSource mode={plan.editing_context?.presenter_mode} duration={plan.editing_context?.source.duration}
        requiredAspect={plan.editing_context?.aspect||(plan.editing_context?.source.width&&plan.editing_context.source.height?(plan.editing_context.source.width>plan.editing_context.source.height?'landscape':'portrait'):undefined)}
        storageKey={`resume:${execution.id}`} active={active} selectionMode="single" updateState={library}
        onSync={()=>{void library.check();}}/>
    </ProductionModal>}
  </section>;
}
