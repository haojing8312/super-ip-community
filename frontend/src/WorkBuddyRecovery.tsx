import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import type { LearningKind, LearningRun } from "./learning-api";
import "./workbuddy-recovery.css";

type SetupState = {
  detected: boolean;
  skills: { name: string; status: "missing" | "current" | "outdated" | "conflict" }[];
  connector: { status: "missing" | "configured" | "conflict" };
  verification: { status: "pending" | "verified" };
  warnings: string[];
};

type Handoff = { run: LearningRun; prompt: string };
const learningSkills: Record<LearningKind, string> = {
  topics: "superip-viral-topics", marketing: "superip-marketing-script",
  brain: "superip-ip-brain-research", scripts: "superip-topic-script",
};

type Props = {
  sourceRun: LearningRun;
  onCreated: (run: LearningRun) => void;
  onAuthError: (error: unknown) => void;
  disabled: boolean;
  onOpenConnection?: () => void;
};

const requestIds = new Map<string, string>();

function requestIdFor(sourceId: string): string {
  const key = `superip-learning-workbuddy-handoff:${sourceId}`;
  let id = requestIds.get(key);
  if (id) return id;
  try {
    const saved = sessionStorage.getItem(key);
    if (saved && /^[0-9a-f-]{36}$/i.test(saved)) id = saved;
  } catch { /* Session storage can be unavailable in restricted browser contexts. */ }
  if (!id) id = crypto.randomUUID();
  requestIds.set(key, id);
  try { sessionStorage.setItem(key, id); } catch { /* In-memory id still protects an in-page retry. */ }
  return id;
}

function renewRequestId(sourceId: string): string {
  const key = `superip-learning-workbuddy-handoff:${sourceId}`;
  const id = crypto.randomUUID();
  requestIds.set(key, id);
  try { sessionStorage.setItem(key, id); } catch { /* In-memory retry remains available. */ }
  return id;
}

function setupIssue(state: SetupState | null, kind: LearningKind): string | null {
  if (!state) return null;
  if (!state.detected) return "尚未检测到 WorkBuddy。请先安装并打开一次 WorkBuddy，再到“设置中心 → AI 工具连接”刷新检测。";
  const disabled = state.warnings.find(warning => warning.includes("停用"));
  if (disabled) return "工作台连接器已停用。请在 WorkBuddy 的“连接器 → 自定义连接器 → MCP 服务管理”中启用；配置变化时点击“信任”，再回来刷新状态。";
  if (state.connector.status === "missing") return "工作台连接器尚未配置。请到“设置中心 → AI 工具连接”配置，然后在 WorkBuddy 中启用。";
  if (state.connector.status === "conflict") return "工作台连接器配置存在冲突。请到“设置中心 → AI 工具连接”查看说明并手动处理。";
  const name = learningSkills[kind];
  const learningSkill = state.skills.find(skill => skill.name === name);
  if (!learningSkill || learningSkill.status === "missing") return `本任务建议安装 ${name} 专项技能。指令仍可复制，但 WorkBuddy 尚未加载对应研究规则；可到“设置中心 → AI 工具连接”安装或手动导入。`;
  if (learningSkill.status === "conflict") return `${name} 与本地内容有冲突，原文件已保留。指令仍可复制；请到“设置中心 → AI 工具连接”核对技能内容后再执行。`;
  if (learningSkill.status === "outdated") return `${name} 有可更新版本。指令仍可复制；请到“设置中心 → AI 工具连接”核对版本与本次任务规则。`;
  return null;
}

const runStatus: Record<string, string> = {
  awaiting_workbuddy: "等待 WorkBuddy 保存结果", queued: "等待开始", running: "正在执行", completed: "结果已保存",
  failed: "任务未完成", interrupted: "任务已中断", cancelled: "任务已取消",
};

