import { apiFailureDiagnostic, recordBrowserFailure } from "./browser-diagnostics";
import { accountReconnect } from "./account-reconnect";
import { beginRead, writeSequence, requestEpoch, sameReadSession, settleRead, type RequestContext } from "./request-state";

export type ApiIssue = { field: string; code: string; message: string };

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
    public issues?: ApiIssue[],
    public context?: RequestContext,
  ) {
    super(message);
  }
}
export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const started = performance.now();
  let response: Response | undefined;
  const method = options?.method?.toUpperCase() || "GET";
  const templateCatalogRead = method === "GET" && path.split("?", 1)[0] === "/production/edit-effects";
  const platformOptionsRead = method === "GET" && path.split("?", 1)[0] === "/publishing/options";
  const platformAccountCheck = method === "POST" && /^\/publishing\/browser\/accounts\/[^/]+\/check$/.test(path);
  const ticket = method === "GET" && path !== "/tenant/bootstrap" ? beginRead(path) : undefined;
  const context: RequestContext = { ...(ticket || { path, sequence: writeSequence(), epoch: requestEpoch() }), method };
  const failure = (error: ApiError) => {
    error.context = context;
    const cycle = ticket ? settleRead(ticket, false) : undefined;
    recordBrowserFailure(error.status === 0 ? "connection_failure" : "http_failure", {
      ...apiFailureDiagnostic(path, error.code, response?.headers?.get?.("X-SuperIP-Version")),
      status: error.status, duration_ms: Math.round(performance.now() - started),
      request_id: response?.headers?.get?.("X-SuperIP-Diagnostic-ID") || undefined, ...cycle,
    });
    return error;
  };
  if ((!options?.method || options.method.toUpperCase() === "GET") && accountReconnect.pauseRead(path))
    throw failure(new ApiError(503, "control_unavailable", "正在等待重新连接服务，任务进度暂未更新。"));
  try {
    response = await fetch(`/api${path}`, {
      ...options,
      headers: { "Content-Type": "application/json", ...options?.headers },
      signal: options?.signal ?? AbortSignal.timeout(platformOptionsRead || platformAccountCheck ? 120000 : templateCatalogRead ? 60000 : 20000),
    });
  } catch (reason) {
    if (options?.signal?.aborted && options.signal.reason?.name !== "TimeoutError") {
      const paidSubmission = method === "POST" && /(?:\/production\/jobs$|\/cloud-media\/jobs$|\/media\/jobs$|\/batches\/[^/]+\/(?:confirm|submit)$)/.test(path);
      if (paidSubmission) throw failure(new ApiError(0, "submission_uncertain", "提交结果待确认，请先核对原任务。"));
      throw new DOMException("操作已取消", "AbortError");
    }
    if (ticket && !sameReadSession(ticket)) throw new DOMException("读取已更新", "AbortError");
    if (platformOptionsRead && reason instanceof Error && reason.name === "TimeoutError")
      throw failure(new ApiError(504, "publishing_options_timeout", "平台发布设置读取超时，请稍后重新读取；仍失败时重新授权该平台账号。"));
    if (platformAccountCheck && reason instanceof Error && reason.name === "TimeoutError")
      throw failure(new ApiError(504, "publishing_account_check_timeout", "平台登录核验超时，请稍后重新检查；仍失败时重新授权该平台账号。"));
    if (!path.startsWith("/support/")) {
      if (path === "/session" || path === "/health") accountReconnect.unavailable(path);
      else void accountReconnect.verify(path);
    }
    if (method === "GET" && reason instanceof Error && reason.name === "TimeoutError")
      throw failure(new ApiError(504, templateCatalogRead ? "template_catalog_timeout" : "request_timeout",
        templateCatalogRead ? "模板读取较慢，请重新加载模板。" : "本次读取较慢，请稍后重试。"));
    throw failure(new ApiError(
      0,
      "service_unavailable",
      "暂时无法连接工作台，请检查服务后重试。",
    ));
  }
  if (ticket && !sameReadSession(ticket)) throw new DOMException("读取已更新", "AbortError");
  let body;
  try { body = response.status === 204 ? null : await response.json(); }
  catch { throw failure(new ApiError(502, "invalid_response", "返回的信息暂时无法读取，请重试。")); }
  context.requestId = response.headers?.get?.("X-SuperIP-Diagnostic-ID") || undefined;
  if (!response.ok) {
    if (response.status === 503 && body?.error?.code === "control_unavailable") {
      if (path === "/session") accountReconnect.unavailable(path);
      else void accountReconnect.verify(path);
    }
    throw failure(new ApiError(
      response.status,
      body?.error?.code || "request_failed",
      body?.error?.message || "操作未完成，请重试。",
      body?.error?.details,
      Array.isArray(body?.error?.issues) ? body?.error.issues.filter((issue: unknown): issue is ApiIssue => {
        if (!issue || typeof issue !== "object") return false;
        const value = issue as ApiIssue;
        return typeof value.field === "string" && /^[a-z][a-z0-9_.]{0,120}$/.test(value.field)
          && typeof value.code === "string" && /^[a-z][a-z0-9_]{0,100}$/.test(value.code)
          && typeof value.message === "string" && value.message.length <= 2000;
      }).slice(0, 20) : undefined,
    ));
  }
  if (ticket) {
    const cycle = settleRead(ticket, true);
    if (cycle) recordBrowserFailure("read_recovered", { ...apiFailureDiagnostic(path), ...cycle,
      request_id: context.requestId, duration_ms: Math.round(performance.now() - started) });
  }
  if (ticket && !sameReadSession(ticket)) throw new DOMException("读取已更新", "AbortError");
  return body as T;
}
export type User = { id: string; username: string; display_name: string; phone?: string;
  membership_type?: "trial" | "permanent"; membership_expires_at?: string };
