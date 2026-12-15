import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import "./publish-connections.css";

type Connection = { platform: string; source: string; version?: string; revision?: number; error?: { message?: string } };
type Check = { state: string; message: string };
type Status = { platforms: Record<string, Connection>; checks: Record<string, Check> };
const platforms = [{ id: "douyin", name: "抖音" }, { id: "xhs", name: "小红书" }, { id: "wxSph", name: "视频号" }];

export default function PublishConnectionUpdates() {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useScopedError();
  const [starting, setStarting] = useState<string[]>([]);
  const alive = useRef(true);
  const inFlight = useRef(new Set<string>());
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    let current = true;
    void api<Status>("/publishing/browser/connectors/refresh", { method: "POST" }).then(value => {
      if (current) setStatus(value);
    }).catch(reason => { if (current) setError(reason instanceof Error ? reason : "暂时无法检查连接更新，请稍后重试。"); });
    return () => { current = false; };
  }, []);
  useEffect(() => {
    if (!open) return;
    let current = true, reading = false;
    const load = async () => {
      if (reading) return;
      reading = true;
      try {
        const value = await api<Status>("/publishing/browser/connectors");
        if (current) { setStatus(value); setError(""); }
      } catch (reason) { if (current) setError(reason instanceof Error ? reason : "暂时无法读取连接状态，请稍后重试。"); }
      finally { reading = false; }
    };
    void load();
    const timer = window.setInterval(() => void load(), 2000);
    return () => { current = false; window.clearInterval(timer); };
  }, [open]);

  const check = async (platform: string) => {
    if (inFlight.current.has(platform)) return;
    inFlight.current.add(platform);
    setStarting([...inFlight.current]);
    try {
      const value = await api<Status>(`/publishing/browser/connectors/${platform}/check`, { method: "POST" });
      if (alive.current) { setStatus(value); setError(""); }
    } catch (reason) { if (alive.current) setError(reason instanceof Error ? reason : "暂时无法检查连接更新，请稍后重试。"); }
    finally { inFlight.current.delete(platform); if (alive.current) setStarting([...inFlight.current]); }
  };

  return <details className="publish-connections" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>平台连接更新</summary>
    <p className="publish-muted">发布前自动检查连接更新，也可以在这里手动检查。</p>
    {error && <p className="alert error" role="alert">{error}</p>}
    {open && platforms.map(platform => {
      const connection = status?.platforms[platform.id];
      const result = status?.checks[platform.id];
      const checking = starting.includes(platform.id) || result?.state === "checking";
      return <div className="publish-connection" key={platform.id}>
        <div><strong>{platform.name}</strong><small>{connection ? connection.source === "builtin" ? "随软件提供" : connection.source === "package" ? `版本 ${connection.version} · ${connection.revision}` : "暂不可用" : "正在读取…"}</small>
          {(result?.message || connection?.error?.message) && <p role={result?.state === "error" ? "alert" : "status"}>{result?.message || connection?.error?.message}</p>}
        </div>
        <button type="button" className="secondary" disabled={checking || !connection} onClick={() => void check(platform.id)}>{checking ? "正在检查…" : "检查更新"}</button>
      </div>;
    })}
  </details>;
}
