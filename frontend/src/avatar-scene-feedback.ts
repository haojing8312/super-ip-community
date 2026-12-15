import { avatarBatchUncertain, type AvatarSceneBatch } from "./avatar-scene-api";

export function avatarSceneQueryFeedback(batch: AvatarSceneBatch): string {
  if (avatarBatchUncertain(batch)) return "已查询，原任务仍在核对中。请稍后查看，系统不会重复提交。";
  const failed = batch.scenes.filter(scene => scene.status === "failed");
  const hasResults = batch.scenes.some(scene => scene.results.length > 0);
  if (hasResults && failed.length) return "原任务已有照片生成，部分生成失败；已完成的照片已保留。";
  if (batch.status === "failed") {
    const released = failed.length > 0 && failed.every(scene => scene.job?.settlement === "released" || scene.job?.billing_status === "released");
    const tooLarge = failed.some(scene => (scene.error?.code || scene.job?.error?.code) === "image_upload_too_large");
    return (tooLarge ? "图片提交过大，原任务已结束。" : "原任务生成失败。")
      + (released ? "未使用的冻结积分已退回。" : "请查看积分结算记录。");
  }
  if (batch.status === "succeeded") return "原任务照片已生成，可查看结果。";
  if (batch.status === "cancelled") return "原任务已取消。";
  return "已查询，原任务仍在处理中。已完成的照片会保留。";
}