export type IntegrationBaseUrl = { value: string; label: string };
export type IntegrationSetting = {
  id: string;
  name: string;
  category: string;
  category_label: string;
  description: string;
  credential_label: string;
  signup_url: string;
  help_url: string;
  default_base_url: string;
  base_urls: IntegrationBaseUrl[];
  configured: boolean;
  masked_credential: string | null;
  base_url: string;
  status: "not_configured" | "saved" | "connected" | "failed";
  status_message: string;
  last_tested_at: string | null;
  updated_at: string | null;
};
export type CreationTopic = {
  id: string;
  title: string;
  angle: string;
  reason: string;
  materials_needed: string;
  source_refs?: string[];
};
export type CreationMaterial = {
  id: string;
  title: string;
  text: string;
  url: string;
  created_at: string;
  source_type?: "post_caption" | "transcript" | "user_correction" | "user_text";
  video_source_id?: string;
  source_text_id?: string;
  source_text_version?: number;
  platform?: string;
};
export type CreationContext = {
  profile: IpProfileData | null;
  plan: OperatingPlanData | null;
  workspace: Pick<
    Workspace,
    "id" | "name" | "root_path" | "last_scan_job_id"
  > | null;
  reports: BenchmarkReport[];
  versions: { profile: number; plan: number };
  missing: string[];
  warnings: string[];
};
export type CreationRevision = {
  number: number;
  title: string;
  body: string;
  notes: string;
  source_refs: string[];
  actor: "agent" | "user";
  created_at: string;
  context_snapshot: CreationContext;
  materials_snapshot: CreationMaterial[];
};
export type CreationData = {
  episode_review_id?: string;
  id: string;
  version: number;
  format: "article" | "script";
  status:
    | "awaiting_topics"
    | "awaiting_selection"
    | "awaiting_draft"
    | "draft"
    | "approved";
  brief: string;
  context_snapshot: CreationContext;
  is_context_stale: boolean;
  context_changes?: { kind: "profile" | "plan" | "report"; message: string }[];
  materials: CreationMaterial[];
  topics: CreationTopic[];
  selected_topic: CreationTopic | null;
  current_draft: CreationRevision | null;
  approved_revision: number | null;
  revisions: Pick<
    CreationRevision,
    "number" | "title" | "actor" | "created_at"
  >[];
  created_at: string;
  updated_at: string;
};
export type CreationListItem = Pick<
  CreationData,
  "id" | "format" | "status" | "version" | "updated_at" | "is_context_stale"
