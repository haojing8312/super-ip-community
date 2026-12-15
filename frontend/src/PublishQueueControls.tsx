import { useState } from "react";
import { api } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";

export function LocalScheduleInput({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return <div className="publish-schedule publish-fields">
    <label>提交时间<select aria-label="提交时间" value={value ? "scheduled" : "now"} onChange={event => {
      if (event.target.value === "now") onChange("");
      else {
        const date = new Date(Date.now() + 3600000);
        date.setMinutes(date.getMinutes() - date.getTimezoneOffset());
        onChange(date.toISOString().slice(0, 16));
      }
    }}><option value="now">立即提交</option><option value="scheduled">本机定时提交</option></select></label>
    {value && <><label>本机时间<input type="datetime-local" value={value} onChange={event => onChange(event.target.value)} required /></label>
      <p className="publish-muted">到时需保持工作台运行、账号登录和网络连接。超过约定时间15分钟仍未开始的任务会暂停，核对后可确认立即提交。平台审核可能延迟展示。</p></>}
  </div>;
}

export function PublishQueueControls({ batch, onChanged, onError }: {
  batch: { id: string; version: number; status: string; provider?: string; publish_at?: string; targets: { status: string }[] };
  onChanged: () => void; onError: (error: unknown) => void;
}) {
  const confirm = useConfirmDialog(true);
  const [busy, setBusy] = useState(false);
  const canControl = ["scheduled", "queued", "paused", "paused_auth"].includes(batch.status)
    || (batch.provider === "browser" && batch.status === "uploading");
  const pending = batch.targets.filter(target => ["draft", "queued"].includes(target.status)).length;
  if (!canControl || !pending) return null;
  const control = async (action: "pause" | "cancel") => {
    if (busy) return;
    if (action === "cancel" && !await confirm({ title: "取消尚未提交的账号？", message: `将停止这条任务中尚未提交的 ${pending} 个账号。`,
      note: "已提交的账号仍会核对平台结果，发布记录和素材保留。", cancelLabel: "保留任务", confirmLabel: "取消未提交账号", tone: "danger" })) return;
    setBusy(true);
    try {
      await api(`/publishing/batches/${encodeURIComponent(batch.id)}/control`, {
        method: "POST", body: JSON.stringify({ action, expected_version: batch.version, confirm: true }), signal: AbortSignal.timeout(90000),
      });
      onChanged();
    } catch (error) { onError(error); }
    finally { setBusy(false); }
  };
  return <div className="publish-queue-controls">
    {batch.publish_at && <p className="publish-muted">定时提交：{new Date(batch.publish_at).toLocaleString("zh-CN", { hour12: false })}</p>}
    {!["paused", "paused_auth"].includes(batch.status) && <button type="button" className="secondary" disabled={busy} onClick={() => void control("pause")}>暂停未提交账号</button>}
    <button type="button" className="text-button" disabled={busy} onClick={() => void control("cancel")}>{busy ? "正在更新…" : "取消未提交账号"}</button>
  </div>;
}
