import { createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import "./confirm-dialog.css";

export type ConfirmOptions = {
  title: string;
  message: string;
  content?: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  tone?: "default" | "danger";
  context?: string;
  details?: readonly string[];
  summary?: readonly { label: string; value: string }[];
  note?: string;
  signal?: AbortSignal;
};

type PendingConfirmation = {
  id: symbol;
  owner: symbol;
  options: ConfirmOptions;
  trigger: HTMLElement | null;
  parentDialog: HTMLDialogElement | null;
  resolve: (accepted: boolean) => void;
  detach: () => void;
};

type ConfirmationService = {
  request: (owner: symbol, options: ConfirmOptions) => Promise<boolean>;
  cancel: (owner: symbol) => void;
};

const ConfirmationContext = createContext<ConfirmationService | null>(null);

/** One explicit decision at a time. Never queue a stale destructive action. */
export function ConfirmDialogProvider({ children }: { children: ReactNode }) {
  const [pending, setPending] = useState<PendingConfirmation | null>(null);
  const current = useRef<PendingConfirmation | null>(null);
  const mounted = useRef(true);
  const finish = useCallback((id: symbol, accepted: boolean) => {
    const entry = current.current;
    if (!entry || entry.id !== id) return;
    current.current = null;
    entry.detach();
    if (mounted.current) setPending(null);
    entry.resolve(accepted && !entry.options.signal?.aborted);
  }, []);
  const request = useCallback((owner: symbol, options: ConfirmOptions) => {
    if (!mounted.current || current.current || options.signal?.aborted) return Promise.resolve(false);
    return new Promise<boolean>(resolve => {
      const id = Symbol("confirmation");
      const abort = () => finish(id, false);
      const entry: PendingConfirmation = {
        id, owner, options, resolve,
        trigger: document.activeElement instanceof HTMLElement ? document.activeElement : null,
        parentDialog: [...document.querySelectorAll<HTMLDialogElement>("dialog[open]")].at(-1) || null,
        detach: () => options.signal?.removeEventListener("abort", abort),
      };
      current.current = entry;
      options.signal?.addEventListener("abort", abort, { once: true });
      setPending(entry);
    });
  }, [finish]);
  const cancel = useCallback((owner: symbol) => {
    if (current.current?.owner === owner) finish(current.current.id, false);
  }, [finish]);
  useLayoutEffect(() => {
    mounted.current = true;
    // StrictMode can cancel an effect request before its state update commits.
    setPending(current.current);
    return () => {
      mounted.current = false;
      if (current.current) finish(current.current.id, false);
    };
  }, [finish]);
  const service = useMemo(() => ({ request, cancel }), [request, cancel]);
  return <ConfirmationContext.Provider value={service}>
    {children}
    {pending && createPortal(<Confirmation entry={pending} onFinish={finish} />, document.body)}
  </ConfirmationContext.Provider>;
}

/** Leaving/unmounting the originating page cancels its pending decision. */
export function useConfirmDialog(active = true) {
  const service = useContext(ConfirmationContext);
  if (!service) throw new Error("useConfirmDialog requires ConfirmDialogProvider");
  const owner = useRef(Symbol("confirmation-owner"));
  const available = useRef(active);
  available.current = active;
  useEffect(() => {
    available.current = active;
    if (!active) service.cancel(owner.current);
    return () => {
      available.current = false;
      service.cancel(owner.current);
    };
  }, [active, service]);
  return useCallback((options: ConfirmOptions) => available.current
    ? service.request(owner.current, options) : Promise.resolve(false), [service]);
}

function Confirmation({ entry, onFinish }: { entry: PendingConfirmation; onFinish: (id: symbol, accepted: boolean) => void }) {
  const element = useRef<HTMLDialogElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const messageId = useId();
  const detailsId = useId();
  const summaryId = useId();
  const noteId = useId();
  const options = entry.options;
  useLayoutEffect(() => {
    const dialog = element.current;
    if (!dialog) return;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    if (!dialog.open) dialog.showModal();
    cancelButton.current?.focus({ preventScroll: true });
    return () => {
      dialog.close();
      document.body.style.overflow = overflow;
      const trigger = entry.trigger;
      if (trigger && trigger !== document.body && trigger.isConnected && trigger.getClientRects().length && !trigger.closest("[hidden], [inert]")) {
        trigger.focus({ preventScroll: true });
      } else if (entry.parentDialog?.open) {
        // Async loading may have replaced the original button in a parent modal.
        const fallback = entry.parentDialog.querySelector<HTMLElement>("button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex='0']");
        (fallback || entry.parentDialog).focus({ preventScroll: true });
      }
    };
  }, [entry]);
  const settle = (accepted: boolean) => {
    element.current?.close();
    onFinish(entry.id, accepted);
  };
  return <dialog ref={element} className="app-confirm-dialog" data-tone={options.tone || "default"}
    aria-labelledby={titleId} aria-describedby={[messageId, options.summary?.length ? summaryId : "", options.details?.length ? detailsId : "", options.note ? noteId : ""].filter(Boolean).join(" ")} aria-modal="true"
    onKeyDown={event => {
      if (event.key !== "Tab" || event.altKey || event.ctrlKey || event.metaKey) return;
      const buttons = [...event.currentTarget.querySelectorAll<HTMLElement>("button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex='0']")];
      const first = buttons[0];
      const last = buttons[buttons.length - 1];
      if (!first || !last) return;
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }}
    onCancel={event => { event.preventDefault(); settle(false); }}
    onClose={() => { if (!element.current?.open) onFinish(entry.id, false); }}
    onClick={event => {
      if (event.target !== event.currentTarget) return;
      const rect = event.currentTarget.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) settle(false);
    }}>
    <div className="app-confirm-content">
      {options.context && <p className="app-confirm-context">{options.context}</p>}
      <h2 id={titleId}>{options.title}</h2>
      {options.content ? <div id={messageId}>{options.content}</div> : <p id={messageId} className="app-confirm-message">{options.message}</p>}
      {!!options.summary?.length && <dl id={summaryId} className="app-confirm-summary">{options.summary.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>}
      {!!options.details?.length && <ol id={detailsId} className="app-confirm-details">{options.details.map((detail, index) => <li key={index}>{detail}</li>)}</ol>}
      {options.note && <p id={noteId} className="app-confirm-note">{options.note}</p>}
    </div>
    <footer className="app-confirm-actions">
      <button type="button" ref={cancelButton} className="app-confirm-button app-confirm-cancel" onClick={() => settle(false)}>{options.cancelLabel || "取消"}</button>
      <button type="button" className="app-confirm-button app-confirm-accept" onClick={() => settle(true)}>{options.confirmLabel}</button>
    </footer>
  </dialog>;
}
