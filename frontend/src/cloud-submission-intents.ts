import type { CloudOperation } from "./cloud-media-api";
import type { ProductionStartInput } from "./production-api";

export type CloudLocalIntent = { request_id: string; quote_id: string; accepted_points: string | number; operation: CloudOperation; production_payload?: ProductionStartInput };
const prefix = (accountId: string) => `superip.cloud-intent.v1:${encodeURIComponent(accountId)}:`;
const keyFor = (accountId: string, requestId: string) => prefix(accountId) + encodeURIComponent(requestId);
export function readCloudIntents(accountId: string): CloudLocalIntent[] {
  if (!accountId) throw new Error("无法确认当前账号，请刷新后继续。");
  try {
    const items: CloudLocalIntent[] = [];
    for (let index = 0; index < window.localStorage.length; index++) {
      const key = window.localStorage.key(index);
      if (!key?.startsWith(prefix(accountId))) continue;
      const value = JSON.parse(window.localStorage.getItem(key) || "null") as CloudLocalIntent;
      if (!value || typeof value.request_id !== "string" || !value.request_id || typeof value.quote_id !== "string" || !value.quote_id || !["voice_clone", "tts", "lip_sync", "photo_avatar", "economy_avatar"].includes(value.operation) || !["number", "string"].includes(typeof value.accepted_points) || !Number.isFinite(Number(value.accepted_points)) || Number(value.accepted_points) < 0 || key !== keyFor(accountId, value.request_id)) throw new Error("invalid intent");
      if (value.production_payload && (value.production_payload.request_id !== value.request_id || typeof value.production_payload.project_id !== "string" || !["narration", "avatar"].includes(value.production_payload.kind) || value.production_payload.options?.execution !== "cloud" || value.production_payload.options.quote_id !== value.quote_id || value.production_payload.options.accepted_points !== value.accepted_points)) throw new Error("invalid production intent");
      items.push(value);
    }
    return items;
  } catch { throw new Error("本机原提交记录读取失败，已暂停新的付费生成。请先恢复本机存储后刷新。"); }
}
export function productionCloudIntent(payload: ProductionStartInput, photo = false, economy = false): CloudLocalIntent {
  const quoteId = payload.options.quote_id;
  const points = payload.options.accepted_points;
  if (typeof quoteId !== "string" || !quoteId || typeof points !== "string" && typeof points !== "number") throw new Error("原提交缺少已确认报价，请重新核对原提交。");
  return { request_id: payload.request_id, quote_id: quoteId, accepted_points: points, operation: payload.kind === "avatar" ? economy ? "economy_avatar" : photo ? "photo_avatar" : "lip_sync" : "tts", production_payload: structuredClone(payload) };
}
export function saveCloudIntent(accountId: string, intent: CloudLocalIntent) {
  try {
    if (readCloudIntents(accountId).some(item => item.request_id !== intent.request_id)) throw new Error("another pending intent");
    const key = keyFor(accountId, intent.request_id);
    const raw = JSON.stringify(intent);
    const existing = window.localStorage.getItem(key);
    if (existing !== null && existing !== raw) throw new Error("intent conflict");
    window.localStorage.setItem(key, raw);
    if (window.localStorage.getItem(key) !== raw || readCloudIntents(accountId).some(item => item.request_id !== intent.request_id)) throw new Error("intent write not durable");
  } catch { throw new Error("原提交记录未能保存在本机，已停止生成。请核对已有提交或处理本机存储后再继续。"); }
}
export function clearCloudIntent(accountId: string, requestId: string) {
  try {
    const key = keyFor(accountId, requestId);
    window.localStorage.removeItem(key);
    if (window.localStorage.getItem(key) !== null) throw new Error("intent not removed");
  } catch { throw new Error("原任务已核对，但本机恢复记录无法清理。请处理本机存储后再次核对原提交。"); }
}
