import { useEffect, useRef } from "react";
import PrismScene from "./PrismScene";

type NextAction = { label: string; detail: string; onSelect: () => void };
type DirectAction = { label: string; onSelect: () => void };

export default function ShowcaseHeader({ loading, onRefresh, nextAction, directAction }: { loading: boolean; onRefresh: () => void; nextAction?: NextAction | null; directAction?: DirectAction | null }) {
  const header = useRef<HTMLElement>(null);
  useEffect(() => {
    const root = header.current?.closest<HTMLElement>(".workbench-home");
    if (!root) return;
    root.dataset.effects = "on";
    const fine = matchMedia("(hover: hover) and (pointer: fine)");
    let card: HTMLElement | null = null;
    let frame = 0;
    let x = .5, y = .5;
    function clear() {
      cancelAnimationFrame(frame); frame = 0;
      if (card) {
        card.removeAttribute("data-lit");
        ["--light-x", "--light-y"].forEach(key => card!.style.removeProperty(key));
      }
      card = null;
    }
    function move(event: PointerEvent) {
      if (!fine.matches || event.pointerType === "touch") return;
      const target = event.target instanceof Element ? event.target.closest<HTMLElement>(".workbench-card") : null;
      if (!target || !root!.contains(target) || target.matches(":disabled")) { clear(); return; }
      if (card !== target) { clear(); card = target; }
      const box = target.getBoundingClientRect();
      x = Math.max(0, Math.min(1, (event.clientX - box.left) / box.width));
      y = Math.max(0, Math.min(1, (event.clientY - box.top) / box.height));
      if (!frame) frame = requestAnimationFrame(() => {
        frame = 0;
        if (!card) return;
        card.dataset.lit = "true";
        card.style.setProperty("--light-x", `${x * 100}%`);
        card.style.setProperty("--light-y", `${y * 100}%`);
      });
    }
    function out(event: PointerEvent) {
      if (card && !(event.relatedTarget instanceof Node && card.contains(event.relatedTarget))) clear();
    }
    root.addEventListener("pointermove", move, { passive: true });
    root.addEventListener("pointerout", out, { passive: true });
    return () => { clear(); root.removeEventListener("pointermove", move); root.removeEventListener("pointerout", out); delete root.dataset.effects; };
  }, []);

  return (
    <header ref={header} className="showcase-header">
      <div className="showcase-copy">
        <h1>工作台总览</h1>
        <p className="showcase-lead">{nextAction?.detail || "查看当前进度，继续已有工作，或开始一篇新稿件。"}</p>
        <div className="showcase-controls">
          <button className="showcase-next" type="button" onClick={nextAction?.onSelect} disabled={!nextAction}>
            {nextAction?.label || (loading ? "正在同步进度…" : "请选择下方任务")}
            <span aria-hidden="true">↗</span>
          </button>
          {directAction && <button className="secondary showcase-direct" type="button" onClick={directAction.onSelect}>
            {directAction.label}
            <span aria-hidden="true">↗</span>
          </button>}
          <button className="secondary workbench-refresh" type="button" onClick={onRefresh} disabled={loading}>
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M16 8a6 6 0 1 0-.4 5M16 3v5h-5" strokeLinecap="round" strokeLinejoin="round"/></svg>
            {loading ? "正在刷新…" : "刷新进度"}
          </button>
        </div>
      </div>
      <div className="showcase-art">
        <span className="showcase-monogram" aria-hidden="true">IP</span>
        <div className="showcase-orbit-grid" aria-hidden="true" />
        <PrismScene />
      </div>
    </header>
  );
}
