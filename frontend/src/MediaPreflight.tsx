import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import "./media-continuity.css";

type PreflightCheck = { key: string; label: string; required: boolean; status: "ok" | "missing" | "error" | "timeout"; detail: string };
type PreflightResult = { ready: boolean; checked_at: string; checks: PreflightCheck[]; boundary: string };
function checkGroup(key: string) {
  if (key.startsWith("tts")) return "口播声音";
  if (key.startsWith("dh")) return "人物与口型";
  if (key.startsWith("alignment")) return "字幕时间对齐";
  if (key.startsWith("ff")) return "视频合成与输出";
  return "制作所需组件";
}

export interface MediaPreflightProps {
  active: boolean;
  onAuthError: (error: unknown) => void;
  embedded?: boolean;
  refreshKey?: string | number;
  onSettings?: () => void;
}

export default function MediaPreflight({ active, onAuthError, embedded = false, refreshKey, onSettings }: MediaPreflightProps) {
  const [result, setResult] = useState<PreflightResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const sequence = useRef(0);
  useEffect(() => () => { sequence.current++; }, []);
  useEffect(() => { if (!active) { sequence.current++; setBusy(false); } }, [active]);
  useEffect(() => { sequence.current++; setResult(null); setError(""); setBusy(false); }, [refreshKey]);
  async function run() {
    const id = ++sequence.current;
    setBusy(true); setError("");
    try {
      const response = await api<{ preflight: PreflightResult }>("/media/preflight", { method: "POST" });
      if (id === sequence.current && active) setResult(response.preflight);
    } catch (failure) {
      if (id !== sequence.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
      else setError(failure instanceof Error ? failure : "制作环境检查失败。");
    } finally { if (id === sequence.current) setBusy(false); }
  }
  const Title = embedded ? "h2" : "h1";
  const groups = result ? Array.from(new Set(result.checks.map(item => checkGroup(item.key)))).map(name => ({ name, checks: result.checks.filter(item => checkGroup(item.key) === name) })) : [];
  return <section className={`media-continuity media-preflight${embedded ? " is-embedded" : ""}`} aria-labelledby="media-preflight-title">
    <div className="page-heading"><div>{!embedded && <p className="eyebrow">制作前检查</p>}<Title id="media-preflight-title">制作环境检查</Title><p className="muted">检查声音、人物和字幕组件是否齐备，不会开始制作。</p></div><button className="primary" disabled={busy || !active} onClick={() => void run()}>{busy ? "正在检查…" : result ? "重新检查" : error ? "重试检查" : "开始检查"}</button></div>
    {error && <p className="alert error" role="alert">{error}</p>}
    {!result ? <p className="muted preflight-empty" role="status">{busy ? "正在检查本机文件、工具和运行条件，请稍候…" : "点击后检查本机已有组件，不会安装或下载文件。"}</p> : <><div className={`panel preflight-summary ${result.ready ? "is-ready" : "is-blocked"}`} role="status"><div><strong>{result.ready ? "基础检查通过" : "还有必需项未通过"}</strong><p>检查于 {new Date(result.checked_at).toLocaleString("zh-CN", { hour12: false })}</p></div>{!result.ready && onSettings && <button className="secondary" onClick={onSettings}>打开制作设置</button>}</div>
      <div className="preflight-results">{groups.map(group => { const failed = group.checks.filter(item => item.status !== "ok").length; return <details className="preflight-group panel" key={`${result.checked_at}-${group.name}`} open={failed > 0}><summary><strong>{group.name}</strong><span>{failed ? `${failed} 项需处理` : `${group.checks.length} 项通过`}</span></summary>{group.checks.map(item => <div className="preflight-row" key={item.key}><div><strong>{item.label}</strong><span className={`preflight-status is-${item.status}`}>{item.status === "ok" ? "通过" : item.status === "missing" ? "缺失" : item.status === "timeout" ? "超时" : "异常"}</span></div><p>{item.detail}</p></div>)}</details>; })}</div>
      <p className="continuity-boundary">{result.boundary}</p></>}
  </section>;
}
