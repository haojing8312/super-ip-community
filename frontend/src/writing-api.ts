import { api } from "./api";

export type PromptCategory = "writing" | "title";
export type PromptTemplate = {
  id: string; version: number; category: PromptCategory; name: string; description: string;
  content: string; model: string; builtin: boolean; archived: boolean;
};
export type PromptTemplateInput = Pick<PromptTemplate, "category" | "name" | "description" | "content" | "model">;
export type CopyRisk = { start: number; end: number; quote: string; severity: "low" | "medium" | "high"; reason: string; suggestion: string };
export type CopyReview = {
  raw_output?: string; raw_output_truncated?: boolean;
  can_retry_save?: boolean;
  id: string; version?: number; project_id: string; creation_id: string;
  source_revision: number; source_creation_version: number; source_hash: string;
  source: { title: string; body: string };
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted";
  model: string; prompt_version: number | string;
  result: { risks: CopyRisk[]; optimized_text: string; explanation: string } | null;
  created_at: string; updated_at: string; finished_at: string | null;
  error: { code: string; message: string } | null; stale: boolean; adopted_revision: number | null;
};
const json = (method: string, value?: unknown): RequestInit => ({ method, body: JSON.stringify(value ?? {}) });
const path = (id: string) => encodeURIComponent(id);
export const writingApi = {
  templates: (category: PromptCategory) => api<{ items: PromptTemplate[] }>(`/prompt-templates?category=${category}`),
  createTemplate: (value: PromptTemplateInput & { request_id: string }) => api<{ template: PromptTemplate }>("/prompt-templates", json("POST", value)),
  updateTemplate: (id: string, value: PromptTemplateInput & { expected_version: number }) => api<{ template: PromptTemplate }>(`/prompt-templates/${path(id)}`, json("PUT", value)),
  archiveTemplate: (id: string, expected_version: number) => api<{ template: PromptTemplate }>(`/prompt-templates/${path(id)}/archive`, json("POST", { expected_version })),
  reviews: (projectId: string) => api<{ items: CopyReview[] }>(`/copy-reviews?project_id=${path(projectId)}`),
  review: (id: string) => api<{ review: CopyReview }>(`/copy-reviews/${path(id)}`),
  startReview: (value: { request_id: string; project_id: string; creation_id: string; expected_version: number; revision: number }) => api<{ review: CopyReview }>("/copy-reviews", json("POST", value)),
  retryReviewSave: (id: string) => api<{ review: CopyReview }>(`/copy-reviews/${path(id)}/retry-save`, json("POST")),
  cancelReview: (id: string) => api<{ review: CopyReview }>(`/copy-reviews/${path(id)}/cancel`, json("POST")),
  adoptReview: (id: string, value: { request_id: string; expected_version: number }) => api<{ review: CopyReview; creation_id: string; revision: number }>(`/copy-reviews/${path(id)}/adopt`, json("POST", value)),
};

/** Match Python str.isspace(), including its four additional separator controls. */
export function countCopyWords(text: string) { return Array.from(text.replace(/[\p{White_Space}\u001c-\u001f]/gu, "")).length; }
