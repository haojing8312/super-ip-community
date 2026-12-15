import { api, ApiError } from "./api";
export type KnowledgeDocument = { id: string; title: string; version: number; published_version: number | null; enabled: number; expired: boolean; has_unpublished_changes: boolean; content?: string; expires_at: string | null; source: string };
export type ReceptionPolicy = { version: number; name: string; instructions: string; document_ids: string[] };
export type ReplyReference = { id: string; document_id: string; title: string; version: number; paragraph: number; quote: string };
export type CustomerInquiry = { id: string; label: string; incoming: string; version: number; created_at: string; knowledge_changed: boolean; reply: { answer: string; handoff: boolean; references: ReplyReference[]; created_at: string } | null };
export const customerApi = {
  documents: () => api<{ items: KnowledgeDocument[] }>("/customer-service/documents"),
  document: (id: string) => api<KnowledgeDocument>(`/customer-service/documents/${id}`),
  saveDocument: (id: string | null, body: object) => api<KnowledgeDocument>(`/customer-service/documents${id ? `/${id}` : ""}`, { method: id ? "PUT" : "POST", body: JSON.stringify(body) }),
  publish: (doc: KnowledgeDocument, action: "publish" | "withdraw") => api<KnowledgeDocument>(`/customer-service/documents/${doc.id}/${action}`, { method: "POST", body: JSON.stringify({ expected_version: doc.version }) }),
  policy: () => api<ReceptionPolicy>("/customer-service/policy"),
  savePolicy: (value: ReceptionPolicy) => api<ReceptionPolicy>("/customer-service/policy", { method: "PUT", body: JSON.stringify({ expected_version: value.version, name: value.name, instructions: value.instructions, document_ids: value.document_ids }) }),
  inquiries: () => api<{ items: CustomerInquiry[] }>("/customer-service/inquiries"),
  inquiry: (id: string) => api<CustomerInquiry>(`/customer-service/inquiries/${id}`),
  createInquiry: (label: string, incoming: string) => api<CustomerInquiry>("/customer-service/inquiries", { method: "POST", body: JSON.stringify({ label, incoming }) }),
};
export async function importKnowledge(file: File): Promise<{ document: KnowledgeDocument; warnings: string[] }> {
  const data = new FormData(); data.append("file", file);
  const response = await fetch("/api/customer-service/imports", { method: "POST", body: data, signal: AbortSignal.timeout(60000) });
  const body = await response.json();
  if (!response.ok) throw new ApiError(response.status, body.error?.code || "import_failed", body.error?.message || "资料导入未完成，请重试。");
  return body;
}
export async function generateCustomerReply(item: CustomerInquiry, signal: AbortSignal, onStatus: (message: string) => void): Promise<CustomerInquiry> {
  const response = await fetch(`/api/customer-service/inquiries/${item.id}/reply`, { method: "POST", headers: { "Content-Type": "application/json" }, signal, body: JSON.stringify({ expected_version: item.version, request_id: crypto.randomUUID() }) });
  if (!response.ok) { const body = await response.json(); throw new ApiError(response.status, body.error?.code || "reply_failed", body.error?.message || "回复未完成，请重试。"); }
  if (!response.body) throw new Error("没有收到回复，请重试。");
  const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = ""; let result: CustomerInquiry | null = null;
  try {
    while (true) {
      const { value, done } = await reader.read(); buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n"); buffer = lines.pop() || "";
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === "error") throw new Error(event.message);
        if (event.type === "status" || event.type === "progress") onStatus(event.message);
        if (event.type === "result") result = event.inquiry;
      }
      if (done) break;
    }
  } finally { await reader.cancel().catch(() => undefined); reader.releaseLock(); }
  if (!result) throw new Error("回复未完成，原咨询和已保存回复均保留，请重试。");
  return result;
}
