import { useEffect, useState } from "react";
import "./rewrite-progress.css";

type Props = { stage?: string; startedAt?: string | null; characters: number; notice?: string; action?: string };

export default function RewriteProgress({ stage, startedAt, characters, notice, action = "改写" }: Props) {
  const [mountedAt] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const parsed = startedAt ? Date.parse(startedAt) : NaN;
  const elapsed = Math.max(0, Math.floor((now - (Number.isFinite(parsed) ? parsed : mountedAt)) / 1000));
  const label = notice || (stage === "saving" ? "正在保存" : stage === "adjusting" ? "正在调整字数"
    : characters > 0 ? "正在生成正文" : stage === "thinking" ? "思考中"
      : stage === "waiting" || stage === "generating" ? "正在等待正文" : `正在准备${action}`);
  return <div className="vc-stream-status vc-rewrite-progress" data-stage={stage || "starting"}>
    <span className="vc-rewrite-dots" aria-hidden="true"><i /><i /><i /></span>
    <span role="status" aria-live="polite" aria-atomic="true">{label}</span>
    <span className="vc-rewrite-measure" aria-hidden="true">{characters > 0 && `${characters} 字 · `}{elapsed < 60 ? `${elapsed} 秒` : `${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒`}</span>
  </div>;
}
