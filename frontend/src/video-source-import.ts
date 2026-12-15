import { ApiError, type VideoDownloadJob } from "./api";

export const mediaExtensions = ".mp4,.mov,.webm,.mp3,.wav,.m4a,.flac";
export const mediaFileKey = (file: File) => JSON.stringify([file.name, file.size, file.lastModified]);
export function mediaFileIssue(file: File) {
  if (!mediaExtensions.split(",").some(ext => file.name.toLowerCase().endsWith(ext))) return "请选择 MP4、MOV、WebM 视频，或 MP3、WAV、M4A、FLAC 音频。";
  if (!file.size || file.size > 500 * 1024 * 1024) return "文件不能为空，大小不得超过 500 MB。";
  return "";
}
export async function importVideoSource(file: File, requestId: string, signal: AbortSignal, projectId?: string): Promise<VideoDownloadJob> {
  const query = new URLSearchParams({ request_id: requestId, filename: file.name });
  if (projectId) query.set("origin_project_id", projectId);
  const response = await fetch(`/api/media/video-imports?${query}`, { method: "POST",
    headers: { "Content-Type": file.type || "application/octet-stream" }, body: file, signal });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, result.error?.code || "import_failed", result.error?.message || "音视频导入未完成，请重试。");
  if (result.job && ["failed", "cancelled", "interrupted"].includes(result.job.status))
    throw new ApiError(409, "upload_restart_required", result.job.error?.message || "上次导入已停止，需要重新提交文件。");
  if (!result.job?.id || !result.job?.video_source_id) throw new Error("导入未返回有效来源，请保留文件后重试。");
  return result.job;
}
