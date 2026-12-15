import type { CloudOperation } from "./cloud-media-api";

// Shared customer copy: show the charge and consent rules, never vendor pricing.
export const cloudGenerationActions: Record<CloudOperation | "image_edit" | "video_generate" | "video_transform", string> = {
  voice_clone: "克隆声音", tts: "生成声音", lip_sync: "生成视频", photo_avatar: "生成视频", economy_avatar: "生成视频",
  image_edit: "生成图片",
  video_generate: "生成镜头",
  video_transform: "生成视频",
};
export function cloudBillingExplanation(_mode?: string, _operation?: string) {
  return "服务由你的账号直接调用，第三方服务可能收费。";
}
export const cloudFailureExplanation = "提交结果不明时请先核对原任务，避免重复生成。";
export const cloudBackgroundNotice = "离开此页面不会中断生成，稍后返回即可查看进度和结果。";
export const cloudCancellationNotice = "选择继续编辑不会提交任务。";
