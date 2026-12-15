import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ProductionModal } from "./production/common";
import "./async-task-notice.css";

/** Reserve one status row; asynchronous detail never becomes a business-grid item. */
export default function AsyncTaskNotice({ label, active, children, scopeKey }: { label: string; active: boolean; children: ReactNode; scopeKey?: string }) {
  const identity = JSON.stringify([scopeKey, label]);
  const [open, setOpen] = useState<string | null>(null);
  const host = useRef<HTMLDivElement>(null);
  const [parentDisabled, setParentDisabled] = useState(false);
  useEffect(() => { setOpen(null); }, [active, identity]);
  useEffect(() => {
    // Portals leave their original fieldset: mirror that native disabled guard.
    const parents: HTMLFieldSetElement[] = [];
    for (let node = host.current?.parentElement; node; node = node.parentElement) {
      if (node instanceof HTMLFieldSetElement) parents.push(node);
    }
    const update = () => setParentDisabled(parents.some(node => node.disabled));
    const observer = new MutationObserver(update);
    for (const parent of parents) observer.observe(parent, { attributes: true, attributeFilter: ["disabled"] });
    update();
    return () => observer.disconnect();
  }, []);
  return <div ref={host} className="async-task-notice" data-active={active ? "true" : "false"}>
    <div className="async-task-notice-row" aria-hidden={!active} style={{ visibility: active ? "visible" : "hidden" }}>
      <span role={active ? "status" : undefined} title={label}>{active ? label : ""}</span>
      <button type="button" className="text-button" tabIndex={active ? 0 : -1} disabled={!active} aria-haspopup="dialog" onClick={() => setOpen(identity)}>查看详情</button>
    </div>
    {active && open === identity && createPortal(<div className="async-task-notice-modal"><ProductionModal title={label} onClose={() => setOpen(null)}>
      <fieldset className="async-task-notice-details" disabled={parentDisabled}>{children}</fieldset>
    </ProductionModal></div>, document.body)}
  </div>;
}
