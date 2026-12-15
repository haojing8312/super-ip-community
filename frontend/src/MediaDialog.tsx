import { useEffect, useId, useRef, type ReactNode } from "react";
import "./media-library.css";

export interface MediaDialogProps { title: string; onClose: () => void | Promise<void>; children: ReactNode }
/** Native modal supplies keyboard focus containment; caller may confirm unsaved changes in onClose. */
export default function MediaDialog({ title, onClose, children }: MediaDialogProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const element = dialog.current;
    element?.showModal();
    return () => { element?.close(); if (trigger?.isConnected) trigger.focus(); };
  }, []);
  return <dialog ref={dialog} className="ml-dialog" aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); void onClose(); }}
    onClick={event => {
      if (event.target !== event.currentTarget) return;
      const rect = event.currentTarget.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) void onClose();
    }}>
    <header className="ml-dialog-header"><h2 id={titleId}>{title}</h2><button type="button" className="ml-close" aria-label={`关闭${title}`} onClick={() => void onClose()}>×</button></header>
    <div className="ml-dialog-content">{children}</div>
  </dialog>;
}
