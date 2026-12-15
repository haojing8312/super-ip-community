import { api, ApiError } from "./api";

export type AvatarStyleFile = { fileId: string; sha256: string; size: number; mime: string; localUrl?: string };
export type AvatarStyleItem = {
  id: string; name: string; revision: number; industryIds: string[]; sortOrder: number; enabled: boolean;
  description: string; thumbnail: AvatarStyleFile; reference: AvatarStyleFile; aspectRatios?: string[];
  targetPose?: "seated" | "standing"; framing?: string; layoutNote?: string; personal?: boolean; referenceKind?: "outfit" | "scene";
  outfitCategory?: "male" | "female" | "unisex" | "unclassified"; outfitGroupId?: string; outfitParts?: string;
  styleTags?: string[]; seasons?: string[]; themeId?: string; themeName?: string;
};
export type AvatarStyleCatalog = {
  schemaVersion: number; revision: number; tenantId: string;
  generationModelCode?: string; portraitPolicyVersion?: number; allowPersonalBackgrounds?: boolean;
  industries: { id: string; name: string; sortOrder: number; enabled: boolean }[];
  outfits: AvatarStyleItem[]; scenes: AvatarStyleItem[];
  recommendations: { id: string; name: string; industryId: string; outfitId: string | null; sceneId: string | null; sortOrder: number; enabled: boolean }[];
};
export type AvatarStyleState = { catalog: AvatarStyleCatalog | null; state: "ready" | "stale" | "empty" | "refreshing"; last_checked_at?: string; error?: string | { message?: string } };
export type AvatarStyleCombination = { id: string; outfit: AvatarStyleItem | null; scene: AvatarStyleItem | null; prompt: string };
export const avatarStylePromptLimit = 2000;
const promptIssue = (prompt: string) => Array.from(prompt.trim()).length > avatarStylePromptLimit ? `补充要求最多 ${avatarStylePromptLimit} 个字符，请精简后再生成。` : "";

export const avatarStyleApi = {
  catalog: () => api<AvatarStyleState>("/avatar-style/catalog"),
  refresh: () => api<AvatarStyleState>("/avatar-style/catalog/refresh", { method: "POST", body: "{}" }),
};
// Thumbnail URLs stay on the authenticated local file route, never arbitrary manifest URLs.
export const avatarStyleImageUrl = (item: AvatarStyleItem) => /^[a-f0-9]{64}$/i.test(item.thumbnail.sha256)
  ? `/api/avatar-style/${item.personal ? item.referenceKind === "outfit" ? "outfits/" : "backgrounds/" : ""}files/${item.thumbnail.sha256.toLowerCase()}` : "";
export const avatarStyleName = (combination: AvatarStyleCombination) => `${combination.outfit?.name || "原衣服"} · ${combination.scene?.name || "原场景"}`;
export function avatarStyleChoices(items: AvatarStyleItem[], industry: string, all: boolean) {
  return items.filter(item => item.enabled && (all || !industry || !item.industryIds.length || item.industryIds.includes(industry)))
    .sort((a, b) => a.sortOrder - b.sortOrder || a.name.localeCompare(b.name, "zh-CN"));
}
export function avatarStyleIssue(combination: AvatarStyleCombination, catalog: AvatarStyleCatalog | null, ratio: string,
  options: { personalItems?: AvatarStyleItem[]; personalOutfits?: AvatarStyleItem[]; targetPose?: "seated" | "standing"; allowPoseChange?: boolean } = {}): string {
  if (!catalog) return "暂时无法加载衣服和场景，请联网后重试。";
  if (promptIssue(combination.prompt)) return promptIssue(combination.prompt);
  for (const [selected, available] of [[combination.outfit, combination.outfit?.personal ? options.personalOutfits || [] : catalog.outfits], [combination.scene, combination.scene?.personal ? options.personalItems || [] : catalog.scenes]] as const) {
    if (!selected) continue;
    const current = available.find(item => item.id === selected.id && item.enabled);
    if (!current) return `${selected.name}已下架，请重新选择。`;
    if (current.revision !== selected.revision) return `${selected.name}已更新，请重新选择确认。`;
    if (current.aspectRatios?.length && !current.aspectRatios.includes(ratio)) return `${selected.name}不支持所选画幅，请重新选择。`;
    if (current.targetPose && options.targetPose && current.targetPose !== options.targetPose) return `${selected.name}不适合当前口播姿态，请重新选择。`;
  }
  return !combination.outfit && !combination.scene && !combination.prompt.trim() && !options.allowPoseChange ? "衣服和场景均保留原样，可直接使用原照片；也可以选择新的衣服或场景。" : "";
}
export const avatarStyleQuoteItems = (combinations: AvatarStyleCombination[]) => combinations.map(combination => {
  const issue = promptIssue(combination.prompt);
  if (issue) throw new Error(issue);
  return {
    id: combination.id, name: Array.from(avatarStyleName(combination)).slice(0, 150).join(""), prompt: combination.prompt.trim(),
    outfit_id: combination.outfit?.personal ? null : combination.outfit?.id ?? null, outfit_revision: combination.outfit?.personal ? null : combination.outfit?.revision ?? null,
    ...(combination.outfit?.personal ? { personal_outfit_id: combination.outfit.id, personal_outfit_revision: combination.outfit.revision } : {}),
    scene_id: combination.scene?.personal ? null : combination.scene?.id ?? null,
    scene_revision: combination.scene?.personal ? null : combination.scene?.revision ?? null,
    ...(combination.scene?.personal ? { personal_scene_id: combination.scene.id, personal_scene_revision: combination.scene.revision } : {}),
  };
});

