/** Error classification is independent of rendering and never starts a request. */
type Failure = { status?: number; code?: string; name?: string; message?: string };
export function failureInfo(value: unknown): Failure {
  return value && typeof value === "object" ? value as Failure : {};
}
export const isCancelled = (value: unknown) => ["AbortError", "SupersededRead"].includes(failureInfo(value).name || "") || failureInfo(value).code === "request_cancelled";
export const isAuthenticationError = (value: unknown) => ["login_required", "invalid_session", "account_disabled", "membership_expired", "unauthenticated", "agent_session_changed", "session_expired", "unauthorized"].includes(failureInfo(value).code || "");
export const isConnectionError = (value: unknown) => ["service_unavailable", "control_unavailable"].includes(failureInfo(value).code || "");
export const isSubmissionUnknown = (value: unknown) => ["submission_uncertain", "submission_in_progress", "cloud_submission_pending", "submission_verification_failed"].includes(failureInfo(value).code || "");
export const failureMessage = (value: unknown, fallback = "操作未完成，请重试。") => failureInfo(value).message || fallback;

/** One resource's newer result must never resolve another resource's failure. */
export type ReadEntry = { key: string; sequence: number; lastReadAt: number | null; failed: boolean; code?: string };
export class ResourceReadState {
  private entries = new Map<string, ReadEntry>();
  private epoch = 0;
  private revision = 0;
  private listeners = new Set<() => void>();
  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  snapshot = () => this.revision;
  private publish() { this.revision++; this.listeners.forEach(fn => fn()); }
  begin(key: string) {
    const old = this.entries.get(key);
    const token = { key, sequence: (old?.sequence || 0) + 1, epoch: this.epoch };
    this.entries.set(key, { key, sequence: token.sequence, lastReadAt: old?.lastReadAt ?? null, failed: old?.failed || false, code: old?.code });
    return token;
  }
  current(token: { key: string; sequence: number; epoch: number }) { return token.epoch === this.epoch && token.sequence === this.entries.get(token.key)?.sequence; }
  success(token: ReturnType<ResourceReadState["begin"]>, now = Date.now()) {
    if (!this.current(token)) return false;
    this.entries.set(token.key, { key: token.key, sequence: token.sequence, lastReadAt: now, failed: false }); this.publish(); return true;
  }
  failure(token: ReturnType<ResourceReadState["begin"]>, error: unknown) {
    if (!this.current(token) || isCancelled(error)) return false;
    this.entries.set(token.key, { ...this.entries.get(token.key)!, failed: true, code: failureInfo(error).code }); this.publish(); return true;
  }
  values() { return [...this.entries.values()]; }
  invalidate() { this.epoch++; }
}
