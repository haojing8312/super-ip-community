import { api, ApiError } from "./api";
import type { WorkflowExecution, WorkflowExecutionSummary } from "./workflow-execution-api";

export type ContentStage = "draft" | "ready" | "published" | "archived";
export type ContentSource = "workbench" | "imported" | "ledger" | "manual";
export type ContentItem = {
  workflow_business_number?: string | null; workflow_preview?: import("./workflow-workspace-api").WorkflowPreview | null;
  execution?: WorkflowExecution | null;
  id: string; version: number; title: string; format: "video" | "article" | "script";
  topic: string; direction: string; body: string; tags: string[]; source: ContentSource; stage: ContentStage;
  creation_id: string | null; current_media_job_id: string | null; media_url: string | null; cover_url: string | null;
  covers?: Partial<Record<"portrait" | "landscape", string>>;
  created_at: string; updated_at: string; publication_count: number; metric_count: number;
  source_issues?: { source: string; source_id: string; code: string; message: string }[];
};
export type ContentVersion = {
  id: string; number: number; title: string; body: string; tags: string[]; media_job_id: string | null;
  media_url: string | null; cover_url: string | null; created_at: string;
};
export const metricNames = {
  play_count: "播放", like_count: "点赞", comment_count: "评论", collect_count: "收藏",
  share_count: "分享", follower_count: "作品带来关注",
} as const;
export type MetricKey = keyof typeof metricNames;
export type ContentMetrics = Record<MetricKey, number | null>;
export type ContentPublication = {
  id: string; content_id: string; platform: string; account_name: string; account_id: string | null;
  confirmation_source?: "user_confirmation"; platform_verification?: "unverified"; confirmed_at?: string | null;
  source: "workbench" | "manual"; status: string; published_at: string | null; work_url: string | null;
  work_id: string | null; media_job_id: string | null; content_version_id?: string | null; cover_url?: string | null;
  title: string; body: string; tags: string[]; latest_metrics: ContentMetrics | null; latest_observed_at: string | null;
};
export type ContentSnapshot = {
  id: string; publication_id: string; observed_at: string; collected_at: string;
  source: string; source_note: string; metrics: ContentMetrics;
};
export type ContentComment = { id: string; publication_id: string; author: string; text: string; observed_at: string; source_note: string };
export type ReviewAction = { id: string; title: string; creation_id: string; status: string; suggestion_id?: string | null };
export type ContentDetail = {
  item: ContentItem; versions: ContentVersion[]; publications: ContentPublication[];
  snapshots: ContentSnapshot[]; comments: ContentComment[]; actions: ReviewAction[];
};
export type ContentSummary = { total: number; ready: number; published: number; needs_data: number };
export type ContentList = { items: (Omit<ContentItem, "execution"> & { execution?: WorkflowExecutionSummary | null })[]; total: number; limit: number; offset: number; summary: ContentSummary };
export type ContentReview = {
  id: string; period: "weekly" | "monthly"; start: string; end: string; created_at: string;
  coverage: { content_count: number; publication_count: number; publications_with_data: number; missing_data_count: number };
  source_counts?: {ledger_records:number;unconfirmed_records:number;auto_works:number;matched_works:number;account_only:number;duplicate_receipts:number;unidentified_works?:number};
  platforms: { account_work_count?:number;first_observed_at?:string; delta_reasons?:Partial<Record<MetricKey,Record<string,number>>>; platform: string; account_name: string; publication_count: number; with_data_count: number; metrics: ContentMetrics; delta_metrics: ContentMetrics; metric_coverage?: Record<MetricKey, number> }[];
  top_contents: { content_id: string|null; account_id?:string|null;work_id?:string|null; title: string; platform: string; account_name: string; publication_id: string; metrics: ContentMetrics; observed_at: string }[];
  suggestions: { id: string; title: string; reason: string; dimension: string; evidence_ids: string[] }[];
  limitations: string[]; actions: ReviewAction[];
};
export type ReviewSummary = Pick<ContentReview, "id" | "period" | "start" | "end" | "created_at"> & { coverage?: ContentReview["coverage"] };
type ContentInput = Pick<ContentItem, "title" | "format" | "topic" | "direction" | "body" | "tags">;
type ContentEdit = Pick<ContentItem, "title" | "topic" | "direction" | "body" | "tags" | "stage">;
type ImportInput = Omit<ContentInput, "format"> & { request_id: string; file: File; cover?: File | null; portraitCover?: File | null; landscapeCover?: File | null; content_id?: string; archive_only?: boolean; recording_version?:number; recording_revision?:number };
export type PrepareRun = { id: string; title?: string; business_number: string; original_filename?: string; status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted"; stage: string; result: PreparedVideo | null; error: { code: string; message: string } | null };
export type PreparedVideo = {
  candidate: { title: string; description: string; tags: string[]; cover_lines: string[] };
  covers: Partial<Record<"portrait" | "landscape", { mime: string; base64: string; width: number; height: number }>>;
  transcript: string; warnings: string[]; source: string; platform: string;
};
const base = "/content-center";
const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });
const pathId = (id: string) => encodeURIComponent(id);

