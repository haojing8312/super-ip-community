import { isAuthenticationError } from "./feedback-policy";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type IpProfileData, type IpProfileResponse } from "./api";
import "./rewrite-mode-control.css";

export type RewriteMode = "preserve" | "persona" | "business";
export const rewriteModeLabels: Record<RewriteMode, string> = {
  preserve: "保留原意改写", persona: "结合我的人设改写", business: "改编为我的业务文案",
};
export function readRewritePreference(userId: string): RewriteMode {
  try { const value = localStorage.getItem(`superip.rewrite-mode:${userId}`); return value === "persona" || value === "business" ? value : "preserve"; }
  catch { return "preserve"; }
}
export function saveRewritePreference(userId: string, mode: RewriteMode) {
  try { localStorage.setItem(`superip.rewrite-mode:${userId}`, mode); } catch { /* Current task still keeps the choice. */ }
}
export function useRewriteProfile(active: boolean, userId: string, onAuthError: (error: unknown) => void) {
  const [profile, setProfile] = useState<IpProfileData | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [revision, setRevision] = useState(0);
  const reload = useCallback(() => setRevision(value => value + 1), []);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController(); setStatus("loading"); setProfile(null);
    void api<IpProfileResponse>("/ip/profile", { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) { setProfile(result.profile); setStatus("ready"); }
    }).catch(error => {
      if (controller.signal.aborted) return;
      setStatus("error");
      if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error);
    });
    return () => controller.abort();
  }, [active, userId, revision, onAuthError]);
  return { profile, status, reload };
}
export type RewriteProfileState = ReturnType<typeof useRewriteProfile>;

export default function RewriteModeControl({ mode, onChange, disabled, profileState, onEditProfile }: {
  mode: RewriteMode; onChange: (mode: RewriteMode) => void; disabled?: boolean;
  profileState: RewriteProfileState; onEditProfile?: () => void;
}) {
  const { profile, status, reload } = profileState;
  return <div className="rewrite-mode-control">
    <label><span>改写方式</span><select data-setup-target="direction.rewrite_mode" value={mode} disabled={disabled} onChange={event => onChange(event.target.value as RewriteMode)}>
      {(Object.keys(rewriteModeLabels) as RewriteMode[]).map(value => <option key={value} value={value}>{rewriteModeLabels[value]}</option>)}
    </select></label>
    {mode !== "preserve" && <div className="rewrite-profile">
      {status === "loading" ? <span role="status">正在读取我的人设…</span> : status === "error" ? <span role="alert">人设读取失败。</span>
        : profile ? <span>{profile.fields.display_name || "我的人设"} · 第 {profile.version} 版</span>
          : <span>{mode === "persona" ? "请先保存我的人设，或选择保留原意改写。" : "本次使用填写的业务资料"}</span>}
      <button type="button" className="text-button" disabled={disabled || status === "loading"} onClick={reload}>重新读取</button>
      {onEditProfile && <button type="button" className="text-button" disabled={disabled} onClick={onEditProfile}>{profile ? "编辑人设" : "完善人设"}</button>}
    </div>}
  </div>;
}
