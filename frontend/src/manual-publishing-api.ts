import { api, ApiError } from './api';
export function occupiedSurface(error:unknown):string {
  const details=error instanceof ApiError?error.details:null;
  return details&&typeof details==='object'&&'surface_id' in details&&typeof details.surface_id==='string'?details.surface_id:'';
}
export type ManualAccount = { id: string; platform: string; nickname: string; identity_source: string; official_url?: string; avatar?: string | null };
export type AnalyticsAccount = ManualAccount & {platform: 'douyin' | 'xhs' | 'bilibili' | 'wxSph' | 'kuaishou'};
export function supportsAccountAnalytics(account:ManualAccount): account is AnalyticsAccount {
  return ['douyin','xhs','wxSph','bilibili','kuaishou'].includes(account.platform);
}
export type ManualCover = {key:string;name:string;width:number;height:number;ratio:string;upload_hint:string;file_url:string;file_name?:string;directory_label?:string;adapted?:boolean;rules_version:string};
export type ManualSurface = { id: string; surface_id: string; plan_id: string; target_id: string; state: string; generation: string; command_id: string; label?:string; platform?:string; account_id?:string };
export type ManualCopySource = { kind: 'production' | 'preparation'; project_id: string; job_id: string };
export type ManualCopy = { title: string; body: string; short_title: string; tags?: string[] };
export type ManualCopyDraft = Partial<ManualCopy> & { empty_title_fields?: ('title' | 'short_title')[] };
export type ManualCopyGuidance = { title_count: number | null; title_min: number | null; title_max: number | null;
  tag_count: number; tag_max: number | null; issues: string[]; copy_tags?: string[] };
export type ManualTarget = ManualCopy & { id: string; platform: string; platform_name: string; account_name: string; account_id: string;
  state: string; revision: number; snapshot_id: string; copy_guidance?: ManualCopyGuidance | null;
  cover_url?: string; covers?:ManualCover[]; cover_rules_version?:string; official_url?: string; work_link: string; surface?: ManualSurface; confirmed_at?: string; legacy_evidence?: Record<string, unknown> };
export type ManualPlan = { id: string; title: string; body: string; state: string; revision: number; snapshot_id: string;
  preview_url: string; created_at: string; targets: ManualTarget[]; counts: Record<string, number>;
  events?: { target_id: string; kind: string; created_at: string; payload: { state?: string } }[] };
export const platformNames: Record<string,string> = {douyin:'抖音',wxSph:'视频号',xhs:'小红书',bilibili:'B站',kuaishou:'快手'};
export const platformIcons: Record<string,string> = {douyin:'douyin',wxSph:'wechat-channels',xhs:'xiaohongshu',bilibili:'bilibili',kuaishou:'kuaishou'};
export const manualLabels: Record<string,string> = {pending:'待发布',deferred:'已暂缓',scheduled_by_user:'官网定时待核对',confirmed_by_user:'用户确认已发布',skipped_by_user:'已跳过'};
export const canEditManualCopy = (target: ManualTarget) => target.state === 'pending' || target.state === 'deferred';
export const manualApi = {
  pages: () => api<{items:ManualSurface[]}>('/manual-publishing/surfaces'),
  page: (id:string) => api<{surface:ManualSurface}>(`/manual-publishing/surfaces/${encodeURIComponent(id)}`),
  accounts: (signal?:AbortSignal) => api<{items:ManualAccount[];browser_available:boolean}>('/manual-publishing/accounts',{signal}),
  get: (id:string) => api<{plan:ManualPlan}>(`/manual-publishing/plans/${encodeURIComponent(id)}`),
  list: (offset=0) => api<{items:ManualPlan[];total:number}>(`/manual-publishing/plans?limit=50&offset=${offset}`),
  action: (plan:ManualPlan,target:ManualTarget,action:string,extra:Record<string,unknown>={},requestId=crypto.randomUUID()) =>
    api<{plan:ManualPlan}>(`/manual-publishing/plans/${encodeURIComponent(plan.id)}/targets/${encodeURIComponent(target.id)}/${action}`, {
      method:'POST',body:JSON.stringify({request_id:requestId,expected_revision:target.revision,snapshot_id:target.snapshot_id,...extra})}),
  previewCopy: (plan:ManualPlan,target:ManualTarget,draft:ManualCopyDraft,organize:boolean,signal?:AbortSignal) =>
    api<{copy:ManualCopy & {copy_guidance:ManualCopyGuidance}}>(`/manual-publishing/plans/${encodeURIComponent(plan.id)}/targets/${encodeURIComponent(target.id)}/copy-preview`, {
      method:'POST',signal,body:JSON.stringify({request_id:crypto.randomUUID(),expected_revision:target.revision,snapshot_id:target.snapshot_id,organize,...draft})}),
  open: (plan:ManualPlan,target:ManualTarget) => api<{surface:ManualSurface}>(`/manual-publishing/plans/${encodeURIComponent(plan.id)}/targets/${encodeURIComponent(target.id)}/open`, {
    method:'POST',body:JSON.stringify({request_id:crypto.randomUUID(),expected_revision:target.revision,snapshot_id:target.snapshot_id})}),
  surface: (id:string,command:string,confirm=false) => api<{surface:ManualSurface}>(`/manual-publishing/surfaces/${encodeURIComponent(id)}`,{
    method:'POST',body:JSON.stringify({command,confirm})}),
};

export function manualPagesChanged() { window.dispatchEvent(new Event('superip-manual-pages-changed')); }

export async function closeManualPage(id:string):Promise<void> {
  let result=await manualApi.surface(id,'end',true);
  manualPagesChanged();
  const deadline=Date.now()+10000;
  while(result.surface.state!=='closed') {
    if(['load_error','failed'].includes(result.surface.state)) throw new Error('网页尚未关闭，账号登录资料和原页面已保留。请回到原网页后重试。');
    if(Date.now()>=deadline) throw new Error('关闭请求已发送，网页尚未确认关闭。请查看已打开网页后继续。');
    await new Promise(resolve=>window.setTimeout(resolve,200));
    result=await manualApi.page(id);
  }
  manualPagesChanged();
}

export const parseManualTags = (text:string) => [...new Set(text.split(/[#＃,，\n]/u.test(text)?/[#＃,，\n]+/u:/\s+/u).map(t=>t.trim()).filter(Boolean))];
export const formatManualTags = (tags:string[]) => [...new Set(tags.map(t=>t.replace(/^[#＃]+/u,'').trim()).filter(Boolean))].map(t=>'#'+t).join(' ');
