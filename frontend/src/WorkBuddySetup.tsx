import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import SupportDiagnostics from "./SupportDiagnostics";
import { canRetryRead, readRetryDelays } from "./read-recovery";
import { useConfirmDialog } from "./ConfirmDialog";
import "./workbuddy-setup.css";

type SetupState = {
  detected: boolean;
  profile_path?: string;
  skills: { name: string; status: "missing" | "current" | "outdated" | "conflict" }[];
  connector: { status: "missing" | "configured" | "conflict"; command: string; args: string[] };
  verification: { status: "pending" | "verified"; client_name?: string; verified_at?: string };
  prompt: string;
  warnings: string[];
  can_install: boolean;
  can_rollback?: boolean;
};
const skillStatus = { missing: "待安装", current: "已配置", outdated: "可更新", conflict: "需手动处理" };

type Props = { onAuthError: (error: unknown) => void; compact?: boolean; active?: boolean; onOpen?: () => void };

export default function WorkBuddySetup({ onAuthError, compact = false, active = true, onOpen }: Props) {
  const confirm = useConfirmDialog(active);
  const [state, setState] = useState<SetupState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [dismissed, setDismissed] = useState(false);
  const generation = useRef(0);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const reportError = useCallback((e: unknown) => {
    setError(e instanceof Error ? e : "未能完成操作，请重试。");
    if (e instanceof ApiError && isAuthenticationError(e)) onAuthError(e);
  }, [onAuthError]);
  const load = useCallback(async () => {
    const request = ++generation.current;
    setBusy(true); setError("");
    try {
      for (let attempt = 0; request === generation.current; attempt++) {
        try {
          const result = await api<SetupState>("/workbuddy-setup");
          if (request === generation.current) { setState(result); setError(""); }
          break;
        } catch (e) {
          if (request !== generation.current) return;
          if (!canRetryRead(e) || attempt >= readRetryDelays.length) throw e;
          setError("连接暂时中断，正在自动重试检查。");
          await new Promise(resolve => setTimeout(resolve, readRetryDelays[attempt]));
        }
      }
    } catch (e) { if (request === generation.current) reportError(e); }
    finally { if (request === generation.current) setBusy(false); }
  }, [reportError]);
  useEffect(() => {
    if (active) void load();
    return () => { generation.current++; };
  }, [active, load]);

  async function change(action: "install" | "rollback") {
    if (action === "rollback" && !await confirm({ title: "恢复上一次配置？", message: "将配套技能和连接器配置恢复到最近一次安装之前的状态。", cancelLabel: "保留当前配置", confirmLabel: "恢复配置", tone: "danger" })) return;
    setBusy(true); setError(""); setNotice("");
    const request = ++generation.current;
    try {
      const result = await api<SetupState>(`/workbuddy-setup/${action}`, { method: "POST", body: "{}" });
      if (request !== generation.current) return;
      setState(result);
      setNotice(action === "install" ? result.connector.status === "configured" && result.skills.length > 0 && result.skills.every(item => item.status === "current")
        ? "文件配置已完成。请回 WorkBuddy 确认启用或信任连接器，并发送下方验证短句。"
        : "部分配套能力仍待安装或核对；已有本地修改会保留，请查看下方文件状态和提示。"
        : "已回滚最近一次安装。请在 WorkBuddy 中重新加载连接器。");
    } catch (e) { if (request === generation.current) reportError(e); }
    finally { if (request === generation.current) setBusy(false); }
  }
  async function copyPrompt() {
    if (!state) return;
    try { await navigator.clipboard.writeText(state.prompt); setNotice("已复制。请粘贴到 WorkBuddy 对话中发送，完成后点击刷新验证结果。"); }
    catch { promptRef.current?.focus(); promptRef.current?.select(); setNotice("请按 Ctrl+C 复制已选中的验证短句。"); }
  }
  const verified = state?.verification.status === "verified";
  const connectionConfigured = state?.connector.status === "configured";
  const configured = !!state && state.skills.length > 0 && state.skills.every(item => item.status === "current") && connectionConfigured;
  const currentStep = !state?.detected ? 1 : !connectionConfigured ? 2 : 3;
  if (compact) {
    if (dismissed || !state || (verified && connectionConfigured)) return null;
    return <aside className="wb-setup-notice" aria-label="WorkBuddy 接入提醒">
      <div><strong>{configured ? "配套能力已配置，等待 WorkBuddy 验证" : connectionConfigured ? "连接器已配置，部分技能待核对" : "连接 WorkBuddy，开始使用配套技能"}</strong><p>访谈、对标分析和内容创作共用你的工作台资料。</p></div>
      <button className="secondary" onClick={onOpen}>前往连接</button><button className="text-button" onClick={() => setDismissed(true)}>本次忽略</button>
    </aside>;
  }
  return <section className="wb-setup">
    <header className="page-heading"><div><h1>连接 WorkBuddy</h1><p className="muted">完成配置与调用验证，在 WorkBuddy 中继续访谈、分析和写稿。</p></div><div className="page-actions"><button type="button" className="secondary" disabled={busy} onClick={() => void load()}>{busy ? "正在检测…" : "刷新连接状态"}</button></div></header>
    {error && <div className="wb-message wb-error" role="alert">{error}<SupportDiagnostics /></div>}
    {notice && <div className="wb-message" role="status">{notice}</div>}
    {!state ? <div className="panel wb-step wb-load-state"><p>{busy ? "正在检测本机 WorkBuddy…" : "暂时无法读取接入状态。"}</p><button className="secondary" disabled={busy} onClick={() => void load()}>重新检测</button></div> : <>
      <p className="wb-next-step" role="status">{connectionConfigured && verified ? configured ? "连接调用已验证，可以回到业务页面继续工作。" : "连接调用已验证；部分技能仍需安装或处理本地冲突。" : currentStep === 1 ? "下一步：安装并打开 WorkBuddy，再回来刷新检测。" : currentStep === 2 ? "下一步：配置工作台连接器，再验证实际调用。" : "下一步：在 WorkBuddy 发送验证短句，确认连接可用；技能冲突不会阻止连接验证。"}</p>
      <ol className="wb-steps" aria-label="WorkBuddy 连接步骤">
        <li className="panel wb-step" data-current={currentStep === 1}>
          <details className="wb-step-details" open={currentStep === 1}>
            <summary><span className="wb-step-number">1</span><span className="wb-step-label"><strong>安装并打开 WorkBuddy</strong><small>确认当前电脑已有可用的客户端</small></span><span className="wb-badge">{state.detected ? "已检测" : "待安装"}</span></summary>
            <div className="wb-step-content"><p>{state.detected ? "已找到本机 WorkBuddy 配置。" : "尚未找到 WorkBuddy。安装后打开一次，再返回这里刷新检测。"}</p><div className="wb-inline-actions">{!state.detected && <a href="https://www.codebuddy.cn/work/" target="_blank" rel="noreferrer">前往 WorkBuddy 官网 ↗</a>}<button type="button" className="secondary" disabled={busy} onClick={() => void load()}>重新检测</button></div></div>
          </details>
        </li>
        <li className="panel wb-step" data-current={currentStep === 2}>
          <details className="wb-step-details" open={currentStep === 2}>
            <summary><span className="wb-step-number">2</span><span className="wb-step-label"><strong>配置配套能力</strong><small>安装业务技能和工作台连接器</small></span><span className="wb-badge">{configured ? "文件已配置" : connectionConfigured ? "部分已配置" : "待配置"}</span></summary>
            <div className="wb-step-content"><p>{configured ? "技能文件和连接器配置已就绪，请继续验证实际调用。" : connectionConfigured ? "连接器已配置；可继续验证连接调用，缺失或冲突的技能按本次任务需要处理。" : "为 WorkBuddy 安装或更新超级 IP 配套技能与连接器。"}</p><p className="muted">保留你的其他技能，安装前会自动备份。</p><div className="wb-inline-actions"><button type="button" className="primary" disabled={busy || !state.can_install} onClick={() => void change("install")}>{busy ? "处理中…" : "安装 / 更新配套能力"}</button></div>{!state.can_install && <p className="muted">暂不能自动安装。先处理当前提示，或展开下方手动接入详情。</p>}<details className="wb-file-details"><summary>查看配套技能与文件状态（{state.skills.length} 项）</summary><ul className="wb-skill-list">{state.skills.map(item => <li key={item.name}><code>{item.name}</code><span>{skillStatus[item.status]}</span></li>)}<li><span>工作台连接器</span><span>{state.connector.status === "configured" ? "已配置" : state.connector.status === "conflict" ? "需手动处理" : "待配置"}</span></li></ul></details></div>
          </details>
        </li>
        <li className="panel wb-step" data-current={currentStep === 3}>
          <details className="wb-step-details" open={currentStep === 3 && !verified}>
            <summary><span className="wb-step-number">3</span><span className="wb-step-label"><strong>验证实际连接</strong><small>由 WorkBuddy 调用一次工作台</small></span><span className="wb-badge">{verified ? "已验证" : "待验证"}</span></summary>
            <div className="wb-step-content"><p>在 WorkBuddy 打开“连接器 → 自定义连接器 → MCP 服务管理”，找到 super-ip-workbench 并启用；若提示配置变化，先点击“信任”。然后在新对话直接发送下面的短句。自定义 MCP 不会出现在输入框的“+ → 连接器”市场列表中，无需在那里选择。</p><label className="visually-hidden" htmlFor="wb-verification-prompt">验证短句</label><textarea ref={promptRef} id="wb-verification-prompt" value={state.prompt} readOnly rows={3}/><div className="wb-inline-actions"><button type="button" className="primary" onClick={() => void copyPrompt()}>复制验证短句</button><button type="button" className="secondary" disabled={busy} onClick={() => void load()}>刷新验证结果</button></div><p className="wb-verification" role="status">{verified ? "连接调用已验证。" : "等待实际调用验证；文件已配置不代表 WorkBuddy 已信任并调用。"}</p></div>
          </details>
        </li>
      </ol>
      {!!state.warnings.length && <div className="wb-message" role="status"><strong>需要留意</strong><ul>{state.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul></div>}
      <details className="wb-manual"><summary>手动接入、文件位置与恢复配置</summary><p>自动配置不可用或存在冲突时，原配置会保留。可下载技能包在 WorkBuddy 中导入，并手动添加本地 stdio 连接器。</p><ul className="wb-skill-list">{state.skills.map(item => <li key={item.name}><a href={`/api/workbuddy-setup/skills/${encodeURIComponent(item.name)}.zip`} download>{item.name}.zip</a></li>)}</ul><dl><dt>连接器名称</dt><dd>super-ip-workbench</dd><dt>启动程序</dt><dd><code>{state.connector.command}</code></dd><dt>启动参数</dt><dd><code>{state.connector.args.join(" ")}</code></dd></dl><p className="muted">WorkBuddy 配置位置：<code>{state.profile_path || "尚未检测到"}</code></p><div className="wb-inline-actions"><button type="button" className="secondary" disabled={busy || state.can_rollback === false} onClick={() => void change("rollback")}>回滚最近安装</button><span className="muted">恢复最近一次安装前的配套配置。</span></div></details>
    </>}
  </section>;
}
