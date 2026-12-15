import { useState } from "react";
import { api } from "./api";

export type Moderation = { state?: string; visibility?: string; reason?: string; checked_at?: string; read_error?: string | null };
export type Handoff = { phase?: string; exposed?: boolean; error?: string | null; notices?: string[];
  preparation?: Record<string, string>; declaration?: { choice: string; state: string; label?: string };
  candidate?: { status: string; work_id?: string; error?: string | { message?: string } } };
type Target = { id: string; platform: string; status: string; title: string; body: string; work_id?: string;
  option: Record<string, string | number | boolean>; handoff?: Handoff; moderation?: Moderation;
  manual_record?: {plan_id:string;state:string;confirmed_at?:string} };

const states: Record<string, string> = { pending: "审核中", approved: "审核通过", rejected: "审核未通过", restricted: "展示受限", removed: "已移除" };
const visibility: Record<string, string> = { public: "所有人可见", private: "仅自己可见", friends: "好友可见", restricted: "他人不可查看", unavailable: "不可查看", unknown: "可见范围待核对" };

export function PublishModeration({ value }: { value?: Moderation }) {
  if (!value) return null;
  return <div className="publish-action-required" aria-label="当前审核状态">
    <strong>{states[value.state || ""] || "审核状态待核对"}{value.visibility && ` · ${visibility[value.visibility] || "可见范围待核对"}`}</strong>
    {value.reason && <p>{value.reason}</p>}
    {value.checked_at && <small>上次核对：{new Date(value.checked_at).toLocaleString("zh-CN", { hour12: false })}</small>}
    {value.read_error && <p role="status">{value.read_error}</p>}
  </div>;
}

export default function PublishOfficialHandoff({ batchId, version, snapshotHash, target, mediaReleased, onChanged, onError }: {
  batchId: string; version: number; snapshotHash: string; target: Target; mediaReleased?: boolean;
  onChanged: () => void; onError: (error: unknown) => void;
}) {
  const [busy, setBusy] = useState(false);
  if (!["douyin", "wxSph", "xhs", "kuaishou", "bilibili"].includes(target.platform)) return null;
  const adopt = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await api<{plan:{id:string}}>(`/manual-publishing/legacy/${encodeURIComponent(batchId)}/${encodeURIComponent(target.id)}/adopt`, {method:'POST'});
      window.dispatchEvent(new CustomEvent('superip-manual-open-plan', {detail:result.plan.id}));
    } catch(error) { onError(error); }
    finally { setBusy(false); }
  };
  return <section className="publish-action-required" aria-label="官方页面发布">
    <p>这是旧版发布记录。新版使用人工发布清单，原状态与平台证据会保留。</p>
    {target.manual_record&&<p>{target.manual_record.state==='confirmed_by_user'?'本条已由你确认发布。之前的状态保留在历史记录中。':'本条已转入人工发布清单，可继续处理。'}</p>}
    <button type="button" className="primary" disabled={busy} onClick={()=>void adopt()}>{busy?'正在打开清单…':'转入人工清单／登记实际发布结果'}</button>
    {target.work_id && <p>原记录作品编号：{target.work_id}</p>}
    {target.handoff?.error && <p>原记录提示：{target.handoff.error}</p>}
    <p>转入清单后可取用素材、在官方页面操作并登记实际结果。原记录不会被覆盖，也不会自动重新发表。</p>
  </section>;
}