export default function WorkBuddyRecovery({ sourceRun, onCreated, onAuthError, disabled, onOpenConnection }: Props) {
  const [handoff, setHandoff] = useState<Handoff | null>(null);
  const [setup, setSetup] = useState<SetupState | null>(null);
  const [setupLoading, setSetupLoading] = useState(false);
  const [busy, setBusy] = useState<"create" | "load" | "open" | "refresh" | "cancel" | null>(null);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(true);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const setupSequence = useRef(0);
  const sourceId = useRef(sourceRun.id);
  sourceId.current = sourceRun.id;
  const awaitingWorkBuddy = String(sourceRun.status) === "awaiting_workbuddy";

  const reportError = useCallback((failure: unknown) => {
    if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
    setError(failure instanceof Error ? failure : "操作未完成，请重试。");
  }, [onAuthError]);

  const loadSetup = useCallback(async () => {
    const sequence = ++setupSequence.current;
    setSetupLoading(true); setError("");
    try {
      const state = await api<SetupState>("/workbuddy-setup");
      if (sequence === setupSequence.current) setSetup(state);
    } catch (failure) {
      if (sequence === setupSequence.current) reportError(failure);
    } finally {
      if (sequence === setupSequence.current) setSetupLoading(false);
    }
  }, [reportError]);

  const loadHandoff = useCallback(async (id: string) => {
    setBusy("load"); setError("");
    try {
      const result = await api<Handoff>(`/learning/runs/${encodeURIComponent(id)}/workbuddy-handoff`);
      if (sourceId.current === id) setHandoff(result);
    } catch (failure) {
      if (sourceId.current === id) reportError(failure);
    } finally {
      if (sourceId.current === id) setBusy(null);
    }
  }, [reportError]);

  useEffect(() => {
    setHandoff(null);
    setSetup(null);
    setError("");
    setNotice("");
    void loadSetup();
    if (awaitingWorkBuddy) void loadHandoff(sourceRun.id);
    return () => { setupSequence.current++; };
  }, [sourceRun.id, awaitingWorkBuddy, loadSetup, loadHandoff]);

  async function createHandoff() {
    if (disabled || busy || awaitingWorkBuddy) return;
    const id = sourceRun.id;
    setBusy("create"); setError(""); setNotice("");
    try {
      const url = `/learning/runs/${encodeURIComponent(id)}/workbuddy-handoff`;
      const create = (requestId: string) => api<Handoff>(url, {
        method: "POST", body: JSON.stringify({ request_id: requestId }),
      });
      let result = await create(requestIdFor(id));
      // An earlier attempt may have ended after this tab was closed. Keep the
      // request ID idempotent until we know it is terminal, then start fresh.
      if (["failed", "cancelled", "interrupted"].includes(result.run.status)) {
        result = await create(renewRequestId(id));
      }
      if (sourceId.current !== id) return;
      setHandoff(result);
      onCreated(result.run);
      setNotice("继续处理的任务已创建。复制指令到 WorkBuddy 新对话中发送，完成后刷新结果。");
    } catch (failure) {
      if (sourceId.current === id) reportError(failure);
    } finally {
      if (sourceId.current === id) setBusy(null);
    }
  }

  async function copyPrompt() {
    if (!handoff) return;
    setError("");
    try {
      await navigator.clipboard.writeText(handoff.prompt);
      setNotice("指令已复制。请粘贴到 WorkBuddy 新对话中发送。");
      return;
    } catch { /* Try the selected-text clipboard path below. */ }
    const field = promptRef.current;
    field?.focus(); field?.select();
    let copied = false;
    try { copied = !!field && document.execCommand("copy"); } catch { /* Manual Ctrl+C remains available. */ }
    if (copied) {
      setNotice("指令已复制。请粘贴到 WorkBuddy 新对话中发送。");
    } else {
      setNotice("指令已选中，请按 Ctrl+C 复制，再粘贴到 WorkBuddy。");
    }
  }

  async function openWorkBuddy() {
    if (disabled || busy) return;
    setBusy("open"); setError("");
    try {
      await api<{ requested: boolean }>("/workbuddy-setup/open", { method: "POST", body: "{}" });
      setNotice("已请求打开 WorkBuddy。请在新对话中粘贴指令，并确认工作台连接器可用。");
    } catch (failure) { reportError(failure); }
    finally { setBusy(null); }
  }

  async function refreshResult() {
    if (!handoff || disabled || busy) return;
    const id = sourceRun.id;
    setBusy("refresh"); setError("");
    try {
      const { run } = await api<{ run: LearningRun }>(`/learning/runs/${encodeURIComponent(handoff.run.id)}`);
      if (sourceId.current !== id) return;
      setHandoff(previous => previous ? { ...previous, run } : previous);
      if (run.status !== sourceRun.status || run.status === "completed") onCreated(run);
      setNotice(run.status === "completed" ? "WorkBuddy 已保存结果，可在生成记录中查看。" : `当前状态：${runStatus[run.status] || run.status}。`);
    } catch (failure) {
      if (sourceId.current === id) reportError(failure);
    } finally {
      if (sourceId.current === id) setBusy(null);
    }
  }

  async function cancelHandoff() {
    if (!handoff || disabled || busy || handoff.run.status !== "awaiting_workbuddy") return;
    setBusy("cancel"); setError("");
    try {
      const { run } = await api<{ run: LearningRun }>(`/learning/runs/${encodeURIComponent(handoff.run.id)}/cancel`, {
        method: "POST", body: "{}",
      });
      setHandoff(previous => previous ? { ...previous, run } : previous);
      onCreated(run);
      setNotice("本次处理已结束，旧指令不能再保存结果。需要继续时，请重新生成指令。");
    } catch (failure) { reportError(failure); }
    finally { setBusy(null); }
  }

  const connectionIssue = setupIssue(setup, sourceRun.kind);
  const isReady = !!setup && !connectionIssue;
  const handoffFinished = !!handoff && ["completed", "failed", "cancelled", "interrupted"].includes(handoff.run.status);
  const sampleJob = awaitingWorkBuddy ? sourceRun.sample_read_job : handoff?.run.sample_read_job;
  const sampleCount = awaitingWorkBuddy ? sourceRun.samples?.length || 0 : handoff?.run.samples?.length || 0;
  return <section className="lh-workbuddy-recovery" aria-label="在 WorkBuddy 中继续生成">
    <div className="lh-workbuddy-recovery-heading">
      <span className="lh-workbuddy-recovery-kicker">{awaitingWorkBuddy ? "在 WorkBuddy 中继续处理" : "生成未完成，可以继续处理"}</span>
      <h3>在 WorkBuddy 中继续这次任务</h3>
      <p>{awaitingWorkBuddy ? "复制指令到 WorkBuddy 新对话中发送。WorkBuddy 保存结果后，回到这里刷新查看。" : "点击“生成继续处理指令”，再复制到 WorkBuddy 新对话中发送。原任务记录会保留；WorkBuddy 保存结果后，回到这里刷新查看。"}</p>
    </div>
    {error && <p className="lh-workbuddy-recovery-message error" role="alert">{error}</p>}
    {notice && <p className="lh-workbuddy-recovery-message" role="status">{notice}</p>}
    {connectionIssue && <div className="lh-workbuddy-recovery-setup" role="note">
      <strong>先检查 WorkBuddy 连接</strong>
      <p>{connectionIssue}</p>
      <div className="lh-workbuddy-recovery-actions">
        {onOpenConnection && <button type="button" className="secondary" onClick={onOpenConnection}>打开连接设置</button>}
        <button type="button" className="secondary" disabled={setupLoading} onClick={() => void loadSetup()}>{setupLoading ? "检测中…" : "刷新连接状态"}</button>
      </div>
    </div>}
    {!setup && !setupLoading && <p className="lh-workbuddy-recovery-hint">暂时无法确认连接状态。可刷新检测；执行前请在 WorkBuddy 中确认连接器已启用。</p>}
    {isReady && <p className="lh-workbuddy-recovery-hint">{setup?.verification.status === "verified" ? "WorkBuddy 已成功连接工作台。" : "连接设置已保存，请在 WorkBuddy 中确认工作台连接已启用。"}请在 WorkBuddy 新对话中执行本次继续处理指令。</p>}
    {!handoff ? awaitingWorkBuddy ? <div className="lh-workbuddy-recovery-actions">
      <span className="lh-workbuddy-recovery-hint">{busy === "load" ? "正在读取继续处理指令…" : "任务已创建，读取指令后可继续。"}</span>
      {busy !== "load" && <button type="button" className="secondary" disabled={disabled || !!busy} onClick={() => void loadHandoff(sourceRun.id)}>重新读取指令</button>}
    </div> : <div className="lh-workbuddy-recovery-actions">
      <button type="button" className="primary" disabled={disabled || !!busy} onClick={() => void createHandoff()}>{busy === "create" ? "正在创建任务…" : "生成继续处理指令"}</button>
    </div> : <>
      <div className="lh-workbuddy-recovery-run" role="status"><span>继续处理的任务</span><strong>{runStatus[handoff.run.status] || handoff.run.status}</strong>{handoff.run.error && <p>{handoff.run.error.message}</p>}</div>
      {sampleJob?.status === "pending" && <p className="lh-workbuddy-recovery-message" role="status">作品正在后台读取。深度转写可能需要较长时间；完成后回到 WorkBuddy 对话说“继续”，沿用本次指令和任务。</p>}
      {sampleJob?.status !== "pending" && sampleCount > 0 && handoff.run.status === "awaiting_workbuddy" && <p className="lh-workbuddy-recovery-hint">本次已读取 {sampleCount} 份样本。可以让 WorkBuddy 继续分析并保存结果。</p>}
      {handoffFinished ? <div className="lh-workbuddy-recovery-actions">
        <p className="lh-workbuddy-recovery-hint">{handoff.run.status === "completed" ? "结果已保存，请打开本批结果。" : "本次处理已结束，旧指令不能再次保存结果。"}</p>
        <button type="button" className="secondary" disabled={disabled || !!busy} onClick={() => void refreshResult()}>查看最新结果</button>
        {handoff.run.status !== "completed" && !awaitingWorkBuddy && <button type="button" className="primary" disabled={disabled || !!busy} onClick={() => void createHandoff()}>重新生成继续处理指令</button>}
      </div> : <>
      <label className="lh-workbuddy-recovery-label" htmlFor="lh-workbuddy-recovery-prompt">发送到 WorkBuddy 的指令</label>
      <textarea ref={promptRef} id="lh-workbuddy-recovery-prompt" value={handoff.prompt} readOnly rows={9} spellCheck={false} />
      <div className="lh-workbuddy-recovery-actions">
        <button type="button" className="primary" onClick={() => void copyPrompt()}>复制指令</button>
        <button type="button" className="secondary" disabled={disabled || !!busy} onClick={() => void openWorkBuddy()}>{busy === "open" ? "正在打开…" : "打开 WorkBuddy"}</button>
        <button type="button" className="secondary" disabled={disabled || !!busy} onClick={() => void refreshResult()}>{busy === "refresh" ? "刷新中…" : "刷新结果"}</button>
        {handoff.run.status === "awaiting_workbuddy" && <button type="button" className="secondary" disabled={disabled || !!busy} onClick={() => void cancelHandoff()}>{busy === "cancel" ? "正在结束…" : "结束本次处理"}</button>}
      </div>
      <p className="lh-workbuddy-recovery-hint">请保持工作台运行，让 WorkBuddy 通过连接器保存结果。仅在对话中生成文字，不会自动保存到工作台。</p>
      </>}
    </>}
  </section>;
}
