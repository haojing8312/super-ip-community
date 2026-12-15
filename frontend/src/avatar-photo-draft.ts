import type { AvatarStyleCombination, AvatarStyleItem } from "./avatar-style-api";
export type PhotoGender = "preserve" | "male" | "female";
export type PhotoDraft = { version: 1; sourceId: string; ratio: string; gender: PhotoGender; sourcePose: "" | "seated" | "standing" | "identity"; poseMode: "preserve" | "recompose"; combinations: AvatarStyleCombination[] };
export const photoDraftKey = (owner: string) => `superip:avatar-photo-draft:v1:${encodeURIComponent(owner)}`;
function validItem(value: unknown): value is AvatarStyleItem | null {
  if (value === null) return true;
  if (!value || typeof value !== "object") return false;
  const item = value as AvatarStyleItem;
  return typeof item.id === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(item.id) && typeof item.name === "string" && item.name.length <= 150
    && Number.isSafeInteger(item.revision) && item.revision > 0 && typeof item.enabled === "boolean"
    && Array.isArray(item.industryIds) && Array.isArray(item.aspectRatios) && item.aspectRatios.every(r => typeof r === "string")
    && !!item.thumbnail && /^[a-f0-9]{64}$/.test(item.thumbnail.sha256) && !!item.reference && /^[a-f0-9]{64}$/.test(item.reference.sha256);
}
export function parsePhotoDraft(raw: string | null): PhotoDraft | null {
  if (!raw || raw.length > 200_000) return null;
  try {
    const v = JSON.parse(raw) as PhotoDraft;
    if (v.version !== 1 || typeof v.sourceId !== "string" || v.sourceId.length > 256 || !["16:9", "9:16"].includes(v.ratio)
      || !["preserve", "male", "female"].includes(v.gender) || !["", "seated", "standing", "identity"].includes(v.sourcePose)
      || !["preserve", "recompose"].includes(v.poseMode) || !Array.isArray(v.combinations) || !v.combinations.length || v.combinations.length > 6) return null;
    if (!v.combinations.every(c => c && typeof c.id === "string" && /^[A-Za-z0-9_-]{1,80}$/.test(c.id) && typeof c.prompt === "string" && Array.from(c.prompt.trim()).length <= 2000 && validItem(c.outfit) && validItem(c.scene))) return null;
    if (new Set(v.combinations.map(c => c.id)).size !== v.combinations.length) return null;
    return v;
  } catch { return null; }
}
