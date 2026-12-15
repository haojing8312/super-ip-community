import { cloudOperationReady, videoAvatarOperation, type CloudContext, type CloudOperation } from "../cloud-media-api";
import type { ProductionAsset, ProductionCapability } from "../production-api";

export type AvatarVideoShot = { avatar_id: string; duration?: number };
export type AvatarVideoSettings = {
  avatarId: string; type: "avatar" | "avatar_image";
  mode: "single" | "multi"; quality?: "economy" | "advanced"; shots: AvatarVideoShot[];
};
export type AvatarVideoAudio = { id?: string; duration?: number; valid: boolean; url?: string; label?: string; revision?: number };
export type AvatarVideoPlan = {
  execution: "local" | "cloud"; operation?: CloudOperation; photo: boolean; economy: boolean;
  shots: AvatarVideoShot[]; audio: AvatarVideoAudio; available: boolean; reason: string;
};

/** The same input rules and operation choice apply to every video entry point. */
export function planAvatarVideo(input: {
  settings: AvatarVideoSettings; audio: AvatarVideoAudio; assets: ProductionAsset[];
  execution: "local" | "cloud"; capability?: ProductionCapability; cloud?: CloudContext | null;
  automaticTiming?: boolean;
}): AvatarVideoPlan {
  const { settings, audio, assets, execution, cloud, capability } = input;
  const avatar = assets.find(item => item.id === settings.avatarId);
  const photo = (avatar?.kind || settings.type) === "avatar_image";
  const operation = execution === "cloud" ? photo ? settings.quality === "advanced" ? "photo_avatar" : "economy_avatar" : videoAvatarOperation(cloud || null) : undefined;
  const economy = operation === "economy_avatar";
  const photoRule = cloud?.capabilities.operations.photo_avatar;
  const configuredLimit = Number(photoRule?.maxDurationSeconds);
  const photoLimit = photoRule?.segmentedGeneration === true && typeof photoRule.maxDurationSeconds === "number" && Number.isFinite(configuredLimit) && configuredLimit > 100 && configuredLimit <= 3600 ? configuredLimit : 100;
  const shots: AvatarVideoShot[] = execution === "cloud" || settings.mode === "single"
    ? [{ avatar_id: settings.avatarId, ...(audio.duration ? { duration: audio.duration } : {}) }]
    : settings.shots.map(shot => ({ ...shot }));
  let reason = "";
  if (!audio.valid) reason = audio.label || "请先选择当前可用的配音。";
  else if (audio.duration !== undefined && (!Number.isFinite(audio.duration) || audio.duration <= 0)) reason = "配音时长无效，请重新选择音频。";
  else if (!audio.duration && !input.automaticTiming) reason = "正在读取配音时长，请稍后重试。";
  else if (!shots.length || shots.length > 32) reason = "请选择 1 到 32 个镜头。";
  else if (shots.some(shot => !assets.some(asset => asset.id === shot.avatar_id && (execution === "cloud" ? asset.kind === "avatar" || asset.kind === "avatar_image" : asset.kind === "avatar")))) reason = "请选择可用的数字人形象。";
  else if (execution === "local" && photo && settings.mode === "single") reason = "本机生成需要视频形象，请选择视频数字人。";
  else if (execution === "local" && settings.mode === "multi" && capability?.multi_shot === false) reason = "当前生成方式暂不支持多镜头。";
  else if (audio.duration && shots.some(shot => !Number.isFinite(shot.duration) || Number(shot.duration) < .25)) reason = "每个镜头至少需要 0.25 秒，请调整镜头时长。";
  else if (audio.duration && Math.abs(shots.reduce((sum, shot) => sum + Number(shot.duration || 0), 0) - audio.duration) >= .05) reason = "镜头时长须与当前配音一致。";
  else if (!audio.duration && shots.some(shot => shot.duration !== undefined)) reason = "配音生成后将自动分配镜头时长，请重新配置镜头。";
  else if (photo && audio.duration && audio.duration > (economy ? 3600 : photoLimit)) reason = `当前配音为 ${audio.duration.toFixed(2)} 秒，所选图片数字人模式最长支持 ${economy ? "60 分钟" : `${photoLimit} 秒`} 配音。请缩短配音或选择其他生成方式。`;
  else if (execution === "cloud" && !cloudOperationReady(cloud || null, operation!)) reason = "当前数字人生成方式暂不可用，请选择其他方式或稍后重试。";
  else if (execution === "local" && !(capability?.available ?? capability?.configured)) reason = capability?.reason || capability?.message || "请先在制作设置中配置本机生成环境。";
  return { execution, operation, photo, economy, shots, audio: { ...audio }, available: !reason, reason };
}

export function distributeAvatarShots(shots: AvatarVideoShot[], duration?: number): AvatarVideoShot[] {
  if (!duration) return shots.map(shot => ({ avatar_id: shot.avatar_id }));
  const unit = Math.floor(duration / Math.max(1, shots.length) * 1000) / 1000;
  return shots.map((shot, index) => ({ avatar_id: shot.avatar_id, duration: index === shots.length - 1 ? Math.round((duration - unit * (shots.length - 1)) * 1000) / 1000 : unit }));
}
