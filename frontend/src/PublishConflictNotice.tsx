import { ApiError } from "./api";

export type PublishConflict = { batch_id: string; target_id: string; platform: string; account_name: string; status: string; created_at: string };
const names: Record<string,string> = { douyin: "抖音", xhs: "小红书", wxSph: "视频号" };
export const creatorManagementUrl = (platform: string) => ({ douyin: "https://creator.douyin.com/creator-micro/content/manage", xhs: "https://creator.xiaohongshu.com/new/note-manager", wxSph: "https://channels.weixin.qq.com/platform/post/list" } as Record<string,string>)[platform];
export function conflictsFromError(error: unknown): PublishConflict[] {
  if (!(error instanceof ApiError) || !["duplicate_video_pending", "duplicate_content_published"].includes(error.code)) return [];
  const details = error.details as { conflicts?: unknown } | undefined;
  if (!Array.isArray(details?.conflicts)) return [];
  return details.conflicts.filter((value): value is PublishConflict => !!value && typeof value === "object"
    && ["batch_id", "target_id", "platform", "account_name", "status", "created_at"].every(key => typeof value[key] === "string"));
}
export default function PublishConflictNotice({ conflicts, onOpenRecord }: { conflicts: PublishConflict[]; onOpenRecord: (id: string) => void }) {
  return <div className="publish-conflicts" role="alert">{conflicts.map(item => <article key={`${item.batch_id}:${item.target_id}`}>
    <strong>{names[item.platform] || item.platform} · {item.account_name}</strong>
    <p>{item.status === "published" ? "相同视频和内容已经发布。" : item.status === "unknown" ? "之前已尝试提交，但平台没有返回明确结果。" : "相同视频仍在提交或平台处理中。"}</p>
    <p>{item.status === "unknown" ? "先查看原记录并在平台核对；如没有发布、审核中或定时作品，可在原记录确认未发布后重新准备。" : item.status === "published" ? "请查看原作品，避免重复发表。" : "请等待原记录更新，暂不重复提交。"}</p>
    <button type="button" className="secondary" onClick={() => onOpenRecord(item.batch_id)}>查看原发布记录</button>
    {creatorManagementUrl(item.platform) && <a href={creatorManagementUrl(item.platform)} target="_blank" rel="noreferrer">打开{names[item.platform]}作品管理 ↗</a>}
  </article>)}</div>;
}
