import { api, ApiError } from "../api";
import type { AiEditProject, AsrJob, MediaEditJob, PackageStyle, PackageTemplate, TimeRange, TranscriptSegment } from "./types";

const id = (value: string) => encodeURIComponent(value);
const json = (method: string, body?: unknown, timeoutMs = 20000): RequestInit => ({
  method,
  body: JSON.stringify(body ?? {}),
  signal: AbortSignal.timeout(timeoutMs),
});

export type ModelCapability = { available: boolean; provider: string; message: string };

export const aiEditApi = {
  projects: () => api<{ items: AiEditProject[] }>("/ai-edit/projects"),
  project: (projectId: string) => api<{ project: AiEditProject }>(`/ai-edit/projects/${id(projectId)}`),
  create: (sourceId: string, requestId: string) => api<{ project: AiEditProject }>("/ai-edit/projects", json("POST", { request_id: requestId, source_id: sourceId }, 60000)),
  fromMedia: (mediaJobId: string, requestId: string) => api<{ project: AiEditProject }>("/ai-edit/projects/from-media", json("POST", { request_id: requestId, media_job_id: mediaJobId }, 660000)),
  asrStatus: () => api<{ available: boolean; message: string }>("/media/video-asr/status"),
  modelCapability: () => api<ModelCapability>("/ai-edit/model-capability"),
  startAsr: (projectId: string, version: number, requestId: string) => api<{ job: AsrJob }>(`/ai-edit/projects/${id(projectId)}/transcriptions`, json("POST", { request_id: requestId, expected_version: version }, 60000)),
  asrJob: (projectId: string, jobId: string) => api<{ job: AsrJob }>(`/ai-edit/projects/${id(projectId)}/transcriptions/${id(jobId)}`),
  saveTranscript: (projectId: string, version: number, segments: TranscriptSegment[], requestId: string) => api<{ project: AiEditProject }>(`/ai-edit/projects/${id(projectId)}/transcript`, json("PUT", { request_id: requestId, expected_version: version, segments }, 60000)),
  suggest: (projectId: string) => api<{ project: AiEditProject }>(`/ai-edit/projects/${id(projectId)}/suggestions`, json("POST", {}, 180000)),
  modelSuggest: (projectId: string, requestId: string) => api<{ project: AiEditProject }>(`/ai-edit/projects/${id(projectId)}/model-suggestions`, json("POST", { request_id: requestId }, 75000)),
  cut: (projectId: string, version: number, remove: (TimeRange & { reason: string })[], requestId: string) => api<{ project: AiEditProject }>(`/ai-edit/projects/${id(projectId)}/versions`, json("POST", { request_id: requestId, expected_version: version, remove }, 180000)),
  undo: (projectId: string, version: number, requestId: string) => api<{ project: AiEditProject }>(`/ai-edit/projects/${id(projectId)}/undo`, json("POST", { request_id: requestId, expected_version: version }, 180000)),
  restore: (projectId: string, version: number, targetVersion: number, requestId: string) => api<{ project: AiEditProject }>(`/ai-edit/projects/${id(projectId)}/versions/restore`, json("POST", { request_id: requestId, expected_version: version, target_version: targetVersion }, 180000)),
  mediaJobs: (projectId: string) => api<{ items: MediaEditJob[] }>(`/ai-edit/projects/${id(projectId)}/jobs`),
  startMediaJob: (projectId: string, value: { request_id: string; kind: "render" | "package"; expected_version: number; template?: PackageTemplate; style?: PackageStyle }) => api<{ job: MediaEditJob }>(`/ai-edit/projects/${id(projectId)}/jobs`, json("POST", value, 60000)),
  mediaJob: (jobId: string) => api<{ job: MediaEditJob; project: AiEditProject | null }>(`/ai-edit/jobs/${id(jobId)}`),
  cancelMediaJob: (jobId: string) => api<{ job: MediaEditJob }>(`/ai-edit/jobs/${id(jobId)}/cancel`, json("POST", {}, 30000)),
};

export async function importVideo(file: File, requestId: string, signal: AbortSignal) {
  const query = new URLSearchParams({ request_id: requestId, filename: file.name });
  let response: Response;
  try {
    response = await fetch(`/api/media/video-imports?${query}`, {
      method: "POST",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file,
      signal,
    });
  } catch (error) {
    if (signal.aborted) throw error;
    throw new ApiError(0, "service_unavailable", "视频上传中断，文件仍保留，可重试导入。");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, body.error?.code || "import_failed", body.error?.message || "视频导入失败，请重试。");
  const sourceId = body.job?.video_source_id;
  if (!sourceId || !body.job?.asset_id || body.job?.status !== "succeeded") throw new Error(body.job?.error?.message || "上传没有返回已验证的视频，请重试。");
  return { sourceId: String(sourceId), assetId: String(body.job.asset_id) };
}

export function sourceFile(project: AiEditProject) { return project.source_file_url?.startsWith("/api/") ? project.source_file_url : `/api/ai-edit/projects/${id(project.id)}/source`; }
export function outputFile(project: AiEditProject) { return project.output_file_url?.startsWith("/api/") ? project.output_file_url : `/api/ai-edit/projects/${id(project.id)}/file`; }
