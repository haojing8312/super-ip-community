import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";

export type SourcePlatformState = { status: string; message: string; checked_at?: string; busy_other?: boolean; embedded?:boolean };
export default function SourcePlatformLogin({ state, directoryReady, onChanged, onAuthError }: {
  state?: SourcePlatformState; directoryReady: boolean; onChanged: () => void; onAuthError: (error: unknown) => void;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useScopedError();
  const alive = useRef(true);
  const inFlight = useRef(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const status = state?.status || "not_checked";
  const running = ["opening", "checking", "waiting_login", "cancelling"].includes(status);
  async function act(action: "login" | "check" | "cancel") {
    if (inFlight.current) return;
    inFlight.current = true;
    setPending(true); setError("");
    try { await api(`/setup/source-platform/${action}`, { method: "POST" }); if (alive.current) onChanged(); }
    catch (reason) {
      if (!alive.current) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setError(reason instanceof Error ? reason : "暂时无法打开平台登录，请重试。");
    } finally { inFlight.current = false; if (alive.current) setPending(false); }
  }
  return <section className="setup-source-login" aria-label="抖音视频提取登录">
    <div className="setup-results-heading"><strong>抖音视频提取登录</strong><span>{status === "ready" ? "已验证" : running ? "正在处理" : "待完成"}</span></div>
    <p>{state?.message || "从抖音提取文案、学习对标前，请在工作台专用浏览器登录一次。"}</p>
    <p className="setup-source-help">{state?.embedded?'在工作台的平台页面完成登录，成功后会自动确认；点击“返回工作台”即可。':'点击登录，在官方窗口完成扫码。普通浏览器或发布账号的登录不会自动代替这一步。'}</p>
    <div className="setup-source-actions">
      <button type="button" disabled={pending || running || state?.busy_other || !directoryReady} onClick={() => void act("login")}>{status === "ready" ? "重新登录抖音" : "登录抖音"}</button>
      <button type="button" disabled={pending || running || state?.busy_other || !directoryReady} onClick={() => void act("check")}>检查已有登录</button>
      {running && <button type="button" disabled={pending || status === "cancelling"} onClick={() => void act("cancel")}>取消登录检查</button>}
    </div>
    {!directoryReady && <p className="setup-source-help">先确认保存位置并点击“开始自动准备”，随后即可登录。需要更换位置时，请先完成重启。</p>}
    <p className="setup-source-help">只用本地音视频可以稍后登录；本步骤不会上传或发布作品。</p>
    {error && <p className="setup-error" role="alert">{error}</p>}
  </section>;
}