> & { title: string; current_revision: number | null };
export type BenchmarkSource = {
  id: string;
  version: number;
  title: string;
  kind: "account" | "work";
  url: string;
  notes: string;
  evidence_text: string;
  access_status: "pending" | "provided" | "retrieved" | "unavailable";
  created_at: string;
  updated_at: string;
};
export type BenchmarkReport = {
  id: string;
  created_at: string;
  profile_version: number;
  source_versions: { source_id: string; version: number }[];
  source_snapshots: BenchmarkSource[];
  summary: string;
  findings: { source_id: string; excerpt: string; observation: string }[];
  recommendations: string;
  limitations: string;
  is_stale: boolean;
};
export type DiscoveryCandidate = {
  id: string;
  name: string;
  account_url: string;
  category: "similar" | "stage" | "expression";
  verification: "homepage_checked" | "content_only";
  recommendation: string;
  learn_from: string;
  avoid_copying: string;
  evidence: {
    url: string;
    title: string;
    excerpt: string;
    observed_at: string;
  }[];
  accepted_source_id: string | null;
};
export type DiscoveryTask = {
  id: string;
  platform: "douyin" | "xiaohongshu";
  requirements: string;
  profile_version: number;
  profile_snapshot: IpProfileData;
  plan_snapshot?: OperatingPlanData | null;
  plan_version?: number | null;
  status: "waiting_agent" | "completed" | "blocked";
  created_at: string;
  result: null | {
    queries: string[];
    provider: string;
    coverage_notes: string;
    candidates: DiscoveryCandidate[];
  };
  is_stale: boolean;
};
export type CreatorInterview = {
  id: string;
  version: number;
  base_profile_version: number;
  status: "active" | "paused" | "submitted";
  summary: string;
  facts: string[];
  suggestions: string[];
  unknowns: string[];
  next_question: string;
  linked_draft_id: string | null;
  updated_at: string;
  is_stale: boolean;
};
export type PlanFields = {
  objective: string;
  success_signal: string;
  review_date: string;
  platforms: string[];
  formats: string[];
  weekly_hours: number | null;
  weekly_output_target: number | null;
  on_camera: "unknown" | "yes" | "no" | "flexible";
  available_materials: string;
  assumptions: string;
  open_questions: string;
};
export type OperatingPlanData = {
  version: number;
  profile_version: number;
  fields: PlanFields;
  updated_at: string;
  is_stale: boolean;
};
export type PlanDraft = {
  id: string;
  base_version: number;
  profile_version: number;
  fields: PlanFields;
  status: "pending" | "confirmed";
  created_at: string;
  confirmed_version: number | null;
};
export type OperatingPlanResponse = {
  plan: OperatingPlanData | null;
  drafts: PlanDraft[];
};
export type IpFields = Record<
  | "display_name"
  | "background"
  | "business"
  | "goals"
  | "audience"
  | "positioning"
  | "columns"
  | "voice"
  | "boundaries"
  | "evidence"
  | "open_questions",
  string
>;
export type IpProfileData = {
  version: number;
  fields: IpFields;
  updated_at: string;
};
export type IpDraft = {
  id: string;
  status: "pending" | "confirmed";
  base_version: number;
  fields: IpFields;
  interview_summary: string;
  created_at: string;
  confirmed_version: number | null;
};
export type IpProfileResponse = {
  profile: IpProfileData | null;
  drafts: IpDraft[];
};
export type Session = { status: string; user?: User; expires_at?: string; local_file_routes?: string[] };
export type Workspace = {
  id: string;
  name: string;
  root_path: string;
  last_scan_job_id: string | null;
};
export type Variant = {
  variant_id: string;
  content_type: string;
  title: string;
  source_status: string;
  platforms: string[];
  project_path: string;
  path_status: string;
  source_missing?: boolean;
};
export type Content = { content_id: string; variants: Variant[] };
export type ContentPage = {
  items: Content[];
  total: number;
  limit: number;
  offset: number;
};
export type Job = {
  job_id: string;
  workspace_id: string;
  status: string;
  processed: number;
  total: number | null;
  summary: {
    source_rows?: number;
    content_count?: number;
    variant_count?: number;
    duplicate_rows?: number;
    warnings?: unknown[];
  } | null;
  error: unknown;
  created_at?: string;
  updated_at?: string;
};
export type IpWorking = {
  version: number;
  base_version: number;
  fields: IpFields;
  facts: string[];
  suggestions: string[];
  unknowns: string[];
  updated_at: string;
  confirmed: boolean;
  is_stale: boolean;
};
export type MediaAsset = { id: string; version: number; kind: "avatar" | "avatar_image" | "voice" | "reference_video" | "reference_audio"; name: string; path: string; notes: string; duration?: number; width?: number; height?: number };
export type MediaExecution = "cloud" | "local";
export type DependencySources = Record<"python_primary" | "python_backup" | "npm_primary" | "npm_backup" | "owned_cache_manifest" | "owned_cache_sha256" | "download_hosts", string>;
export type MediaConfig = Record<"skill_root" | "python_executable" | "tts_root" | "tts_python" | "tts_model_dir" | "dh_engine_root" | "ffmpeg" | "ffprobe" | "alignment_model" | "default_avatar_id" | "default_voice_id" | "asr_python" | "asr_model_dir" | "align_python" | "align_model_dir", string> & { execution?: MediaExecution; dependency_sources?: DependencySources };
export type MediaJob = { shots?: { avatar_id: string; duration?: number | null }[]; id: string; status: "queued" | "running" | "succeeded" | "failed" | "interrupted"; progress: number; stage: string; error: null | {code: string; message: string}; script: string; title?: string; origin?: "workbuddy_skill" | "workbench_runtime"; source_skill?: string; creation_id?: string | null; revision?: number | null; parent_job_id?: string | null; avatar: MediaAsset | null; voice: MediaAsset | null; created_at: string; updated_at: string; file_url?: string };
export type MediaIntent = { token: string; creation_id?: string; revision?: number; script: string; title: string };

