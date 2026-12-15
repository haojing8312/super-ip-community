import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import type { TaskTarget } from "./task-records";
import { formatTaskTime, formatTaskDuration } from "./task-history-api";
import TaskNumber from "./TaskNumber";
import { workflowExecutionApi, workflowStatus, type WorkflowExecution, type WorkflowStage, type WorkflowChild } from "./workflow-execution-api";
import "./workflow-execution.css";
import WorkflowAutomationResume from "./WorkflowAutomationResume";
import { useConfirmDialog } from "./ConfirmDialog";
import { ProductionModal } from "./production/common";
import TaskProgressStatus from './TaskProgressStatus';
import OpenTaskCenter from './OpenTaskCenter';
type ProgressJob = { id: string; project_id: string; status: string; stage: string; progress?: number | null };
const ProgressJobs = createContext<ReadonlyMap<string, ProgressJob>>(new Map());

// Only the displayed stage tree uses this local status; the server snapshot stays intact.
const awaitingProgress = "awaiting_resume_progress";
function progressLabel(status: string) {
  return status === awaitingProgress ? "等待进度更新" : workflowStatus(status);
}

// A resume acknowledgement can precede the first update of the old child job.
function failedChildren(stage: WorkflowStage | undefined) {
  if (stage?.status !== "failed" && stage?.status !== "interrupted") return null;
  const failed = stage.children.filter(child => child.status === "failed" || child.status === "interrupted");
  if (!failed.length) return null;
  return JSON.stringify([stage.id, failed.map(child => [
    child.id, child.job_id, child.status, child.attempt, child.updated_at, child.error,
  ])]);
}

export function useWorkflowExecution(projectId: string | undefined, active: boolean, onAuthError?: (error: unknown) => void, runId?: string) {
  const [execution, setExecution] = useState<WorkflowExecution | null>(null);
  const [error, setError] = useScopedError(); const [loading, setLoading] = useState(false); const [tick, setTick] = useState(0);
  const [resolved, setResolved] = useState(false);
  const auth = useRef(onAuthError); auth.current = onAuthError;
  useEffect(() => { setExecution(null); setError(""); setResolved(false); }, [projectId, runId]);
  useEffect(() => {
    if (!active || !projectId) return;
    const controller = new AbortController(); let stopped = false, reading = false; let timer: ReturnType<typeof setTimeout> | undefined;
    async function read() {
      if (stopped || document.hidden || reading) return;
      reading = true; setLoading(true);
      try {
        const result = runId ? await workflowExecutionApi.run(runId, controller.signal) : await workflowExecutionApi.project(projectId!, controller.signal);
        if (!stopped) { setExecution(result.execution); setError(""); setResolved(true); }
      } catch (reason) { if (!stopped) { setError("制作进度暂时无法更新，请重试。"); if (reason instanceof ApiError && isAuthenticationError(reason)) { stopped = true; auth.current?.(reason); } } }
      finally { reading = false; if (!stopped) { setLoading(false); timer = setTimeout(() => void read(), 6000); } }
    }
    const visible = () => { if (!document.hidden) { clearTimeout(timer); void read(); } };
    document.addEventListener("visibilitychange", visible); void read();
    return () => { stopped = true; controller.abort(); clearTimeout(timer); document.removeEventListener("visibilitychange", visible); };
  }, [projectId, runId, active, tick]);
  return { execution, setExecution, error, loading, resolved, refresh: () => setTick(value => value + 1) };
}

