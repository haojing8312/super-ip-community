import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import PublishAccountLogin from "./PublishAccountLogin";

type Catalog = { configured: boolean; runtime?: { message: string }; platforms: { id: string; name: string }[];
  accounts: { id: string; platform: string; nickname: string; selectable: boolean }[] };

export default function SetupPlatformAccounts({ onAuthError }: { onAuthError: (error: unknown) => void }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [error, setError] = useScopedError();
  const [revision, setRevision] = useState(0);
  const auth = useRef(onAuthError); auth.current = onAuthError;
  useEffect(() => {
    let cancelled = false;
    void api<Catalog>("/publishing/browser/catalog").then(value => { if (!cancelled) { setCatalog(value); setError(""); } }).catch(reason => {
      if (cancelled) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) auth.current(reason);
      else setError(reason instanceof Error ? reason : "暂时无法读取平台连接。");
    });
    return () => { cancelled = true; };
  }, [revision]);
  return <section className="setup-platforms" aria-label="平台账号授权"><h2>连接你的平台账号</h2>
    <p>点击平台名称，在打开的官方窗口登录。本步骤不会上传或发布作品。</p>
    {catalog?.configured ? <><PublishAccountLogin platforms={catalog.platforms} onConnected={() => setRevision(v => v + 1)} onAuthError={onAuthError} />
      <ul>{catalog.platforms.map(platform => <li key={platform.id}>{platform.name}：{catalog.accounts.filter(a => a.platform === platform.id && a.selectable).map(a => a.nickname).join("、") || "待授权"}</li>)}</ul></>
      : <p>{catalog?.runtime?.message || "正在检查平台连接…"}</p>}
    {error && <p role="alert">{error}</p>}
    <button type="button" onClick={() => setRevision(v => v + 1)}>重新检查账号</button>
  </section>;
}
