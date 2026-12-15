import { useEffect, useState, useSyncExternalStore } from "react";
import { accountReconnect } from "./account-reconnect";
import "./account-reconnect.css";

export default function AccountReconnect({ inline = false }: { inline?: boolean }) {
  const state = useSyncExternalStore(accountReconnect.subscribe, accountReconnect.snapshot);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (state.phase !== "waiting") return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(timer);
  }, [state.phase, state.retryAt]);
  if (state.phase === "connected") return null;
  const seconds = Math.max(0, Math.min(30, Math.ceil((state.retryAt - now) / 1000)));
  const connecting = state.phase === "connecting";
  return <aside className={`account-reconnect${inline ? " account-reconnect-inline" : ""}`} aria-label="服务连接状态" data-phase={state.phase}>
    <div className={`account-reconnect-clock${connecting ? " is-connecting" : ""}`} aria-hidden="true">
      <svg viewBox="0 0 44 44"><circle className="clock-track" cx="22" cy="22" r="19" /><circle className="clock-progress" cx="22" cy="22" r="19" pathLength="100" strokeDasharray={connecting ? "25 75" : "100"} strokeDashoffset={connecting ? 0 : 100 - seconds / 30 * 100} /></svg>
      {!connecting && <span>{seconds}</span>}
    </div>
    <div className="account-reconnect-copy"><strong role="status">{connecting ? "正在重新连接服务…" : "服务暂时无法连接"}</strong>
      <p>{connecting ? "连接成功后会自动更新页面。" : `${seconds} 秒后自动重连，连接恢复后会自动更新页面。`}</p>
      <small>已显示的任务进度可能暂未更新。</small>
    </div>
    <button type="button" className="secondary" disabled={connecting} onClick={() => void accountReconnect.retry()}>立即重连</button>
  </aside>;
}
