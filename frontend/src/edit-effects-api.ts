import type { MaterialRef } from "./material-library-api";
import { api, ApiError } from "./api";
import type { ProductionJob } from "./production-api";

export type EditEffect = {
  id: string; revision: string; name: string;
  family: "adu" | "video-talkcraft" | "legacy" | "remote"; family_label: string;
  min_seconds?: number; max_seconds?: number;
  presenter?: "required" | "optional" | "unsupported"; modes?: ("presenter" | "narration")[]; aspect?: "landscape" | "portrait";
  aspects?: ("landscape" | "portrait")[];
  capabilities: { revise: boolean; retry: boolean };
  sample_kind: "native" | "legacy-adapted" | null;
  catalog_ready?: boolean;
  verification_pending?: boolean;
  imported?: boolean; package_version?: string; material_roles?: string[];
  personal_package?: boolean;
  supplemental_inputs?: boolean;
  sample_note?: string;
  preview_url: string; poster_url?: string; duration: number; available: boolean; reason?: string;
};
export type EditBatchInput = { video_aspect?: "portrait" | "landscape"; presenter_mode?: "presenter" | "narration"; request_id: string; project_id: string; source_job_id: string; effect_ids: string[]; instruction: string; materials?: MaterialRef[]; required_article_images?: string[] };
export type EditEffectCatalog = { items: EditEffect[]; template_library?: { status: "ready" | "error" | "deferred" | "unavailable" } };
export type EditBatch = EditBatchInput & { id: string; business_number?: string; status: string; jobs: ProductionJob[]; created_at: string; error?: string | { message?: string }; children?: { effect_id: string; request_id: string; job_id: string | null; error: { code: string; message: string } | null }[]; errors?: { effect_id: string; code: string; message: string }[] };
export const editEffectsApi = {
  inputs: (id: string) => api<{items: {name: string; sha256: string; size: number}[]}>(`/production/template-library/${encodeURIComponent(id)}/inputs`),
  uploadInput: (id: string, file: File) => api<{items: {name: string; sha256: string; size: number}[]}>(`/production/template-library/${encodeURIComponent(id)}/inputs?name=${encodeURIComponent(file.name)}`, {method: 'POST', headers: {'Content-Type':'application/octet-stream'}, body:file}),
  clearInputs: (id: string) => api<{items: {name: string; sha256: string; size: number}[]}>(`/production/template-library/${encodeURIComponent(id)}/inputs`, {method:'DELETE'}),
  resume: async (jobId: string, originalInputs = false) => {
    const result = await api<{ job: ProductionJob }>(`/production/jobs/${encodeURIComponent(jobId)}/resume-edit`, { method: "POST", body: JSON.stringify({ original_inputs: originalInputs }), signal: AbortSignal.timeout(180_000) });
    if (result.job?.id !== jobId) throw new ApiError(502, "submission_uncertain", "暂时无法确认继续剪辑的结果，请重新读取任务。");
    return result;
  },
  sync: () => api<{ revision: number; count: number }>("/production/template-library/sync", {method: "POST"}),
  importPersonal: (id: string, file: File) => api<{ready: boolean}>(`/production/template-library/${encodeURIComponent(id)}/personal-package`, {
    method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file, signal: AbortSignal.timeout(300_000),
  }),
  prepare: (id: string) => api<{ready: boolean}>(`/production/template-library/${encodeURIComponent(id)}/prepare`, {method: "POST", signal: AbortSignal.timeout(600_000)}),
  catalog: (cachedOnly = false, metadataOnly = false) => api<EditEffectCatalog>(`/production/edit-effects${metadataOnly ? "?cached_only=true&metadata_only=true" : cachedOnly ? "?cached_only=true" : ""}`),
  list: (projectId: string) => api<{ items: EditBatch[] }>(`/production/edit-batches?project_id=${encodeURIComponent(projectId)}`),
  get: (batchId: string) => api<{ batch: EditBatch }>(`/production/edit-batches/${encodeURIComponent(batchId)}`),
  start: async (input: EditBatchInput) => {
    const result = await api<{ batch: EditBatch }>("/production/edit-batches", { method: "POST", body: JSON.stringify(input), signal: AbortSignal.timeout(180_000) });
    if (!result.batch?.id || result.batch.request_id !== input.request_id || result.batch.project_id !== input.project_id || result.batch.source_job_id !== input.source_job_id || !Array.isArray(result.batch.jobs)) {
      throw new ApiError(502, "submission_uncertain", "暂时无法确认提交结果，请查看上次提交。");
    }
    return result;
  },
};
