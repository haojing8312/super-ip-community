import { api, ApiError, type MediaAsset } from "./api";
import type { SpeechProfile } from "./speech-controls";

export type ManagedAsset = MediaAsset & {
  size?: number;
  created_at?: string;
  updated_at?: string;
  source?: { asset_id?: string; start?: number; end?: number };
};

export type VoiceSynthesisJob = {
  id: string;
  created_at?: string;
  updated_at?: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted" | "reconciliation_required";
  execution?: "cloud" | "local";
  model_code?: string;
  request_id?: string; cloud_job_id?: string; remote_job_id?: string; points?: string | number;
  stage?: string;
  progress?: number;
  error?: { code?: string; message?: string } | null;
  file_url?: string;
  output?: { duration?: number; size?: number; file_url?: string } | null;
};
export type VoiceSynthesisCapability = {
  speech?: SpeechProfile;
  speed?: { supported: boolean; min: number; max: number; method?: string };
  available: boolean;
  configured: boolean;
  engine: string;
  model: string;
  emotions: string[];
  emotion: { supported: boolean; mode: string; default: string };
  reference_audio: { supported: boolean };
};

export class VoiceSampleStatusUnknownError extends Error {
  constructor() {
    super("处理状态未确认，已刷新声音库。请查看是否已保存，再决定是否重新提交。");
    this.name = "VoiceSampleStatusUnknownError";
  }
}

export function managedAssetUrl(asset: Pick<MediaAsset, "id" | "version">) {
  return "/api/media/assets/" + encodeURIComponent(asset.id) + "/file?v=" + asset.version;
}

export const managementApi = {
  assets: () => api<{ items: ManagedAsset[] }>("/media/assets"),
  voiceSample: async (value: { asset_id: string; start: number; end: number; name: string }) => {
    const signal = AbortSignal.timeout(300_000);
    try {
      return await api<{ asset: ManagedAsset }>("/production/voice-sample", {
        method: "POST", body: JSON.stringify(value), signal,
      });
    } catch (reason) {
      if (signal.aborted || reason instanceof ApiError && reason.status === 0)
        throw new VoiceSampleStatusUnknownError();
      throw reason;
    }
  },
  updateAsset: (asset: ManagedAsset, name: string, notes: string) =>
    api<{ asset: ManagedAsset }>("/media/assets/" + encodeURIComponent(asset.id), {
      method: "PUT", body: JSON.stringify({ kind: asset.kind, name, notes, path: asset.path, expected_version: asset.version }),
    }),
  removeAsset: (asset: ManagedAsset) => api<unknown>("/media/assets/" + encodeURIComponent(asset.id), { method: "DELETE" }),
  synthesisCapabilities: () => api<VoiceSynthesisCapability>("/management/voice-synthesis/capabilities"),
  synthesisJobs: () => api<{ items: VoiceSynthesisJob[] }>("/management/voice-synthesis"),
  synthesize: (value: { voice_id: string; text: string; speed: number; emotion?: string; execution?: "local" | "cloud" }) =>
    api<{ job: VoiceSynthesisJob }>("/management/voice-synthesis", { method: "POST", body: JSON.stringify(value) }),
  synthesisJob: (id: string) => api<{ job: VoiceSynthesisJob }>("/management/voice-synthesis/" + encodeURIComponent(id)),
  cancelSynthesis: (id: string) => api<{ job: VoiceSynthesisJob }>("/management/voice-synthesis/" + encodeURIComponent(id) + "/cancel", { method: "POST" }),
};

export async function importManagedAsset(file: File, kind: "avatar" | "avatar_image" | "reference_audio", name: string, notes = "", signal?: AbortSignal, expectedUserId?: string) {
  const query = new URLSearchParams({ kind, name, notes });
  if (expectedUserId) query.set("expected_user_id", expectedUserId);
  let response: Response;
  try {
    response = await fetch("/api/media/import?" + query, {
      method: "POST", credentials: "same-origin", signal,
      headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, body: file,
    });
  } catch (reason) {
    if (signal?.aborted) throw new Error("上传已取消。");
    throw new ApiError(0, "service_unavailable", reason instanceof Error ? reason.message : "暂时无法连接工作台。");
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, result.error?.code || "asset_import_failed", result.error?.message || "素材导入失败，请重试。");
  return result as { asset: ManagedAsset };
}