export default function WorkflowExecutionProgress({ execution, onNavigate, onUpdated, onAuthError, focusChildId, focusStep, compact = false, active = true, jobs = [] }: {
  execution: WorkflowExecution; onNavigate?: (target: TaskTarget) => void; onUpdated?: (execution: WorkflowExecution) => void; onAuthError?: (error: unknown) => void;
  focusChildId?: string; focusStep?: number;
  jobs?: readonly ProgressJob[];
  compact?: boolean;
  active?: boolean;
}) {
  const region = useRef<HTMLElement>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const [busy, setBusy] = useState(false), [error, setError] = useScopedError();
  const [takenOver, setTakenOver] = useState<WorkflowExecution | null>(null);
  const [resumeOpen, setResumeOpen] = useState(false);
  const [resumeAck, setResumeAck] = useState<{
    id: string; version: number; failedChildren: string; reason: string;
  } | null>(null);
  const [failureOpen, setFailureOpen] = useState(false);
  const [expanded, setExpanded] = useState(!compact);
  // Child jobs progress without bumping the controller version. Keep a local
  // mutation reply only until polling has caught up to that version.
  const current = takenOver && takenOver.id === execution.id && takenOver.version > execution.version ? takenOver : execution;
  const stage = current.stages.find(item => item.id === current.current_stage);
  const awaitingChild = resumeAck !== null && current.id === resumeAck.id && current.version === resumeAck.version
    && current.status === "running" && current.control_mode === "automatic"
    && JSON.stringify(current.blocking_reason) === resumeAck.reason
    && failedChildren(stage) === resumeAck.failedChildren;
  useEffect(() => { if (resumeAck && !awaitingChild) setResumeAck(null); }, [resumeAck, awaitingChild]);

  const displayedStages = awaitingChild ? current.stages.map(item => item !== stage ? item : {
    ...item, status: awaitingProgress, blocking_reason: null,
    children: item.children.map(child => child.status === "failed" || child.status === "interrupted"
      ? { ...child, status: awaitingProgress, error: null }
      : child),
  }) : current.stages;

  function resumed(value: WorkflowExecution) {
    const priorFailure = failedChildren(stage);
    const nextStage = value.stages.find(item => item.id === value.current_stage);
    setResumeAck(value.id === current.id && value.version > current.version && value.status === "running"
      && priorFailure !== null && priorFailure === failedChildren(nextStage)
      ? { id: value.id, version: value.version, failedChildren: priorFailure, reason: JSON.stringify(value.blocking_reason) }
      : null);
    setResumeOpen(false);
    setTakenOver(value);
    onUpdated?.(value);
  }

  const [chosenStage, setChosenStage] = useState<{run:string;id:string}|null>(null);
  const focusedStage = current.stages.find(item=>item.step===focusStep || item.children.some(child=>child.id===focusChildId));
  const selectedStage = current.stages.find(item=>chosenStage?.run===current.id && item.id===chosenStage.id) || focusedStage || stage || current.stages[0];
  useEffect(()=>{setChosenStage(null);},[current.id,current.current_stage,focusStep,focusChildId]);
  const relevantStages = current.stages.filter(item=>!['not_applicable','not_requested'].includes(item.status));
  const completedStages = relevantStages.filter(item=>['completed','succeeded','ready','published'].includes(item.status));
  const progressJobs = new Map(jobs.filter(job=>job.project_id===current.project_id).map(job=>[job.id,job]));

  const finished = ["completed", "succeeded"].includes(current.status);
  const ended = ["cancelled", "stale"].includes(current.status);
  const stageChildren = stage?.children || [];
  const progressChildren = stageChildren.filter(child => !stageChildren.some(item => item.parent_id === child.id)
    && !(child.kind === "edit" && !child.job_id && stageChildren.some(item => item.kind === "template" && item.required && item.job_id)));
  const childCount = progressChildren.length;
  const completedChildren = progressChildren.filter(child => ["completed", "succeeded", "published", "ready"].includes(child.status)).length;
  const manualPause = current.control_mode === "manual" && ["manual_takeover", "user_paused"].includes(current.blocking_reason?.code || "");
  const submittedStillRunning = current.children.some(child => child.job_id && ["queued", "running", "processing", "submitting"].includes(child.status));
  const manualStageError = manualPause ? stage?.children.find(child => child.required !== false && ["failed", "interrupted"].includes(child.status) && child.error)?.error : null;
  const blocker = stage?.children.find(child => child.id === current.resume_target.child_id) || stage?.children.find(child => child.required !== false && child.error);
  const blockerParent = blocker?.parent_id ? stage?.children.find(child => child.id === blocker.parent_id) : null;
  const blockerName = [blockerParent && !["edit_batch", "publication_batch"].includes(blockerParent.kind) ? blockerParent.label : "", blocker?.label].filter(Boolean).join(" · ");
  const currentStatus = current.status === "scheduled" ? current.status : stage?.status || current.status;
  const stopped = ["failed", "interrupted"].includes(current.status) || (!awaitingChild && stage?.status === "failed");
  const failure = awaitingChild ? null : manualStageError || current.blocking_reason || (stopped ? blocker?.error || {
    code: "workflow_failed", message: "本次制作未完成，后续步骤已停止。",
    next_action: "请查看失败详情，处理后继续原任务；已有结果会保留。",
  } : null);
  const plannedTime = current.status === "scheduled" && current.publication?.publish_at ? new Date(current.publication.publish_at).toLocaleString("zh-CN", { hour12: false, timeZone: current.automation?.publishing?.timezone }) : "";
  useEffect(() => {
    if (compact || !focusChildId || !region.current) return;
    const node = Array.from(region.current.querySelectorAll<HTMLElement>("[data-child-id]")).find(item => item.dataset.childId === focusChildId);
    if (node) { node.scrollIntoView({ block: "nearest" }); node.focus({ preventScroll: true }); }
  }, [focusChildId, current.id, compact, selectedStage?.id]);
  async function manual(target: TaskTarget) {
    if (busy) return;
    if (current.control_mode === "manual") { onNavigate?.(target); return; }
    if (!current.allowed_actions.includes("takeover")) return;
    setBusy(true); setError("");
    try {
      const result = await workflowExecutionApi.takeover(current.id, current.version);
      if (!alive.current) return;
      setTakenOver(result.execution); onUpdated?.(result.execution);
      if (result.execution.control_mode === "manual") onNavigate?.(target);
      else setError("自动制作尚未停止，请刷新进度后重试。");
    } catch (reason) {
      if (!alive.current) return;
      setError(reason instanceof ApiError && reason.status === 409 ? "当前任务仍在提交或进度已有变化，请刷新后再转为逐步制作。" : "暂时无法转为逐步制作，请重试。");
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError?.(reason);
    } finally { if (alive.current) setBusy(false); }
  }
  const canManual = Boolean(!ended && onNavigate && (current.control_mode === "manual" || current.allowed_actions.includes("takeover")));
  return <ProgressJobs.Provider value={progressJobs}><section ref={region} className={`workflow-execution${compact && !expanded ? " we-compact" : ""}`} aria-label="制作进度" data-run-id={current.id}>
    <div className="we-heading"><h3>{compact && !expanded ? stage?.label || "制作进度" : "制作进度"}</h3><span>{ended ? workflowStatus(current.status) : current.control_mode === "manual" ? "逐步制作" : current.status === "running" && current.speech_wait?.needs_attention ? "自动制作 · 等待处理" : `自动制作 · ${workflowStatus(current.status)}`}</span>{compact && <button type="button" className="text-button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>{expanded ? "收起进度" : "查看全部进度"}</button>}</div>
    <div className={`we-current${(failure && !manualPause || current.speech_wait?.needs_attention) ? " we-attention" : ""}`} role={stopped ? "alert" : "status"}><p><strong>{ended ? "此流程已结束，已有结果保留。" : finished ? current.goal && current.goal !== "generate_only" ? current.publication?.source === "user_confirmation" ? "本次制作与发布清单已处理完成" : "本次制作与发布已完成" : "成片已完成" : manualPause ? manualStageError ? `${blockerName ? `${blockerName}：` : ""}${manualStageError.message}` : submittedStillRunning ? "后续自动制作已停止，已提交任务仍在处理。" : "自动制作已停止，可从原步骤继续。" : awaitingChild ? "正在继续制作，等候原步骤更新进度。" : stopped ? `${stage?.label || "本次制作"}未完成，自动制作已停止` : current.asset_preparation ? current.asset_preparation.phase === "validating" ? "上传完成，正在检查素材" : `正在上传素材 ${current.asset_preparation.bytes_total > 0 ? Math.min(100, Math.floor(current.asset_preparation.bytes_done * 100 / current.asset_preparation.bytes_total)) : 0}%` : current.speech_wait ? current.speech_wait.message : `${stage?.label || "制作任务"} · ${workflowStatus(currentStatus)}`}</strong>{!finished && !manualPause && childCount > 0 ? ` · 已完成 ${completedChildren} / ${childCount} 项` : ""}{plannedTime ? ` · ${plannedTime}${current.automation?.publishing?.timezone ? `（${current.automation.publishing.timezone}）` : ""}` : ""}{current.elapsed_seconds != null ? ` · 已用时 ${formatTaskDuration(current.elapsed_seconds)}` : ""}</p>{failure && !manualPause && <><p>{blockerName ? `${blockerName}：` : ""}{failure.message}</p>{failure.next_action && <p>{failure.next_action}</p>}</>}</div>
    {error && <p className="we-error" role="alert">{error}</p>}
    <div className="we-main-actions">{onNavigate && current.allowed_actions.includes('choose_template') && <button type="button" className="primary" disabled={busy} onClick={() => canManual ? void manual(current.resume_target) : onNavigate(current.resume_target)}>选择当前模板继续</button>}{onNavigate && current.allowed_actions.includes("resume_edit") && <button type="button" className="primary" disabled={busy} onClick={() => canManual ? void manual(current.resume_target) : onNavigate(current.resume_target)}>继续原任务剪辑</button>}{stopped && <button type="button" className="secondary" onClick={() => setFailureOpen(true)}>查看失败详情</button>}{failure?.code === "studio_auth_required" && <button type="button" className="secondary" onClick={() => window.dispatchEvent(new CustomEvent("superip-open-agent-settings"))}>检查 AI 工具登录</button>}{canManual && <button type="button" className="secondary" disabled={busy} onClick={() => void manual(current.resume_target)}>{busy ? "正在停止自动制作…" : "逐步继续"}</button>}
    {(onNavigate || current.schema_version === 2) && current.allowed_actions.some(action => ["resume", "retry", "approve"].includes(action)) && <button type="button" className="secondary" disabled={busy} onClick={() => current.schema_version === 2 ? setResumeOpen(true) : onNavigate?.({ ...current.resume_target, workflow_action: "resume" })}>{current.status === "waiting_confirmation" ? current.current_stage === "narration" ? "生成声音" : "生成视频" : "继续自动制作"}</button>}
    {current.next_action && onNavigate && <button type="button" className="secondary" onClick={() => onNavigate(current.next_action!.target)}>{current.next_action.label}</button>}
    {current.allowed_actions.some(action => ["pause", "cancel"].includes(action)) && <WorkflowControls execution={current} active={active} onAuthError={onAuthError} onChanged={value => { setTakenOver(value); onUpdated?.(value); }} />}
    </div>{failureOpen && failure && <ProductionModal title="制作失败详情" onClose={() => setFailureOpen(false)}><p>{stage?.label}：{failure.message}</p><p>{failure.next_action}</p><p>已完成的配音、视频和语音分析保留。继续前先处理失败原因，无需重新开始整条流水线。</p><TaskNumber label="失败任务编号" value={blocker?.business_number || current.business_number} /><button type="button" className="secondary" onClick={() => { setFailureOpen(false); window.dispatchEvent(new CustomEvent("superip-open-diagnostics")); }}>查看故障资料</button></ProductionModal>}{resumeOpen && current.schema_version === 2 && <WorkflowAutomationResume key={current.id} active={active} execution={current} onClose={() => setResumeOpen(false)} onAuthError={onAuthError} onResumed={resumed} />}<div hidden={!expanded}>
    <div className="we-overall"><span>已完成 {completedStages.length} / {relevantStages.length} 个制作阶段</span><OpenTaskCenter/></div>
    <div className="we-flow-layout"><nav className="we-flow-nav" aria-label="制作阶段">{displayedStages.map(item=><button type="button" key={item.id} aria-pressed={selectedStage?.id===item.id} onClick={()=>setChosenStage({run:current.id,id:item.id})}><span className="we-step">{item.step}</span><span><strong>{item.label}</strong><small>{progressLabel(item.status)}</small></span></button>)}</nav>
    <ol className="we-stages">{displayedStages.map(item => <li key={`${current.id}:${item.id}`} hidden={selectedStage?.id!==item.id} className="we-stage-pane"><Stage stage={item} focusChildId={focusChildId || current.resume_target.child_id} manualMode={current.control_mode === "manual"} current={item.id===selectedStage?.id} busy={busy} canManual={canManual} onManual={manual} onNavigate={onNavigate} /></li>)}</ol></div>

    {current.business_number && <TaskNumber label="本次执行编号" value={current.business_number} />}
    <details className="we-identifiers"><summary>任务关联与时间</summary><TaskNumber label="原始执行 ID" value={current.id} /><TaskNumber label="项目编号" value={current.project_id} /><p>创建：{formatTaskTime(current.created_at)}<br />最近更新：{formatTaskTime(current.updated_at)}</p></details></div>
  </section></ProgressJobs.Provider>;
}
function Stage({ stage, current, busy, canManual, onManual, onNavigate, manualMode, focusChildId }: { stage: WorkflowStage; current: boolean; busy: boolean; canManual: boolean; onManual: (target: TaskTarget) => Promise<void>; onNavigate?: (target: TaskTarget) => void; manualMode: boolean; focusChildId?: string }) {
  const controlledPause = ["manual_takeover", "user_paused"].includes(stage.blocking_reason?.code || "");
  const needsOpen = current || Boolean(stage.blocking_reason && !controlledPause);
  const [open, setOpen] = useState(needsOpen);
  useEffect(() => { if (needsOpen) setOpen(true); }, [needsOpen]);
  return <div data-stage={stage.id}><details open={open} onToggle={event => setOpen(event.currentTarget.open)}><summary><span className="we-step">{stage.step}</span><strong>{stage.label}</strong><span>{manualMode && ["pending", "paused"].includes(stage.status) ? "等待继续" : progressLabel(stage.status)}</span></summary>
    {stage.blocking_reason && !controlledPause && <p className="we-error">{stage.blocking_reason.message}</p>}
    {stage.children.filter(child => !child.parent_id || !stage.children.some(parent => parent.id === child.parent_id)).map(child => <ChildBranch key={child.id} child={child} all={stage.children} ancestors={[]} focusChildId={focusChildId} busy={busy} canManual={canManual} onManual={onManual} onNavigate={onNavigate} manualMode={manualMode} />)}
    {stage.resume_target && canManual && stage.blocking_reason && <button className="text-button" type="button" disabled={busy} onClick={() => void onManual(stage.resume_target!)}>进入此步骤处理</button>}
    {!stage.children.length && <p className="we-muted">{stage.status === "not_applicable" ? "本次不需要此步骤。" : "尚无子任务记录。"}</p>}
  </details></div>;
}

function ChildBranch({ child, all, ancestors, focusChildId, busy, canManual, onManual, onNavigate, manualMode }: { child: WorkflowChild; all: WorkflowChild[]; ancestors: string[]; focusChildId?: string; busy: boolean; canManual: boolean; onManual: (target: TaskTarget) => Promise<void>; onNavigate?: (target: TaskTarget) => void; manualMode: boolean }) {
  const nested = all.filter(item => item.parent_id === child.id && !ancestors.includes(item.id) && item.id !== child.id);
  const family = new Set([child.id]);
  for (let i = 0; i < all.length; i++) { const previous = family.size; for (const item of all) if (item.parent_id && family.has(item.parent_id)) family.add(item.id); if (previous === family.size) break; }
  const needsOpen = family.has(focusChildId || "") || all.some(item => family.has(item.id) && (item.error || ["running", "processing", "submitting"].includes(item.status)));
  const [open, setOpen] = useState(needsOpen);
  useEffect(() => { if (needsOpen) setOpen(true); }, [needsOpen]);
  const label = child.label || (child.kind === "segment" ? `第 ${(child.index ?? 0) + 1} 段` : "制作步骤");
  const status = child.status === "queued" && child.job_id ? "已提交，等待处理" : manualMode && ["pending", "paused", "queued"].includes(child.status) ? "等待继续" : progressLabel(child.status);
  const task = useContext(ProgressJobs).get(child.job_id || '');
  const matchingTask = task?.status === child.status ? task : undefined;
  const body = <div className="we-child-content"><div><strong>{label}</strong><TaskProgressStatus status={child.status} label={status} stage={matchingTask?.stage} progress={matchingTask?.progress}/>{child.attempt ? <small>第 {child.attempt} 次执行</small> : null}{child.error && <p>{child.error.message}</p>}</div><div className="we-actions">{child.result_available && onNavigate && <button type="button" className="text-button" onClick={() => onNavigate(child.resume_target)}>查看结果</button>}{child.error && canManual && <button type="button" className="text-button" disabled={busy} onClick={() => void onManual(child.resume_target)}>逐步继续</button>}</div></div>;
  return nested.length ? <details className="we-child-group" data-child-id={child.id} tabIndex={-1} open={open} onToggle={event => setOpen(event.currentTarget.open)}><summary><strong>{label}</strong><span>{status}</span></summary>{child.error && <p className="we-error">{child.error.message}</p>}<div className="we-nested">{nested.map(item => <ChildBranch key={item.id} child={item} all={all} ancestors={[...ancestors, child.id]} focusChildId={focusChildId} busy={busy} canManual={canManual} onManual={onManual} onNavigate={onNavigate} manualMode={manualMode} />)}</div></details> : <div className="we-child" data-child-id={child.id} tabIndex={-1}>{body}</div>;
}

function WorkflowControls({ execution, active, onChanged, onAuthError }: { execution: WorkflowExecution; active: boolean; onChanged: (execution: WorkflowExecution) => void; onAuthError?: (error: unknown) => void }) {
  const confirm = useConfirmDialog(active);
  const [busy, setBusy] = useState(false), [error, setError] = useScopedError();
  const alive = useRef(true), locked = useRef(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  async function control(action: "pause" | "cancel") {
    if (locked.current || !active) return;
    locked.current = true; setBusy(true); setError("");
    try {
      if (action === "cancel" && !await confirm({ title: "结束此流程？", message: "只停止尚未提交的后续步骤。已经提交的任务可能继续处理和计费，已保存的结果会保留。", confirmLabel: "结束此流程", cancelLabel: "保留流程", tone: "danger" })) return;
      if (!alive.current) return;
      await workflowExecutionApi.control(execution.id, action, execution.version);
      const result = await workflowExecutionApi.run(execution.id);
      if (alive.current) onChanged(result.execution);
    } catch (reason) { if (alive.current) { setError(reason instanceof ApiError && reason.status === 409 ? "任务进度已有变化，请刷新后再操作。" : "暂时无法更新流程状态，请刷新后查看。"); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError?.(reason); } }
    finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  return <div className="we-stop-controls" aria-label="停止自动制作"><div>{execution.allowed_actions.includes("pause") && <button type="button" className="secondary" disabled={busy || !active} onClick={() => void control("pause")}>{busy ? "正在处理…" : "暂停后续步骤"}</button>}{execution.allowed_actions.includes("cancel") && <button type="button" className="secondary" disabled={busy || !active} onClick={() => void control("cancel")}>结束此流程</button>}</div><p>停止后不再提交后续步骤；已提交的云端任务可能继续处理和计费，已有结果保留。</p>{error && <p className="we-error" role="alert">{error}</p>}</div>;
}
