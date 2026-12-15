import { api, ApiError, type VideoDownloadJob } from "./api";
import type { WorkflowExecution } from "./workflow-execution-api";
import type { ProductionRun } from "./quick-production-api";
import type { CloudQuoteInput } from "./cloud-media-api";
import type { RewriteMode } from "./RewriteModeControl";

export type PreparedManuscript = { project_id: string; project_version: number; creation_id: string; creation_version: number; run_id: string };
export type ExtractedManuscript = { source_id: string; text_id: string; text_version: number; rewrite_run_id?: string | null };
export type AutomationArticle = { id: string; sha256: string; required_images: string[] };
export type AutomationSource = { kind: "url"; url: string } | { kind: "creation"; creation_id: string; expected_version: number } | { kind: "text"; title: string; body: string; manuscript?: PreparedManuscript | ExtractedManuscript; article?: AutomationArticle };
export type AutomationInput = {
  schedule?: import("./workflow-workspace-api").WorkflowSchedule;
  task_title?: string;
  schema_version: 2; request_id: string; source: AutomationSource; fee_policy?: "automatic" | "confirm_each";
  direction: { ip_profile_id?: string; instructions: string; length_mode?: "source" | "custom"; target_seconds?: number | null; target_words?: number | null;
    rewrite_mode?: RewriteMode; expected_profile_version?: number; product?: string; selling_points?: string; audience?: string };
  estimate_id?: string;
  draft_id?: string;
  preset: { id: string; version: number }; execution: "local" | "cloud";
  editing: { effect_ids: string[]; primary_effect_id: string; instruction?: string; materials?: import("./material-library-api").MaterialRef[] };
  publishing: { mode: "generate_only" | "manual" | "automatic" | "scheduled"; accounts: { platform: string; account_id: string }[]; scheduled_at?: string; timezone?: string; review_before_publish: boolean };
  authorization: { adopt_generated: boolean; submission_budget_points: string; expires_at: string; allowed_model_codes: string[];
    allowed_operations: ("tts" | "audio_generate" | "economy_avatar" | "photo_avatar" | "lip_sync")[]; default_model_policy: "explicit_models" | "service_default_explicit";
    first_attempts: 1; publish_scope?: boolean };
};
export type AutomationIssue = { field: string; code: string; message: string };
export type AutomationEstimate = { status: "preparing" | "ready" | "blocked"; ready: boolean; issues: AutomationIssue[]; estimate_id: string;
  expected_points: string | null; points_range?: { min: string; max: string } | null; balance_points?: string | number | null; confirm_paid_stages?: boolean;
  preparation_message?: string; source?: { title?: string; duration_seconds?: number; word_count?: number; canonical_url?: string; preview_url?: string };
  stages: { kind: string; label: string; points?: string | null; basis?: string }[]; notices: string[]; authorization?: AutomationInput["authorization"] };
export type AutomationPreflight = { ready: boolean; issues: AutomationIssue[]; required_model_codes?: string[]; required_default_operations?: AutomationInput["authorization"]["allowed_operations"]; plan: { stages: unknown[]; goal: string; budget_kind: "submission_budget" } };
export type AutomationStarted = { run: ProductionRun; execution: WorkflowExecution };
export type AutomationResumePlan = { schema_version: 2; version: number; configuration: Omit<AutomationInput, "request_id">; workspace_version: number;
  editing_context?: { can_replace: boolean; aspect_message?: string | null; current_template: string; presenter_mode: 'presenter'|'narration'; aspect?: 'portrait'|'landscape'|null; source: { width?: number; height?: number; duration?: number } };
  needs_confirmation?: { authorization: boolean; publication: boolean; fee: AutomationFeeRequirement | null;
    recover_original?: { kind: string; job_id: string | null; request_id: string; status: string } | null };
  selected: Record<string, string>; creation: { id: string | null; version: number | null; revision: number | null; title: string | null }; requires_authorization: boolean;
  reused_steps: { kind: string; label: string; job_id?: string }[]; remaining_steps: { kind: string; label: string }[] };
export type AutomationFeeConfirmation = { kind: "narration" | "avatar"; attempt: number; quote_id: string; accepted_points: string };
export type AutomationFeeRequirement = { kind: "narration" | "avatar"; attempt: number; quote_input: Omit<CloudQuoteInput, "request_id">; message: string };
export const workflowAutomationApi = {
  prepareSource: (input: { request_id: string; source_input: string }, signal?: AbortSignal) => api<{ download: VideoDownloadJob }>("/production/runs/automation/source", { method: "POST", body: JSON.stringify(input), signal }),
  estimate: (input: AutomationInput, signal?: AbortSignal) => api<AutomationEstimate>("/production/runs/automation/estimate", { method: "POST", body: JSON.stringify(input), signal }),
  readEstimate: (estimateId: string, signal?: AbortSignal) => api<AutomationEstimate>(`/production/runs/automation/estimates/${encodeURIComponent(estimateId)}`, { signal }),
  cancelEstimate: (estimateId: string) => api<AutomationEstimate>(`/production/runs/automation/estimates/${encodeURIComponent(estimateId)}/cancel`, { method: "POST", body: "{}" }),
  resumePlan: async (runId: string, signal?: AbortSignal) => (await api<{ plan: AutomationResumePlan }>(`/production/runs/automation/${encodeURIComponent(runId)}/resume-plan`, { signal })).plan,
  resume: (runId: string, input: { expected_version: number; expected_workspace_version: number; expected_creation_version: number | null; authorization: AutomationInput["authorization"]; fee_policy?: "automatic"; fee_confirmation?: AutomationFeeConfirmation; editing?: AutomationInput['editing'] } | { expected_version: number; recover_original: true }) => api<AutomationStarted>(`/production/runs/automation/${encodeURIComponent(runId)}/resume`, { method: "POST", body: JSON.stringify(input) }),
  approve: (runId: string, input: { expected_version: number; quote_id: string; accepted_points: string }) => api<AutomationStarted>(`/production/runs/automation/${encodeURIComponent(runId)}/approve`, { method: "POST", body: JSON.stringify(input) }),
  preflight: (input: AutomationInput, signal?: AbortSignal) => api<AutomationPreflight>("/production/runs/automation/preflight", { method: "POST", body: JSON.stringify(input), signal }),
  start: async (input: AutomationInput) => {
    const result = await api<AutomationStarted>("/production/runs/automation", { method: "POST", body: JSON.stringify(input), signal: AbortSignal.timeout(180000) });
    if (!result?.run?.id || !result.execution?.id || result.execution.id !== result.run.id || result.run.request_id && result.run.request_id !== input.request_id)
      throw new ApiError(502, "submission_uncertain", "暂时无法确认本次任务，请继续读取原提交。");
    return result;
  },
};
