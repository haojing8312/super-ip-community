// Only identifiers are persisted. The backend remains authoritative for consent, inputs and charges.
const prefix = (accountId: string) => `superip.avatar-scene-intent.v1:${encodeURIComponent(accountId)}:`;
const keyFor = (accountId: string, batchId: string) => prefix(accountId) + encodeURIComponent(batchId);
export function readAvatarSceneIntents(accountId: string): string[] {
  if (!accountId) throw new Error("无法确认当前账号，请刷新后继续。");
  try {
    const items: string[] = [];
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index);
      if (!key?.startsWith(prefix(accountId))) continue;
      const batchId = localStorage.getItem(key);
      if (!batchId || key !== keyFor(accountId, batchId)) throw new Error("invalid intent");
      items.push(batchId);
    }
    return items;
  } catch { throw new Error("本机原提交记录读取失败，已暂停新的付费生成。请先恢复本机存储后刷新。"); }
}
export function saveAvatarSceneIntent(accountId: string, batchId: string) {
  try {
    if (!batchId || readAvatarSceneIntents(accountId).some(id => id !== batchId)) throw new Error("another pending intent");
    const key = keyFor(accountId, batchId);
    localStorage.setItem(key, batchId);
    if (localStorage.getItem(key) !== batchId || readAvatarSceneIntents(accountId).some(id => id !== batchId)) throw new Error("intent not durable");
  } catch { throw new Error("原提交记录未能保存在本机，已停止生成。请核对已有提交或处理本机存储后再继续。"); }
}
export function clearAvatarSceneIntent(accountId: string, batchId: string) {
  try {
    const key = keyFor(accountId, batchId);
    localStorage.removeItem(key);
    if (localStorage.getItem(key) !== null) throw new Error("intent not removed");
  } catch { throw new Error("原任务已核对，但本机恢复记录无法清理。请处理本机存储后再次查看原任务。"); }
}
export const avatarSceneIntentStorageKey = (key: string | null, accountId: string) => Boolean(key?.startsWith(prefix(accountId)));
