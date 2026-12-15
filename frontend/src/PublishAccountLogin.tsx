import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";

type Login = { id: string; platform: string; status: string; message: string };

export default function PublishAccountLogin({ active: visible = true, platforms, onConnected, onAuthError }: {
  active?: boolean;
  platforms: { id: string; name: string }[];
  onConnected: () => void;
  onAuthError: (error: unknown) => void;
}) {
  const [login, setLogin] = useState<Login | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const latestConnected = useRef(onConnected);
  latestConnected.current = onConnected;
  const inFlight = useRef(false);
  useEffect(() => {
    if (!visible || !login || login.status !== "waiting") return;
    let active = true;
    let reading = false;
    const timer = window.setInterval(async () => {
      if (reading) return;
      reading = true;
      try {
        const result = await api<Login>(`/publishing/browser/logins/${encodeURIComponent(login.id)}`);
        if (!active) return;
        setLogin(result);
        if (result.status === "authorized") latestConnected.current();
      } catch (reason) {
        if (!active) return;
        if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
        setError(reason instanceof Error ? reason : "读取授权进度失败");
      } finally { reading = false; }
    }, 2000);
    return () => { active = false; window.clearInterval(timer); };
  }, [visible, login?.id, login?.status, onAuthError]);

  const start = async (platform: string) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true); setError("");
    try {
      setLogin(await api<Login>("/publishing/browser/logins", { method: "POST", body: JSON.stringify({ platform }) }));
    } catch (reason) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      setError(reason instanceof Error ? reason : "打开授权窗口失败");
    } finally { setBusy(false); inFlight.current = false; }
  };
  const cancel = async () => {
    if (!login) return;
    setBusy(true);
    try {
      await api(`/publishing/browser/logins/${encodeURIComponent(login.id)}`, { method: "DELETE" });
      setLogin(null);
    } catch (reason) { setError(reason instanceof Error ? reason : "取消失败"); }
    finally { setBusy(false); }
  };
  return <div className="publish-login">
    <div className="publish-login-platforms">{platforms.map(platform => <button type="button" className="secondary" key={platform.id}
      disabled={busy || login?.status === "waiting"} onClick={() => void start(platform.id)}>＋ 授权{platform.name}</button>)}</div>
    {login && <p className="publish-muted" role="status">{login.message} {login.status === "waiting" && <button type="button" className="text-button" disabled={busy} onClick={() => void cancel()}>取消授权</button>}</p>}
    {error && <p className="publish-field-error" role="alert">{error}</p>}
  </div>;
}
