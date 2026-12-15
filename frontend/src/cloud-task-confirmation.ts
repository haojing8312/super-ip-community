import { formatPoints } from "./points";
import type { ConfirmOptions } from "./ConfirmDialog";
import type { CloudOperation, CloudQuote } from "./cloud-media-api";
import { cloudBackgroundNotice, cloudBillingExplanation, cloudCancellationNotice, cloudFailureExplanation, cloudGenerationActions } from "./cloud-user-copy";

export type CloudTaskSummary = { durationSeconds?: number; text?: string; imageCount?: number; shotCount?: number };

/** Based on the verified 85.91675-second sample completed in 2672.999 seconds. */
export function photoGenerationMinutes(duration?: number): number | null {
  const seconds = Number(duration);
  return Number.isFinite(seconds) && seconds > 0 && seconds <= 100
    ? Math.max(5, Math.ceil((seconds / 85.91675 * 2672.999 / 60) / 5) * 5) : null;
}

/** Quotes prepare an estimate. Only the caller's confirmed submission can reserve points. */
export function cloudTaskConfirmation({
  operation, quote, availablePoints, durationSeconds, text, imageCount, shotCount,
}: CloudTaskSummary & { operation: CloudOperation | "image_edit" | "video_generate" | "video_transform"; quote: Pick<CloudQuote, "points" | "billing" | "workbuddy">; availablePoints: string | number }): ConfirmOptions {
  const images = operation === "image_edit" && Number.isInteger(imageCount) && Number(imageCount) > 0 ? imageCount : null;
  const minutes = operation === "photo_avatar" ? photoGenerationMinutes(durationSeconds) : null;
  const shots = ["video_generate", "video_transform"].includes(operation) && Number.isInteger(shotCount) && Number(shotCount) > 0 ? shotCount : null;
  const unit = operation === "video_transform" ? "片段" : "镜头";
  const initialHold = quote.billing?.reservationMode === "initial_hold_v1";
  const inputSummary = shots ? `本次生成 ${shots} 个${unit}${durationSeconds && durationSeconds > 0 ? `，总时长 ${durationSeconds.toLocaleString("zh-CN", { maximumFractionDigits: 2 })} 秒` : ""}，每个${unit}单独保存结果。` : images ? `本次生成 ${images} 个场景，每个场景单独保存结果。` : durationSeconds && Number.isFinite(durationSeconds) && durationSeconds > 0
    ? `本次配音长度：${durationSeconds.toLocaleString("zh-CN", { maximumFractionDigits: 2 })} 秒。`
    : text ? `本次口播：${Array.from(text).length} 字。` : null;
  if(quote.workbuddy) return {
    title:"确认使用超级 IP API？",
    message:initialHold?"提交后预留积分，最终按实际用量结算，可能高于本次预留。":"所需素材已提交到资源站准备报价。确认后将使用此密钥对应的积分。",
    summary:[{label:initialHold?"本次预留":"本次报价",value:String(quote.points)+" 积分"}],
    details:[inputSummary, "请确认已获得声音和形象的使用授权。"].filter((v):v is string=>!!v),
    note:"价格和充值可在 WorkBuddy 资源站查看。"+cloudCancellationNotice,
    confirmLabel:"确认并生成",cancelLabel:"继续编辑"
  };
  return {
    title: `确认${cloudGenerationActions[operation]}？`,
    message: "将按所选服务上传本次素材并使用你配置的账号，第三方服务可能收费。",
    summary: minutes ? [{ label: "预计耗时", value: "约 "+minutes+" 分钟" }] : [],
    details: [inputSummary, operation === "lip_sync" ? "音视频将先上传 RunningHub，再由火爆熊读取以生成口型。" : "仅使用有权处理的素材。", cloudBackgroundNotice].filter((value): value is string => Boolean(value)),
    note: `${minutes ? "耗时按历史完成记录估算，实际受排队、素材和处理速度影响。" : "耗时受排队、素材和内容长度影响；提交后可在任务记录查看实际进度。"}${cloudCancellationNotice}`,
    confirmLabel: "确认并生成",
    cancelLabel: "继续编辑",
  };
}
