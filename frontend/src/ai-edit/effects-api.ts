import { api, ApiError } from "../api";
import type { EffectBatch, EffectBatchInput, EffectJobInput, EffectVersion, EditingMethodReadiness, EditingExecutionCapability } from "../edit-effects-types";
import type { AiEditProject } from "./types";

export type AiEditEffectsContext = {
  project_id: string; source_version: number; source_id: string; selected_job_id?: string | null;
  jobs: EffectVersion[]; batches: EffectBatch[];
  capability: EditingExecutionCapability & { methods?: EditingMethodReadiness };
};
const root = (projectId: string) => `/ai-edit/projects/${encodeURIComponent(projectId)}/effects`;
const jobPath = (id: string) => `/ai-edit/effect-jobs/${encodeURIComponent(id)}`;
const json = (value: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(value), signal: AbortSignal.timeout(180_000) });
const version = (job: EffectVersion): EffectVersion => ({ ...job, file_url: `/api${jobPath(job.id)}/file`, report_url: job.status === "succeeded" ? `/api${jobPath(job.id)}/artifacts/QA.md` : undefined });
const batch = (value: EffectBatch): EffectBatch => ({ ...value, jobs: value.jobs.map(version) });
function uncertain(): never { throw new ApiError(502, "submission_uncertain", "暂时无法确认提交结果，请查看上次提交。"); }
export const aiEditEffectsApi = {
  context: async (projectId: string) => {
    const value = await api<AiEditEffectsContext>(`${root(projectId)}/context`);
    return { ...value, jobs: value.jobs.map(version), batches: value.batches.map(batch) };
  },
  list: async (projectId: string) => (await api<{ items: EffectBatch[] }>(`${root(projectId)}/batches`)).items.map(batch),
  get: async (id: string) => batch((await api<{ batch: EffectBatch }>(`/ai-edit/effect-batches/${encodeURIComponent(id)}`)).batch),
  start: async (input: EffectBatchInput) => {
    const result = await api<{ batch: EffectBatch }>(`${root(input.project_id)}/batches`, json({ request_id: input.request_id, expected_version: Number(input.source_job_id), effect_ids: input.effect_ids, instruction: input.instruction, materials: input.materials }));
    if (!result.batch?.id || result.batch.request_id !== input.request_id || result.batch.project_id !== input.project_id || result.batch.source_job_id !== input.source_job_id || !Array.isArray(result.batch.jobs)) uncertain();
    return batch(result.batch);
  },
  run: async (input: EffectJobInput) => {
    const { effect_id, effect_revision, reference_edit_job_id, instruction, target_time_range, segment_ids, materials } = input.options;
    const result = await api<{ job: EffectVersion }>(`${root(input.project_id)}/jobs`, json({ request_id: input.request_id, expected_version: Number(input.source_job_id), effect_id, effect_revision, reference_edit_job_id, instruction: instruction || "", target_time_range, segment_ids, materials }));
    if (!result.job?.id || result.job.request_id !== input.request_id || result.job.project_id !== input.project_id || result.job.source_job_id !== input.source_job_id) uncertain();
    return version(result.job);
  },
  cancel: (id: string) => api(`${jobPath(id)}/cancel`, json({})),
  resume: async (id: string) => {
    const result = await api<{ job: EffectVersion }>(`${jobPath(id)}/resume`, json({}));
    if (result.job?.id !== id) uncertain();
    return version(result.job);
  },
  select: async (projectId: string, expectedVersion: number, jobId: string) => {
    const result = await api<{ project: AiEditProject; selected_job_id: string }>(`${root(projectId)}/select`, json({ request_id: crypto.randomUUID(), expected_version: expectedVersion, job_id: jobId }));
    if (result.project?.id !== projectId || result.project.current_version !== expectedVersion || result.selected_job_id !== jobId || !result.project.media_job_id || !result.project.output_file_url) throw new ApiError(502, "selection_uncertain", "暂时无法确认选用结果，请重新读取项目后查看。");
    return result;
  },
};
