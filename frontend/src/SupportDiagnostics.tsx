import { useFeedbackNotice } from "./Notifications";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { browserDiagnostics } from "./browser-diagnostics";
import "./SupportDiagnostics.css";

type Capture = { active: boolean; module?: string; remaining_seconds?: number; unavailable?: boolean };
export type DiagnosticContext = { scope: "production" | "ai-edit"; identifier: string };

export function openDiagnostics(context?: DiagnosticContext) {
  window.dispatchEvent(new CustomEvent("superip-open-diagnostics", { detail: context }));
}

export function DiagnosticPanel({ context }: { context?: DiagnosticContext }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useFeedbackNotice(true);
  const [error, setError] = useScopedError();
  const [nativeSaved, setNativeSaved] = useState(false);
  const [capture, setCapture] = useState<Capture>({ active: false });
  const [captureModule, setCaptureModule] = useState('service');
  const [captureBusy, setCaptureBusy] = useState(false);
  const [nativeConsent, setNativeConsent] = useState(false);
  const [dumps, setDumps] = useState<{ execution_id: string; bytes: number; created_ms: number }[]>([]);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => {
    return () => { abort.current?.abort(); };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      void api<Capture>('/support/capture', { signal: controller.signal })
        .then(value => { setCapture(value); if (value.active && value.module) setCaptureModule(value.module); })
        .catch(() => setCapture({ active: false, unavailable: true }));
      void api<{ items: typeof dumps }>('/support/dumps', { signal: controller.signal })
        .then(value => setDumps(value.items)).catch(() => { /* Ordinary export remains available. */ });
    };
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  async function changeCapture() {
    setCaptureBusy(true); setError('');
    try {
      setCapture(await api<Capture>('/support/capture', capture.active ? { method: 'DELETE' }
        : { method: 'POST', body: JSON.stringify({ module: captureModule, minutes: 30,
            native_dump: captureModule === 'speech' && nativeConsent }) }));
      setNativeConsent(false);
    } catch (reason) { setError(reason instanceof Error ? reason : '详细诊断状态未能更新，请重试。'); }
    finally { setCaptureBusy(false); }
  }

  async function save() {
    setBusy(true); setMessage(""); setError(""); setNativeSaved(false);
    const controller = new AbortController(); abort.current = controller;
    try {
      if (window.pywebview?.api.export_support_bundle) {
        const result = await window.pywebview.api.export_support_bundle(browserDiagnostics(), null, 'full-task-files', context?.identifier || null);
        if (result.status === "saved") { setMessage(result.evidence_status === 'incomplete'
          ? "已保存可取得的资料，部分记录缺失，原因见包内清单。"
          : "故障资料已保存，请将这个文件发送给支持人员。"); setNativeSaved(true); }
      } else {
        let response: Response | undefined;
        let exportFailure: { http_status?: number; code?: string; error_type?: string } = {};
        try {
          response = await fetch('/api/support/export', { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ browser_events: browserDiagnostics(), include_task_files: true, ...(context?.identifier ? { focus_id: context.identifier } : {}) }), signal: controller.signal });
          if (!response.ok) {
            const body = await response.json().catch(() => ({}));
            const code = body?.error?.code;
            exportFailure = { http_status: response.status,
              ...(typeof code === 'string' && /^[A-Za-z_][A-Za-z0-9_.-]{0,95}$/.test(code) ? { code } : {}) };
          } else if (!response.headers.get('Content-Type')?.includes('application/zip')) {
            exportFailure = { http_status: response.status, code: 'invalid_zip_response' };
          }
        } catch (reason) {
          if (controller.signal.aborted) throw reason;
          exportFailure = { error_type: 'NetworkError' };
        }
        if (!response?.ok || !response.headers.get('Content-Type')?.includes('application/zip')) {
          response = await fetch('/api/support/bundle', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ browser_events: browserDiagnostics(), account_unavailable: true, export_failure: exportFailure }), signal: controller.signal });
        }
        if (!response.ok) {
          const body = await response.json().catch(() => ({}));
          throw new Error(body.error?.message || "故障资料未能导出，请重试。");
        }
        const url = URL.createObjectURL(await response.blob());
        const anchor = document.createElement("a"); anchor.href = url;
        anchor.download = response.headers.get("Content-Disposition")?.match(/filename="([A-Za-z0-9_-]+\.zip)"/)?.[1] || "工作台-故障资料.zip";
        document.body.appendChild(anchor); anchor.click(); anchor.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        setMessage(response.headers.get('X-SuperIP-Diagnostics-Evidence') === 'incomplete'
          ? '已导出可取得的资料，部分记录缺失，原因见包内清单。'
          : '故障资料已导出，请将这个文件发送给支持人员。');
      }
    } catch (reason) {
      setError(controller.signal.aborted ? "导出已停止，可重新尝试。" : reason instanceof Error ? reason.message : "故障资料未能保存，请检查保存位置和磁盘空间后重试。");
    } finally { setBusy(false); abort.current = null; }
  }

  return <section className="diagnostic-panel" aria-label="故障资料">
    <p>一次导出设备、制作工具和当前账号的相关故障记录，系统自动关联当前操作和近期任务。无需选择类型或填写编号。</p>
    <p>导出包包含相关剪辑任务保存的原始日志、AI 输入输出、稿件、素材和已有成片，文件可能较大。仅保存在本机，请确认接收人后再分享。</p>
    <details><summary>查看收集范围</summary><p>运行环境、安装与启动记录、AI 和工具调用、任务状态及可取得的崩溃信息。某项读取失败时，其错误和其他资料仍会一并保存。导出不会重新运行制作任务。</p></details>
    <div className="diagnostic-actions"><button type="button" className="primary" disabled={busy} onClick={() => void save()}>{busy ? "正在收集并压缩…" : "导出故障资料"}</button>
      {busy && !window.pywebview?.api.export_support_bundle && <button type="button" className="secondary" onClick={() => abort.current?.abort()}>停止导出</button>}
      {nativeSaved && window.pywebview?.api.reveal_support_bundle && <button type="button" className="secondary" onClick={() => void window.pywebview!.api.reveal_support_bundle!().catch(() => setError("无法打开文件夹，请到刚才选择的位置查找文件。"))}>打开所在文件夹</button>}
    </div>
    <details><summary>支持人员选项</summary>
      <p>普通故障记录会自动收集，无需开启此选项。支持人员需要额外性能记录时可临时开启，30 分钟后自动停止。</p>
      <label>诊断范围<select value={captureModule} disabled={capture.active || captureBusy} onChange={e => { setCaptureModule(e.target.value); setNativeConsent(false); }}>
        <option value="service">工作台后台</option><option value="speech">语音组件</option><option value="desktop">主窗口</option>
        <option value="customer">客服窗口</option><option value="updater">软件更新</option>
      </select></label>
      {captureModule === 'speech' && !capture.active && window.pywebview?.api.export_sensitive_dump && <label className="diagnostic-sensitive-consent">
        <input type="checkbox" checked={nativeConsent} onChange={e => setNativeConsent(e.target.checked)} />
        同意为下一次手动语音自检采集崩溃转储。可能包含账号凭据或稿件，无法保证脱敏；不加入普通故障资料，需另行保存和发送。
      </label>}
      {capture.active && <p role="status">正在记录 · 约 {Math.ceil((capture.remaining_seconds || 0) / 60)} 分钟后停止</p>}
      <button type="button" className="secondary" disabled={captureBusy || capture.unavailable} onClick={() => void changeCapture()}>{capture.active ? '停止详细诊断' : '开启 30 分钟'}</button>
      {capture.unavailable && <p>后台暂时无法连接，仍可尝试导出已有故障资料。</p>}
      {dumps.length > 0 && <p>敏感转储仅在本机保留 24 小时，最多两份。保存前请确认接收方可信。</p>}
      {dumps.map(dump => <div key={dump.execution_id}>{new Date(dump.created_ms).toLocaleString('zh-CN')} · {(dump.bytes / 1024**2).toFixed(1)} MB
        {window.pywebview?.api.export_sensitive_dump && <button type="button" className="secondary" disabled={captureBusy} onClick={async () => {
          setCaptureBusy(true); setError('');
          try { const result = await window.pywebview!.api.export_sensitive_dump!(dump.execution_id);
            if (result.status === 'saved') setMessage('敏感转储已单独保存，请仅发送给可信支持人员。');
          } catch { setError('敏感转储未能保存，请检查保存位置或重新收集。'); }
          finally { setCaptureBusy(false); }
        }}>单独保存敏感转储</button>}
      </div>)}
    </details>
    {message && <p role="status">{message}</p>}{error && <p role="alert">{error}</p>}
  </section>;
}

export default function SupportDiagnostics({ standalone = false }: { standalone?: boolean }) {
  return standalone ? <DiagnosticPanel /> : <button type="button" className="secondary" onClick={() => openDiagnostics()}>帮助与诊断</button>;
}
