import { useFeedbackNotice } from "./Notifications";
import { useState } from "react";

export default function TaskNumber({ label, value }: { label: string; value: string | null | undefined }) {
  const [message, setMessage] = useFeedbackNotice(true);
  if (!value) return null;
  const dateHint = /^[A-Z]{3}-\d{6}-[A-Z2-7]{12}$/.test(value) ? "编号日期为 UTC；具体时间见任务详情" : value.startsWith("SI1-") ? "编号时间为 UTC（Z）；页面时间按本地时区显示" : undefined;
  return <div className="task-number"><span>{label}</span><code title={dateHint}>{value}</code><button type="button" className="text-button" aria-label={`复制${label}`} onClick={async () => {
    setMessage("");
    try { await navigator.clipboard.writeText(value); setMessage("已复制"); }
    catch { setMessage.failure("请选中编号后手动复制"); }
  }}>复制</button><small role="status">{message}</small></div>;
}
