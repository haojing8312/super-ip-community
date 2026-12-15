export type MessageKind = "error" | "success" | "info";
export type Message = { id: number; text: string; kind: MessageKind; key: string; remaining: number; updatedAt: number; paused: boolean; path?: string };
export class NotificationCenter {
  private messages: Message[] = [];
  private seen = new Map<string, { at: number; path?: string; persistent: boolean }>();
  private id = 0;
  private listeners = new Set<() => void>();
  constructor(private now = () => Date.now()) {}
  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  snapshot = () => this.messages;
  private publish(items: Message[]) { this.messages = items; this.listeners.forEach(fn => fn()); }
  show(text: string, kind: MessageKind, key: string, path?: string) {
    if (!text) return;
    const now = this.now();
    for (const [k, entry] of this.seen) if (!entry.persistent && now - entry.at >= 10000) this.seen.delete(k);
    if (this.seen.has(key)) return;
    // Bound session memory; resolved resources remove their own fault cycles.
    if (this.seen.size >= 500) this.seen.delete(this.seen.keys().next().value!);
    this.seen.set(key, { at: now, path, persistent: kind === "error" && !!path });
    this.publish([...this.messages.slice(-1), { id: ++this.id, text, kind, key, remaining: kind === "error" ? 6000 : 4500, updatedAt: now, paused: false, path }]);
  }
  dismiss(id: number) { this.publish(this.messages.filter(item => item.id !== id)); }
  pause(id: number, paused: boolean) {
    const now = this.now();
    this.publish(this.messages.map(item => item.id === id ? { ...item, remaining: item.remaining - (item.paused ? 0 : now - item.updatedAt), updatedAt: now, paused } : item));
  }
  tick() {
    const now = this.now();
    this.publish(this.messages.filter(item => item.paused || item.remaining > now - item.updatedAt));
  }
  resolve(path: string) {
    for (const [key, entry] of this.seen) if (entry.path === path) this.seen.delete(key);
    if (this.messages.some(item => item.path === path)) this.publish(this.messages.filter(item => item.path !== path || item.kind !== "error"));
  }
  clear() { this.seen.clear(); this.publish([]); }
}
