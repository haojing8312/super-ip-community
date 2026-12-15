/** A single read-only reconnect loop; never replays a business submission. */
export type ReconnectSession = { status: string; user?: { id: string }; local_file_routes?: string[] };
type Snapshot = { phase: "connected" | "waiting" | "connecting"; retryAt: number; attempt: number };
type Clock = { now: () => number; schedule: (fn: () => void, delay: number) => ReturnType<typeof setTimeout>; cancel: (id: ReturnType<typeof setTimeout>) => void };
const clock: Clock = { now: () => Date.now(), schedule: (fn, delay) => setTimeout(fn, delay), cancel: id => clearTimeout(id) };

async function probe(timeout = 20000): Promise<ReconnectSession> {
  const response = await fetch("/api/session", { credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(timeout) });
  const body = await response.json();
  if ([401, 403].includes(response.status) && ["login_required", "invalid_session", "account_disabled", "membership_expired", "unauthenticated"].includes(body.error?.code)) return { status: "login_required" };
  if (!response.ok || !(body.status === "login_required" || body.status === "authenticated" && body.user?.id)) throw new Error("reconnect_unavailable");
  return body;
}

export class AccountReconnectController {
  private state: Snapshot = { phase: "connected", retryAt: 0, attempt: 0 };
  private listeners = new Set<() => void>();
  private recovered = new Set<(session: ReconnectSession) => void>();
  private failedReads = new Set<string>();
  private timer: ReturnType<typeof setTimeout> | undefined;
  private generation = 0;
  private verification?: Promise<void>;
  private verifiedAt = -Infinity;
  constructor(private readSession: () => Promise<ReconnectSession> = probe, private time = clock) {}
  snapshot = () => this.state;
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  onRecovered = (listener: (session: ReconnectSession) => void) => { this.recovered.add(listener); return () => { this.recovered.delete(listener); }; };
  private publish(state: Snapshot) { this.state = state; this.listeners.forEach(listener => listener()); }
  unavailable(path?: string) {
    if (path) this.failedReads.add(path.split("?", 1)[0]);
    if (this.state.phase === "connected") this.wait();
  }
  /** A slow resource alone is not proof that the whole service is offline. */
  verify = (path: string): Promise<void> => {
    const generation = this.generation;
    if (this.state.phase !== "connected") { this.unavailable(path); return Promise.resolve(); }
    if (this.verification) return this.verification.then(() => {
      if (generation === this.generation && this.state.phase !== "connected") this.unavailable(path);
    });
    if (this.time.now() - this.verifiedAt < 3000) return Promise.resolve();
    const pending = Promise.resolve().then(async () => {
      try {
        const health = await fetch("/api/health", { cache: "no-store", signal: AbortSignal.timeout(3000) });
        if (!health.ok || (await health.json()).status !== "ok") throw new Error("local_unavailable");
        await probe(5000);
        if (generation === this.generation) this.verifiedAt = this.time.now();
      } catch {
        if (generation === this.generation) this.unavailable(path);
      }
    }).finally(() => { if (this.verification === pending) this.verification = undefined; });
    this.verification = pending;
    return pending;
  };
  pauseRead(path: string) {
    const route = path.split("?", 1)[0];
    return this.state.phase !== "connected" && route !== "/session" && !route.startsWith("/support/") && this.failedReads.has(route);
  }
  private wait() {
    this.publish({ ...this.state, phase: "waiting", retryAt: this.time.now() + 30000 });
    this.timer = this.time.schedule(() => { void this.retry(); }, 30000);
  }
  reset = () => {
    this.generation++;
    this.verification = undefined;
    this.verifiedAt = -Infinity;
    if (this.timer !== undefined) this.time.cancel(this.timer);
    this.timer = undefined;
    this.failedReads.clear();
    this.publish({ phase: "connected", retryAt: 0, attempt: 0 });
  };
  retry = async () => {
    if (this.state.phase !== "waiting") return;
    if (this.timer !== undefined) this.time.cancel(this.timer);
    this.timer = undefined;
    const generation = this.generation;
    this.publish({ phase: "connecting", retryAt: 0, attempt: this.state.attempt + 1 });
    try {
      const session = await this.readSession();
      if (generation !== this.generation) return;
      this.reset();
      this.recovered.forEach(listener => listener(session));
    } catch {
      if (generation === this.generation) this.wait();
    }
  };
}

export const accountReconnect = new AccountReconnectController();
