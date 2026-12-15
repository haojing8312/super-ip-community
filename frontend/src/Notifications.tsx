import { useCallback, useEffect, useId, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { accountReconnect } from "./account-reconnect";
import { failureInfo, failureMessage, isCancelled, isConnectionError, isSubmissionUnknown } from "./feedback-policy";
import { subscribeReads, currentRead, type RequestContext } from "./request-state";
import { NotificationCenter, type MessageKind } from "./notification-center";
import "./notifications.css";

export const notificationCenter = new NotificationCenter();
subscribeReads(event => { if (event.ok) notificationCenter.resolve(event.path); });
accountReconnect.onRecovered(() => notificationCenter.resolve("connection"));
export function notify(text: string, kind: MessageKind = "info", key = `${kind}:${text}`, path?: string) {
  notificationCenter.show(text, kind, key, path);
}
export function notifyFailure(failure: unknown, fallback = "操作未完成，请稍后重试。", scope = "operation") {
  if (isCancelled(failure)) return;
  if (isConnectionError(failure) && accountReconnect.snapshot().phase !== "connected") return;
  const context = (failure as { context?: RequestContext } | null)?.context;
  const path = (context ? `${context.path}${context.method === "GET" ? "" : `:${context.method}:${context.sequence}`}` : undefined) || (isConnectionError(failure) ? "connection" : undefined);
  notify(failureMessage(failure, fallback), "error", `${scope}:${path || ""}:${failureInfo(failure).code || failureMessage(failure, fallback)}`, path);
}

export function useTransientNotice(active = true): [string, (text: string) => void] {
  const show = useNoticeSender(active, "success");
  return ["", show];
}
function useNoticeSender(active: boolean, kind: MessageKind) {
  const scope = useId();
  const enabled = useRef(active); enabled.current = active;
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  return useCallback((text: string) => {
    if (text && alive.current && enabled.current && !document.hidden) notify(text, kind, `${scope}:${kind}:${text}`);
  }, [scope, kind]);
}
/** Neutral operation feedback; important failures stay beside their operation. */
type NoticeSender = ((text: string) => void) & { failure: (error: unknown) => void };
export function useFeedbackNotice(active = true): [string, NoticeSender] {
  const show = useNoticeSender(active, "info");
  const [error, setError] = useScopedError();
  const enabled = useRef(active); enabled.current = active;
  const send = useCallback((text: string) => { if (!text) setError(""); else show(text); }, [show, setError]);
  const failure = useCallback((value: unknown) => { if (enabled.current) setError(value); }, [setError]);
  return [error, Object.assign(send, { failure })];
}
/** Read failures resolve only when the same resource is read successfully again. */
export function useScopedError(): [string, (value: unknown) => void] {
  const [failure, update] = useState<unknown>(null);
  const current = useRef(failure); current.current = failure;
  const set = useCallback((value: unknown) => {
    if (isCancelled(value)) return;
    const context = (value as { context?: RequestContext } | null)?.context;
    if (context?.method === "GET" && !currentRead(context)) return;
    current.current = value; update(value);
  }, []);
  useEffect(() => subscribeReads(event => {
    const context = (current.current as { context?: RequestContext } | null)?.context;
    if (event.ok && context?.method === "GET" && event.path === context.path && event.epoch === context.epoch && event.sequence >= context.sequence) { current.current = null; update(null); }
  }), []);
  if (!failure) return ["", set];
  const message = typeof failure === "string" ? failure : failureMessage(failure);
  return [isConnectionError(failure) && !isSubmissionUnknown(failure) ? "记录暂未更新，请稍后重新读取。" : message, set];
}

export default function NotificationViewport() {
  const messages = useSyncExternalStore(notificationCenter.subscribe, notificationCenter.snapshot);
  const [portalRoot, setPortalRoot] = useState<HTMLElement>(() => document.body);
  useEffect(() => {
    // A native modal makes the rest of the document inert. Keep messages in
    // the newest open modal so they remain visible and keyboard-accessible.
    const opened = new WeakMap<Element, number>();
    let sequence = 0;
    const isModal = (dialog: HTMLDialogElement) => {
      try { return dialog.matches(":modal"); } catch { return dialog.open; }
    };
    const update = (records: MutationRecord[] = []) => {
      for (const record of records) {
        if (record.type === "attributes" && record.target instanceof HTMLDialogElement && isModal(record.target)) opened.set(record.target, ++sequence);
      }
      const dialogs = [...document.querySelectorAll<HTMLDialogElement>("dialog[open]")].filter(isModal);
      for (const dialog of dialogs) if (!opened.has(dialog)) opened.set(dialog, ++sequence);
      dialogs.sort((a, b) => opened.get(a)! - opened.get(b)!);
      setPortalRoot(dialogs.at(-1) || document.body);
    };
    const observer = new MutationObserver(update);
    observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["open"] });
    update();
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const running = messages.filter(item => !item.paused);
    if (!running.length) return;
    const delay = Math.max(0, Math.min(...running.map(item => item.remaining - (Date.now() - item.updatedAt))));
    const timer = window.setTimeout(() => notificationCenter.tick(), delay);
    return () => window.clearTimeout(timer);
  }, [messages]);
  return createPortal(<div className="app-notifications" aria-label="消息提醒">
    {messages.map(item => <div key={item.id} className={`app-toast app-toast-${item.kind}`} role={item.kind === "error" ? "alert" : "status"}
      onMouseEnter={() => notificationCenter.pause(item.id, true)} onMouseLeave={event => { if (!event.currentTarget.contains(document.activeElement)) notificationCenter.pause(item.id, false); }}
      onFocus={() => notificationCenter.pause(item.id, true)} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null) && !event.currentTarget.matches(":hover")) notificationCenter.pause(item.id, false); }}>
      <span aria-hidden="true" className="app-toast-icon">{item.kind === "error" ? "!" : item.kind === "success" ? "✓" : "i"}</span>
      <span>{item.text}</span><button type="button" aria-label="关闭消息提醒" onClick={() => notificationCenter.dismiss(item.id)}>×</button>
    </div>)}
  </div>, portalRoot);
}
