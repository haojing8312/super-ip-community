import { api } from "./api";
import type { ProductionAsset, ProductionMetadata } from "./production-api";
import type { ChannelRule, ChannelCopy } from "./channel-copy";
export type VideoFrameAsset = ProductionAsset & { at: number; frame_index: number; source_job_id: string; sha256: string; source_sha256: string };
export type FrameTimeline = { source_job_id: string; source_sha256: string; duration: number; count: number; index: number; at: number; global: {index:number;at:number;file_url:string}[]; nearby: {index:number;at:number;file_url:string}[] };
export type { ChannelCopy } from "./channel-copy";
export const channelNames: Record<string, string> = { douyin: "抖音", xiaohongshu: "小红书", wechat_channels: "视频号", bilibili: "B站", kuaishou: "快手" };
export const channelIcons: Record<string, string> = { douyin: "douyin", xiaohongshu: "xiaohongshu", wechat_channels: "wechat-channels", bilibili: "bilibili", kuaishou: "kuaishou" };
export type CoverSlot = { key: string; channel: string; name: string; width: number; height: number; ratio?:string; upload_hint?:string; rules_version?:string; recommended: boolean; job_id?: string; file_url?: string; ready: boolean; uploaded?: boolean };
export type CoverBatch = { id: string; business_number?: string; request_id: string; status: string; cancel_requested: boolean; created_at: string; updated_at?: string; operation?: "adapt"; background_asset_id?: string; items: { request_id: string; slots: string[]; job_id?: string; status: string; error?: { message: string } }[] };
export type TitleCoverState = {
  version: number; metadata_version: number; creation_id: string; revision: number; source_job_id?: string;
  source_key: string; channels: string[]; follow_title: boolean; cover_text: string; instruction: string; default_instruction?: string;
  metadata: ProductionMetadata; adopted_candidates?: string[]; channel_metadata?: Record<string, ChannelCopy>; history: { metadata: ProductionMetadata; at: string }[];
  channel_rules?: Record<string, ChannelRule>;
  undo_metadata?: ProductionMetadata | null; person_mode?: "auto" | "selected" | "none"; person_asset_id?: string; default_person_asset_id?: string; linked_person_asset_id?: string; previous_selected?: Record<string, string>;
  selected: Record<string, string>; channel_instructions?: Record<string, string>; channel_texts?: Record<string, string>; slots: CoverSlot[]; batches: CoverBatch[]; ready: boolean; publish_channels: string[];
};
export type CoverBatchInput = { request_id: string; expected_version: number; source_job_id: string; mode: "missing" | "regenerate"; engine: "codebuddy" | "local"; slots: string[]; reference: boolean; confirmed_calls?: number; plan_only?: boolean; background_asset_id?: string; channel_instruction?: string; channel_text?: string };
const send = (method: string, body: unknown) => ({ method, body: JSON.stringify(body) });
export function createTitleCoverApi(base = "/production") {
const path = (id: string) => `${base}/projects/${encodeURIComponent(id)}`;
return {
  get: (id: string) => api<TitleCoverState>(path(id) + "/title-cover"),
  save: (id: string, value: { expected_version: number; expected_metadata_version: number; expected_source_job_id?: string; creation_id: string; revision: number; channels: string[]; metadata: ProductionMetadata; follow_title: boolean; cover_text: string; instruction: string; channel_metadata?: Record<string, ChannelCopy>; candidate_job_id?: string; undo_metadata?: ProductionMetadata | null; person_mode?: "auto" | "selected" | "none"; person_asset_id?: string; default_person?: boolean }) => api<TitleCoverState>(path(id) + "/title-cover", send("PUT", value)),
  batch: (id: string, value: CoverBatchInput) => api<{ batch: CoverBatch }>(path(id) + "/cover-batches", send("POST", value)),
  plan: (id: string, value: CoverBatchInput) => api<{ plan: { calls: number; items: { slots: string[]; width: number; height: number }[] } }>(path(id) + "/cover-batches", send("POST", { ...value, plan_only: true })),
  stop: (id: string) => api<{ batch: CoverBatch }>(`${base}/cover-batches/${encodeURIComponent(id)}/stop`, send("POST", {})),
  select: (id: string, expected_version: number, slot: string, job_id: string) => api<TitleCoverState>(path(id) + "/title-cover/select", send("POST", { expected_version, slot, job_id })),
  exportUrl: (id: string) => `/api${path(id)}/title-cover/export-unified`,
  videoUrl: (id: string) => `/api${path(id)}/title-cover/video`,
  frame: (id: string, value: { expected_version: number; source_job_id: string; at: number; frame_index?: number }) => api<{ asset: VideoFrameAsset }>(path(id) + "/title-cover/frame", send("POST", value)),
  frames: (id:string, source:string, position:{at?:number;frame_index?:number}) => api<FrameTimeline>(path(id)+"/title-cover/frames?"+new URLSearchParams({source_job_id:source,...Object.fromEntries(Object.entries(position).map(([k,v])=>[k,String(v)]))})),
  selectFinal: (id:string,value:{expected_version:number;source_job_id:string;cover_job_id:string}) => api<TitleCoverState>(path(id)+"/title-cover/final-select",send('POST',value)),
  delivery: (id:string, value:{expected_version:number;source_job_id:string;cover_job_id:string;intro_seconds:number}) => api<{file_url:string;intro_seconds:number;preview_url?:string}>(path(id)+"/title-cover/delivery",{...send("POST",value),signal:AbortSignal.timeout(1800000)}),
  restore: (id: string, expected_version: number, slot: string) => api<TitleCoverState>(path(id) + "/title-cover/restore", send("POST", { expected_version, slot })),
};
}
export const titleCoverApi = createTitleCoverApi();
export type TitleCoverApi = ReturnType<typeof createTitleCoverApi>;
