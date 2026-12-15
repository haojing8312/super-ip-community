import { cloudBillingExplanation } from "./cloud-user-copy";
import { photoGenerationMinutes } from "./cloud-task-confirmation";
import type { CloudCapabilities } from "./cloud-media-api";
import { estimateDurationPoints, formatPoints, formatPointsPerUnit } from "./points";
import "./photo-generation-estimate.css";

export default function PhotoGenerationEstimate({ duration, capabilities }: { duration?: number; capabilities?: CloudCapabilities }) {
  const seconds = Number(duration);
  const tooLong = Number.isFinite(seconds) && seconds > 100;
  const valid = Number.isFinite(seconds) && seconds > 0 && seconds <= 100;
  const spec = capabilities?.operations.photo_avatar;
  const rawRate = seconds > 60 ? spec?.ultraPointsPerSecond : spec?.pointsPerSecond;
  const rate = Number(rawRate);
  const minimum = Number(spec?.minPoints);
  const priced = valid && spec?.enabled === true && Number.isFinite(rate) && rate > 0 && Number.isFinite(minimum) && minimum > 0;
  const points = priced ? estimateDurationPoints(seconds, rawRate, spec?.minPoints, spec?.billingMode === "actual_cost_v1" ? spec.costMultiplier : "1", spec?.billingMode === "actual_cost_v1" ? 2 : 1) : null;
  const minutes = photoGenerationMinutes(duration);
  return <aside className="photo-generation-estimate" aria-label="图片数字人生成预估">
    <h4>本次生成预估</h4>
    <div className="photo-estimate-values">
      <div><span>预计等待</span><strong>{tooLong ? "暂不支持" : minutes ? `约 ${minutes} 分钟` : "选择配音后估算"}</strong></div>
    </div><p>照片和声音会发送到所选媒体服务。超级 IP API 使用资源站积分。</p></aside>;
}