export type VideoDownloadJob = {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
  stage: string;
  platform: "douyin" | "xiaohongshu" | "local";
  source_url: string;
  platform_video_id: string | null;
  downloaded_bytes: number;
  total_bytes: number | null;
  asset_id: string | null;
  video_source_id: string | null;
  post_caption: string;
  author: string;
  media_info: { duration: number; width: number; height: number; has_video: boolean; has_audio: boolean } | null;
  error: { code: string; message: string } | null;
  diagnostics?: { stage: string; provider?: string; host?: string; attempt?: number; http_status?: number | null; error_kind?: string; retry?: boolean; result?: string }[];
  created_at: string;
  updated_at: string;
};
export type VideoSourceText = {
  id: string;
  kind: "post_caption" | "transcript" | "user_correction";
  text: string;
  version: number;
  base_text_id?: string | null;
  created_at?: string;
  backend?: string | null;
  model?: string | null;
  uncertain_terms?: string[];
  proofread?: boolean;
  proofreading_warning?: string | null;
};
export type VideoSource = {
  id: string;
  asset_id: string | null;
  platform: "douyin" | "xiaohongshu" | "local";
  media_type?: "audio" | "video";
  original_filename?: string;
  platform_video_id: string | null;
  source_url: string;
  author?: string;
  post_caption: string;
  transcript: string;
  texts: VideoSourceText[];
  selected_text_id?: string | null;
  transcription_status: "not_started" | "queued" | "running" | "succeeded" | "failed" | "cancelled" | "unavailable" | "interrupted";
  transcription_job_id: string | null;
  file_cleanup_status?: "available" | "pending" | "removed";
  file_cleanup_error?: string | null;
  media_info?: VideoDownloadJob["media_info"];
};
export type VideoTranscriptionJob = {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
  stage: string;
  error: { code: string; message: string } | null;
};
export type VideoAsrStatus = {
  available: boolean;
  backend: "faster_whisper_local" | "volcengine_cloud" | null;
  configured: boolean;
  missing: string[];
  message: string;
};
export type VideoCopyProject = {
  script_origin?: {
    kind: "user_text" | "existing_creation";
    title: string; body: string; revision: number; creation_id: string;
    article?: { id: string; sha256: string; url: string };
  } | null;
  target_words?: number | null;
  prompt_template_id?: string;
  prompt_template_version?: number | null;
  prompt_template_snapshot?: { id: string; version: number; category: "writing" | "title"; name: string; description: string; content: string; model: string; builtin: boolean; archived: boolean } | null;
  id: string;
  version: number;
  source_id: string | null;
  text_id: string | null;
  product: string;
  selling_points: string;
  audience: string;
  style: string;
  target_seconds: number;
  current_creation_id: string | null;
  creation_ids: string[];
  latest_run_id: string | null;
  status: string;
  is_input_stale?: boolean;
  generated_origin?: {
    kind: "learning_candidate"; run_id: string; candidate_id: string; title: string; body: string;
    version: number; brain_id?: string | null; brain_version?: number | null;
    input_snapshot: Record<string, unknown>;
  } | null;
  created_at: string;
  updated_at: string;
};
export type VideoCopyProjectSummary = Pick<VideoCopyProject, "id" | "updated_at" | "status"> &
  Partial<Pick<VideoCopyProject, "product" | "source_id" | "current_creation_id">>;
export type VideoCopyRun = {
  id: string;
  inputs?: { target_words?: number | null };
  meaning_plan?: { length_sections?: { state: string; target_words: number; actual_words?: number }[] };
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted";
  stage: string;
  error: { code: string; message: string } | null;
  creation_id: string | null;
  revision: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  candidate_mode?: boolean;
  preview_body?: string | null;
  candidate?: { title: string; body: string; state: "ready" | "adopted" | "restored" | "discarded";
    base_creation_version: number; base_revision: number | null; adopted_creation_version?: number; adopted_revision?: number; restored_revision?: number };
};
export type VideoCopyProjectDetail = {
  project: VideoCopyProject;
  source: VideoSource | null;
  texts: VideoSourceText[];
  creation: CreationData | null;
  run: VideoCopyRun | null;
  reference?: { kind: string; id: string; version: number; title: string; text: string } | null;
};