async function upload<T>(path: string, data: FormData, timeout = 300000): Promise<T> {
  let response: Response;
  try { response = await fetch(`/api${base}${path}`, { method: "POST", credentials: "same-origin", body: data, signal: AbortSignal.timeout(timeout) }); }
  catch { throw new ApiError(0, "service_unavailable", "暂时无法上传文件，请检查工作台服务后重试。"); }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, body.error?.code || "upload_failed", body.error?.message || "文件未能保存，请重试。");
  return body as T;
}

export const contentCenterApi = {
  list: (filters: { q?: string; stage?: string; source?: string; limit?: number; offset?: number }, signal?: AbortSignal) => {
    const query = new URLSearchParams();
    Object.entries(filters).forEach(([key, value]) => { if (value !== undefined && value !== "") query.set(key, String(value)); });
    return api<ContentList>(`${base}/items?${query}`, { signal });
  },
  detail: (id: string, signal?: AbortSignal) => api<ContentDetail>(`${base}/items/${pathId(id)}`, { signal }),
  create: (input: ContentInput & { request_id: string }) => api<{ item: ContentItem }>(`${base}/items`, post(input)),
  update: (id: string, expected_version: number, input: ContentEdit) => api<{ item: ContentItem }>(`${base}/items/${pathId(id)}`, { method: "PATCH", body: JSON.stringify({ expected_version, ...input }) }),
  prepare: (file: File, options: { platform: string; context: string; portrait_ratio: string; landscape_ratio: string }) => {
    const form = new FormData(); form.append("file", file);
    Object.entries(options).forEach(([key, value]) => form.append(key, value));
    return upload<PreparedVideo>("/imports/prepare", form, 1200000);
  },
  startPrepare: (file: File, options: { platform: string; context: string; portrait_ratio: string; landscape_ratio: string }, requestId: string) => {
    const form = new FormData(); form.append("file", file);
    Object.entries(options).forEach(([key, value]) => form.append(key, value));
    return upload<{ job: PrepareRun }>(`/imports/preparations?request_id=${pathId(requestId)}`, form);
  },
  preparations: () => api<{ items: PrepareRun[] }>(`${base}/imports/preparations`),
  savePreparation: (id: string, requestId: string) => api<{ item: ContentItem }>(`${base}/imports/preparations/${pathId(id)}/save`, post({ request_id: requestId })),
  preparation: (id: string) => api<{ job: PrepareRun }>(`${base}/imports/preparations/${pathId(id)}`),
  resumePreparation: (id: string) => api<{ job: PrepareRun }>(`${base}/imports/preparations/${pathId(id)}/resume`, post({})),
  stopPreparation: (id: string) => api<{ job: PrepareRun }>(`${base}/imports/preparations/${pathId(id)}/cancel`, post({})),
  import: ({ file, cover, portraitCover, landscapeCover, ...input }: ImportInput) => {
    const form = new FormData(); form.append("file", file); if (cover) form.append("cover", cover);
    if (portraitCover) form.append("portrait_cover", portraitCover);
    if (landscapeCover) form.append("landscape_cover", landscapeCover);
    Object.entries(input).forEach(([key, value]) => { if (value !== undefined) form.append(key, key === "tags" ? JSON.stringify(value) : String(value)); });
    return upload<{ item: ContentItem }>("/items/import", form);
  },
  cover: (id: string, expected_version: number, file: File, kind: "default" | "portrait" | "landscape" = "default") => {
    const form = new FormData(); form.append("file", file); form.append("expected_version", String(expected_version));
    form.append("kind", kind);
    return upload<{ item: ContentItem }>(`/items/${pathId(id)}/cover`, form);
  },
  selectMedia: (id: string, expected_version: number, media_job_id: string) => api<{ item: ContentItem }>(`${base}/items/${pathId(id)}/select-media`, post({ expected_version, media_job_id })),
  addPublication: (id: string, input: { request_id: string; platform: string; account_name: string; work_url: string; published_at: string; title: string; body: string; tags: string[]; media_job_id?: string }) => api<{ publication: ContentPublication }>(`${base}/items/${pathId(id)}/publications`, post(input)),
  addMetrics: (id: string, input: { request_id: string; observed_at: string; source: "manual" | "export"; source_note: string; metrics: ContentMetrics }) => api<{ snapshot: ContentSnapshot }>(`${base}/publications/${pathId(id)}/metrics`, post(input)),
  addComment: (id: string, input: { request_id: string; author: string; text: string; observed_at: string; source_note: string }) => api<{ comment: ContentComment }>(`${base}/publications/${pathId(id)}/comments`, post(input)),
  reviews: (signal?: AbortSignal) => api<{ items: ReviewSummary[] }>(`${base}/reviews`, { signal }),
  review: (id: string, signal?: AbortSignal) => api<{ review: ContentReview }>(`${base}/reviews/${pathId(id)}`, { signal }),
  createReview: (input: { request_id: string; period: "weekly" | "monthly"; start: string; end: string }) => api<{ review: ContentReview }>(`${base}/reviews`, post(input)),
  addAction: (id: string, input: { request_id: string; suggestion_id: string; title: string; brief: string }) => api<{ action: ReviewAction }>(`${base}/reviews/${pathId(id)}/actions`, post(input)),
};
