import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import { accountReconnect } from "./account-reconnect";
import { ResourceReadState, isAuthenticationError, isCancelled } from "./feedback-policy";

const refreshQueue: Array<() => Promise<unknown>> = [];
let refreshing = 0;
function drain() {
  while (refreshing < 2 && refreshQueue.length) {
    const action = refreshQueue.shift()!; refreshing++;
    void Promise.resolve().then(action).catch(() => {}).finally(() => { refreshing--; drain(); });
  }
}
export function useReadFeedback(scope: string, active: boolean, refresh?: () => unknown | Promise<unknown>) {
  const holder = useRef({ scope, state: new ResourceReadState() });
  if (holder.current.scope !== scope) { holder.current.state.invalidate(); holder.current = { scope, state: new ResourceReadState() }; }
  const state = holder.current.state;
  useSyncExternalStore(state.subscribe, state.snapshot);
  const latest = useRef({ active, refresh }); latest.current = { active, refresh };
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; state.invalidate(); }; }, [state]);
  useEffect(() => {
    if (!active) state.invalidate();
  }, [active, state]);
  useEffect(() => {
    let queued = false;
    const wake = () => {
      if (queued || !latest.current.active || !latest.current.refresh || document.hidden) return;
      queued = true;
      refreshQueue.push(async () => { queued = false; if (alive.current && latest.current.active && !document.hidden) await latest.current.refresh?.(); }); drain();
    };
    const stop = accountReconnect.onRecovered(session => { if (session.status === "authenticated") wake(); });
    const visible = () => { if (state.values().some(entry => entry.failed)) wake(); };
    document.addEventListener("visibilitychange", visible);
    return () => { stop(); document.removeEventListener("visibilitychange", visible); };
  }, [state]);
  const read = useCallback(async <T,>(key: string, action: () => Promise<T>): Promise<T> => {
    const token = state.begin(key);
    try {
      const value = await action();
      if (!alive.current || holder.current.state !== state || !state.success(token)) throw new DOMException("读取已更新", "AbortError");
      return value;
    } catch (error) {
      if (!alive.current || holder.current.state !== state || !state.current(token)) throw new DOMException("读取已更新", "AbortError");
      state.failure(token, error); if (error && typeof error === "object") Object.assign(error, { readFeedbackManaged: true }); throw error;
    }
  }, [state]);
  return { read, entries: state.values(), failed: state.values().some(entry => entry.failed), scope };
}

export function ReadFeedback({ value, onRetry }: { value: ReturnType<typeof useReadFeedback>; onRetry?: () => void }) {
  const failures = value.entries.filter(entry => entry.failed && !isAuthenticationError({ code: entry.code }) && !isCancelled({ code: entry.code }));
  if (!failures.length) return null;
  const at = failures.map(entry => entry.lastReadAt).filter((at): at is number => at !== null);
  return <div className="read-feedback" role="status"><span>进度暂未更新。{at.length ? `上次更新于 ${new Date(Math.min(...at)).toLocaleTimeString()}。显示上次读取的状态。` : "暂时无法读取最新记录。"}</span>{onRetry && <button type="button" className="text-button" onClick={onRetry}>重新读取</button>}</div>;
}
