import { api } from "./api";

export type MaterialRef = { id: string; version: number };
export const validMaterials = (value: unknown): value is MaterialRef[] => Array.isArray(value) && value.length <= 5000 && value.every(i => i && typeof i.id === "string" && !!i.id && Number.isInteger(i.version) && i.version > 0) && new Set(value.map(i => i.id)).size === value.length;
export type MaterialCategory = { id: string; name: string; count: number; is_system?: boolean };
export type MaterialItem = MaterialRef & { name: string; category_id: string; description: string; kind: "video" | "image";
  filename: string; size: number; duration: number; file_url: string; tags: string[];
  analysis_status: string; analysis_raw_output?: string; analysis_raw_output_truncated?: boolean; analysis_error?: string; analysis_job_id?: string };
export const refs = (items: MaterialRef[]) => items.map(({ id, version }) => ({ id, version }));
const json = (body: unknown, method = "POST") => ({ method, body: JSON.stringify(body) });
export const materialApi = {
  categories: () => api<{ categories: MaterialCategory[] }>("/material-catalog/categories"),
  list: (category = "", q = "", tags: string | string[] = [], kind = "") => {
    const params = new URLSearchParams({ category_id: category, q, kind });
    for (const tag of typeof tags === "string" ? [tags] : tags) if (tag) params.append("tag", tag);
    return api<{ items: MaterialItem[] }>(`/material-catalog/items?${params}`);
  },
  get: (id: string) => api<{ item: MaterialItem }>(`/material-catalog/items/${encodeURIComponent(id)}`),
  tags: (category = "", kind = "") => api<{ items: { tag: string; count: number }[] }>(`/material-catalog/tags?${new URLSearchParams({ category_id: category, kind })}`),
  select: (items: MaterialRef[], category_id?: string) => api<{ items: MaterialItem[] }>("/material-catalog/selection", json({ items: refs(items), category_id })),
  analyze: (items: MaterialRef[], force = false) => api("/material-catalog/analyze", json({ items: refs(items), force })),
  cancel: (id: string) => api(`/material-catalog/analysis/${encodeURIComponent(id)}/cancel`, json({})),
  save: (item: MaterialItem) => api<{ item: MaterialItem }>(`/material-catalog/items/${encodeURIComponent(item.id)}`,
    json({ name: item.name, category_id: item.category_id, description: item.description, tags: item.tags, expected_version: item.version }, "PUT")),
  category: (name: string, id?: string) => api(`/material-catalog/categories${id ? `/${encodeURIComponent(id)}` : ""}`, json({ name }, id ? "PUT" : "POST")),
  settings: () => api<{ auto_analyze: boolean }>("/material-catalog/settings"),
  setAuto: (auto_analyze: boolean) => api("/material-catalog/settings", json({ auto_analyze }, "PUT")),
  remove: (id: string) => api(`/material-catalog/items/${encodeURIComponent(id)}`, { method: "DELETE" }),
};
