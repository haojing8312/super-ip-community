import { useState } from "react";
import { cloudMediaApi } from "./cloud-media-api";
import { notifyFailure } from "./Notifications";
export default function SaveAvatarTemplate({ jobId, disabled, onSaved }: { jobId: string; disabled?: boolean; onSaved?: () => void | Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  async function save() {
    if (busy) return;
    setBusy(true);
    try { await cloudMediaApi.saveTemplate(jobId, "我的视频数字人"); setSaved(true); await onSaved?.(); }
    catch (error) { notifyFailure(error, "模板保存失败，请重试。"); }
    finally { setBusy(false); }
  }
  return <button type="button" className="secondary pd-secondary" disabled={disabled || busy || saved} onClick={() => void save()}>{busy ? "正在保存模板…" : saved ? "已保存到视频形象" : "保存为视频模板"}</button>;
}
