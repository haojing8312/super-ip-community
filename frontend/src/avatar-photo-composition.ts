import type { AvatarStyleItem } from "./avatar-style-api";

/** Scene metadata determines a new photo's composition, never the source photo's shape. */
export function photoSceneRatio(scene: AvatarStyleItem | null | undefined, fallback: string): string {
  if (!scene) return fallback;
  const poseRatio = scene.targetPose === "seated" ? "16:9" : scene.targetPose === "standing" ? "9:16" : undefined;
  if (poseRatio && (!scene.aspectRatios?.length || scene.aspectRatios.includes(poseRatio))) return poseRatio;
  return scene.aspectRatios?.find(value => value === "16:9" || value === "9:16") || fallback;
}

export function photoScenePose(ratio: string) {
  return { source_pose: "identity" as const, target_pose: ratio === "16:9" ? "seated" as const : "standing" as const, pose_mode: "recompose" as const };
}
