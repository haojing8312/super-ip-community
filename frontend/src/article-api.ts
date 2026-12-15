import { api, type VideoCopyProject } from "./api";

type Material = { id: string; version: number };
export type ArticleMedia = {
  id: string;
  kind: "image" | "video";
  caption?: string;
  status: string;
  error?: string;
  material?: Material;
  poster_material?: Material;
};
export type ArticleSummary = {
  id: string;
  url: string;
  status: string;
  message: string;
  updated_at: string;
};
export type Article = ArticleSummary & {
  snapshot: { title: string; author: string; text: string; complete: boolean; sha256: string; media: ArticleMedia[] } | null;
};

const articlePath = (id: string) => `/articles/${encodeURIComponent(id)}`;
export const articleApi = {
  list: (signal?: AbortSignal) => api<{ articles: ArticleSummary[] }>("/articles", { signal }),
  get: (id: string, signal?: AbortSignal) => api<{ article: Article }>(articlePath(id), { signal }),
  start: (url: string, request_id: string) => api<{ article: Article }>("/articles", {
    method: "POST", body: JSON.stringify({ url, request_id }),
  }),
  openScript: (id: string, sha256: string) => api<{ project: VideoCopyProject }>(`${articlePath(id)}/script`, {
    method: "POST", body: JSON.stringify({ sha256 }),
  }),
  action: (id: string, action: "cancel" | "resume") =>
    api<{ article: Article }>(`${articlePath(id)}/${action}`, { method: "POST" }),
};
