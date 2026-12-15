import { isAuthenticationError } from "../feedback-policy";
import { useScopedError } from "../Notifications";
import { formatPoints } from "../points";
import type { CloudTaskSummary } from "../cloud-task-confirmation";
import { notifyFailure, useTransientNotice } from "../Notifications";
import { useAutomaticRefresh } from "../useAutomaticRefresh";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api";
import { cloudMediaApi, cloudOperationNames, cloudPointsChanged, definitiveCloudRejection, type CloudContext, type CloudJob, type CloudQuote, type CloudQuoteInput } from "../cloud-media-api";
import { useConfirmDialog } from "../ConfirmDialog";
import "../cloud-media.css";
import { clearCloudIntent } from "../cloud-submission-intents";
import { confirmCloudGeneration, submitConfirmedCloudGeneration, CloudGenerationUncertain, cloudGenerationStage, type CloudGenerationPhase } from "../generation/cloud-generation";
import { recoverCloudSubmission } from "../cloud-submission-recovery";
import type useMediaExecution from "../useMediaExecution";
import AsyncTaskNotice from "../AsyncTaskNotice";

export function useCloudProduction(active: boolean, onAuthError: (error: unknown) => void) {
  const [context, setContext] = useState<CloudContext | null>(null);
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState<CloudGenerationPhase | null>(null);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useTransientNotice(active);
  const [uncertain, setUncertain] = useState(false);
  const alive = useRef(true);
  const current = useRef({ active, onAuthError }); current.current = { active, onAuthError };
  const locked = useRef(false);
  const pendingRequest = useRef("");
  const readSequence = useRef(0);
  const reading = useRef<Promise<CloudContext> | null>(null);
  const lastTerminal = useRef("");
  const confirm = useConfirmDialog(active);
  const fail = useCallback((failure: unknown) => {
    if (!alive.current) return;
    if (failure instanceof ApiError && isAuthenticationError(failure)) current.current.onAuthError(failure);
    else if (current.current.active) setError(failure instanceof Error ? failure : "读取云端服务失败，请重试。");
  }, []);
  const refresh = useCallback(async (options?: { force?: boolean }) => {
    if (reading.current && !options?.force) return reading.current;
    const sequence = ++readSequence.current;
    const request = cloudMediaApi.context().then(result => {
      if (!alive.current || sequence !== readSequence.current) return result;
      setContext(result);
      const terminal = result.jobs.filter(job => ["succeeded", "failed"].includes(job.status)).map(job => `${job.id}:${job.status}`).join(",");
      if (terminal !== lastTerminal.current) { lastTerminal.current = terminal; cloudPointsChanged(); }
      if (pendingRequest.current && result.jobs.some(job => (job.request_id || job.requestId) === pendingRequest.current)) {
        pendingRequest.current = ""; setUncertain(false); setError(""); setNotice("原任务已恢复，正在跟踪生成进度。");
      }
      return result;
    }).finally(() => { if (reading.current === request) reading.current = null; });
    reading.current = request;
    return request;
  }, [setNotice]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const unavailable = useAutomaticRefresh(active, refresh, result => result.jobs.some(job => ["queued", "submitting", "running"].includes(job.status)) || Boolean(result.unresolved_submissions?.length), failure => {
    if (failure instanceof ApiError && isAuthenticationError(failure)) current.current.onAuthError(failure);
  });
  async function quote(input: Omit<CloudQuoteInput, "request_id">, accepted: (quote: CloudQuote, context: CloudContext) => Promise<void> | void, summary: CloudTaskSummary = {}) {
    if (locked.current || uncertain || context?.unresolved_submissions?.length) return;
    locked.current = true; setBusy(true); setError(""); setNotice("");
    try {
      const prepared = await confirmCloudGeneration({ input, confirm, summary, accountId: context?.user_id,
        isCurrent: () => alive.current && current.current.active,
        onContext: value => { if (alive.current) setContext(value); },
        onPhase: (value, progress) => { if (alive.current) { setPhase(value); setUploadProgress(progress ?? null); } } });
      if (!prepared) return;
      setPhase("submitting");
      await accepted(prepared.quote, prepared.context); cloudPointsChanged(); await refresh().catch(() => {});
    } catch (failure) { fail(failure); await refresh().catch(() => {}); }
    finally { locked.current = false; if (alive.current) { setBusy(false); setPhase(null); } }
  }
  async function start(input: Omit<CloudQuoteInput, "request_id">, summary: CloudTaskSummary = {}) {
    let job: CloudJob | undefined;
    await quote(input, async (value, latest) => {
      pendingRequest.current = crypto.randomUUID();
      try {
        job = await submitConfirmedCloudGeneration({ context: latest, quote: value, input }, { requestId: pendingRequest.current });
        pendingRequest.current = "";
        if (alive.current) setNotice(`${cloudOperationNames[input.operation]}已提交，生成进度会自动更新。`);
      } catch (failure) {
        if (failure instanceof CloudGenerationUncertain) {
          setUncertain(true); setError("提交状态未确认，正在恢复原任务。确认前已暂停新提交；请勿重复提交，持续无法恢复时联系管理员核对。");
        } else { pendingRequest.current = ""; throw failure; }
      }
    }, summary);
    return job;
  }
  async function clone(voiceId: string, name: string) { await start({ operation: "voice_clone", voice_asset_id: voiceId, name }); }
  async function recover(requestId: string) {
    if (locked.current) return;
    locked.current = true; setBusy(true); setError("");
    const accountId = context?.user_id || "";
    try {
      if (!context) return;
      await recoverCloudSubmission(context, requestId);
      pendingRequest.current = ""; setUncertain(false); setNotice("已恢复原提交，继续跟踪同一任务。"); cloudPointsChanged();
    } catch (failure) { if (definitiveCloudRejection(failure) && alive.current) { try { clearCloudIntent(accountId, requestId); } catch { /* Preserve the durable guard. */ } pendingRequest.current = ""; setUncertain(false); } fail(failure); }
    finally { await refresh().catch(fail); locked.current = false; if (alive.current) setBusy(false); }
  }
  return { active, context, busy, phase, phaseLabel: phase ? cloudGenerationStage(phase, uploadProgress) : undefined, error, notice, unavailable, uncertain: uncertain || Boolean(context?.unresolved_submissions?.length), refresh, quote, clone, start, recover };
}
export function ExecutionStatus({ mode, onSettings, disabled = false, purpose, automaticFees = false }: { mode: ReturnType<typeof useMediaExecution>; onSettings?: () => void; disabled?: boolean; purpose?: string; automaticFees?: boolean }) {
  return <div className="generation-settings-status"><span>{purpose && `${purpose} · `}{!mode.ready ? "正在读取制作设置…" : mode.execution === "cloud" ? "使用已配置的个人服务" : "本机处理"}</span>{onSettings && <button type="button" className="text-button" disabled={disabled} onClick={onSettings}>制作设置</button>}{mode.error && <div role="alert">{mode.error}<button type="button" className="text-button" onClick={() => void mode.refresh()}>重新读取设置</button></div>}</div>;
}
export function CloudFeedback({ cloud, hiddenRequestIds = [] }: { cloud: ReturnType<typeof useCloudProduction>; hiddenRequestIds?: string[] }) {
  const unresolved = (cloud.context?.unresolved_submissions || []).filter(item => !hiddenRequestIds.includes(item.request_id));
  const serviceUnavailable = Boolean(cloud.context && !cloud.context.capabilities.enabled);
  const label = unresolved.length ? `有 ${unresolved.length} 项原提交待核对` : cloud.error ? "云端处理需要关注" : cloud.unavailable ? "云端记录暂未更新" : serviceUnavailable ? "云端服务暂未就绪" : "云端处理提示";
  return <AsyncTaskNotice label={label} scopeKey={cloud.context?.user_id} active={cloud.active && Boolean(unresolved.length || cloud.error || cloud.unavailable || serviceUnavailable || cloud.notice)}>
    {cloud.unavailable && <p className="pd-muted" role="status">{cloud.context ? "记录暂未更新，正在自动重试。" : "暂时无法读取云端记录，正在自动重试。"}<button type="button" className="pd-text-button" disabled={cloud.busy} onClick={() => void cloud.refresh().catch(notifyFailure)}>重新加载</button></p>}
    {unresolved.map(item => <div key={item.request_id} className="pd-alert warning"><span>{cloudOperationNames[item.operation]}原提交待核对。新的付费生成已暂停。</span><button type="button" className="pd-secondary" disabled={cloud.busy} onClick={() => void cloud.recover(item.request_id)}>核对并恢复原提交</button></div>)}
    {cloud.error && <p className="pd-error-text">{cloud.error}</p>}
    {cloud.notice && <p className="pd-muted">{cloud.notice}</p>}
    {serviceUnavailable && <p className="pd-error-text">云端服务暂未就绪，正在自动检查；持续不可用时请联系管理员。</p>}
  </AsyncTaskNotice>;
}
