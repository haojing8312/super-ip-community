export type PublishCoverReference = { id: string; name: string };
type SavedCover = PublishCoverReference & { owner: string; scope: string; blob: Blob };
const databaseName = "superip-publish-draft-assets-v1";
let opening: Promise<IDBDatabase> | undefined;
function database() {
  if (!opening) opening = new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(databaseName, 1);
    request.onupgradeneeded = () => request.result.createObjectStore("covers", { keyPath: "id" });
    request.onsuccess = () => { request.result.onversionchange = () => { request.result.close(); opening = undefined; }; resolve(request.result); };
    request.onerror = () => { opening = undefined; reject(new Error("封面未能保存在本机，请检查可用空间后重试。")); };
  });
  return opening;
}
export function isPublishCoverReference(value: unknown): value is PublishCoverReference {
  return !!value && typeof value === "object" && typeof (value as PublishCoverReference).id === "string" && /^[a-f0-9-]{36}$/.test((value as PublishCoverReference).id) && typeof (value as PublishCoverReference).name === "string";
}
export async function savePublishCover(owner: string, scope: string, cover: { dataUrl: string; name: string }): Promise<PublishCoverReference> {
  if (!/^data:image\/(png|jpeg);base64,/.test(cover.dataUrl)) throw new Error("封面图片无效，请重新选择。");
  const response = await fetch(cover.dataUrl);
  const blob = await response.blob();
  if (!["image/png", "image/jpeg"].includes(blob.type) || !blob.size || blob.size > 10 * 1024 * 1024) throw new Error("封面图片无效，请重新选择。");
  const value: SavedCover = { id: crypto.randomUUID(), owner, scope, name: cover.name, blob };
  const db = await database();
  await new Promise<void>((resolve, reject) => {
    const transaction = db.transaction("covers", "readwrite");
    transaction.objectStore("covers").add(value);
    transaction.oncomplete = () => resolve();
    transaction.onabort = transaction.onerror = () => reject(new Error("封面未能保存在本机，当前选择已保留，请检查空间后重试。"));
  });
  return { id: value.id, name: value.name };
}
export async function readPublishCover(owner: string, scope: string, reference: PublishCoverReference): Promise<{ dataUrl: string; name: string }> {
  const db = await database();
  const value = await new Promise<SavedCover | undefined>((resolve, reject) => {
    const request = db.transaction("covers", "readonly").objectStore("covers").get(reference.id);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(new Error("无法读取已保存的封面，请重试。"));
  });
  if (!value || value.owner !== owner || value.scope !== scope || !(value.blob instanceof Blob)) throw new Error("已保存的封面暂不可用，请重新选择图片。");
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader(); reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error("已保存的封面无法读取，请重新选择图片。")); reader.readAsDataURL(value.blob);
  });
  return { dataUrl, name: value.name };
}
export function localScheduleValue(instant?: string) {
  if (!instant) return "";
  const date = new Date(instant);
  if (!Number.isFinite(date.getTime())) return "";
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