export const avatarBackgroundApi = {
  catalog: () => api<AvatarStyleState>("/avatar-style/backgrounds"),
  refresh: () => api<AvatarStyleState>("/avatar-style/backgrounds/refresh", { method: "POST", body: "{}" }),
  rename: (item: AvatarStyleItem, name: string) => api<AvatarStyleState>(`/avatar-style/backgrounds/${encodeURIComponent(item.id)}`, { method: "PATCH", headers: { "If-Match": String(item.revision) }, body: JSON.stringify({ name }) }),
  remove: (item: AvatarStyleItem) => api<AvatarStyleState>(`/avatar-style/backgrounds/${encodeURIComponent(item.id)}`, { method: "DELETE", headers: { "If-Match": String(item.revision) } }),
  upload: async (file: File, name: string, ratio: string, requestId: string, expectedUserId: string, signal?: AbortSignal) => {
    const form = new FormData(); form.set("file", file); form.set("name", name); form.set("aspect_ratio", ratio); form.set("request_id", requestId); form.set("expected_user_id", expectedUserId);
    let response: Response;
    try { response = await fetch("/api/avatar-style/backgrounds", { method: "POST", credentials: "same-origin", body: form, signal }); }
    catch { throw new ApiError(0, "background_request_uncertain", "背景上传结果暂未确认，请先刷新列表；重试会沿用原上传编号。"); }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new ApiError(response.status, body.error?.code || "background_upload_failed", body.error?.message || "背景上传失败，请重试。");
    return body as { item: AvatarStyleItem; library: AvatarStyleState };
  },
};

export const avatarOutfitApi = {
  catalog: () => api<AvatarStyleState>("/avatar-style/outfits"),
  refresh: () => api<AvatarStyleState>("/avatar-style/outfits/refresh", { method: "POST", body: "{}" }),
  rename: (item: AvatarStyleItem, name: string) => api<AvatarStyleState>(`/avatar-style/outfits/${encodeURIComponent(item.id)}`, { method: "PATCH", headers: { "If-Match": String(item.revision) }, body: JSON.stringify({ name }) }),
  remove: (item: AvatarStyleItem) => api<AvatarStyleState>(`/avatar-style/outfits/${encodeURIComponent(item.id)}`, { method: "DELETE", headers: { "If-Match": String(item.revision) } }),
  upload: async (file: File, name: string, ratio: string, requestId: string, expectedUserId: string, signal?: AbortSignal) => {
    const form = new FormData(); form.set("file", file); form.set("name", name); form.set("aspect_ratio", ratio); form.set("request_id", requestId); form.set("expected_user_id", expectedUserId);
    let response: Response;
    try { response = await fetch("/api/avatar-style/outfits", { method: "POST", credentials: "same-origin", body: form, signal }); }
    catch { throw new ApiError(0, "outfit_request_uncertain", "服装上传结果暂未确认，请先刷新列表；重试会沿用原上传编号。"); }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new ApiError(response.status, body.error?.code || "outfit_upload_failed", body.error?.message || "服装上传失败，请重试。");
    return body as { item: AvatarStyleItem; library: AvatarStyleState };
  },
};
