import { useEffect, useMemo, useRef, useState } from "react";
import type { WorkbenchDestination } from "./WorkbenchHome";
import type { WorkbenchDetailTarget } from "./WorkbenchDetailDrawer";

export type WorkbenchSearchEntry = {
  id: string;
  kind: string;
  title: string;
  subtitle: string;
  destination: WorkbenchDestination;
  detail?: WorkbenchDetailTarget;
};

/** Adapted from person_dashboard's MIT-licensed SearchPalette. */
export default function WorkbenchSearch({
  open,
  entries,
  onClose,
  onSelect,
}: {
  open: boolean;
  entries: WorkbenchSearchEntry[];
  onClose: () => void;
  onSelect: (entry: WorkbenchSearchEntry) => void;
}) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const results = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase("zh-CN");
    const matches = needle ? entries
      .map((entry, order) => {
        const title = entry.title.toLocaleLowerCase("zh-CN");
        const kind = entry.kind.toLocaleLowerCase("zh-CN");
        const subtitle = entry.subtitle.toLocaleLowerCase("zh-CN");
        const base = title === needle ? 0 : title.startsWith(needle) ? 1 : title.includes(needle) ? 2 : kind.includes(needle) ? 3 : subtitle.includes(needle) ? 4 : 99;
        return { entry, order, score: base + (entry.kind === "功能" ? 5 : 0) };
      })
      .filter((item) => item.score < 99)
      .sort((left, right) => left.score - right.score || left.order - right.order)
      .map((item) => item.entry) : entries;
    return matches.slice(0, 12);
  }, [entries, query]);

  useEffect(() => {
    if (!open) return;
    returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setQuery("");
    setActiveIndex(0);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const timer = window.setTimeout(() => input.current?.focus(), 30);
    return () => {
      window.clearTimeout(timer);
      document.body.style.overflow = previousOverflow;
      returnFocus.current?.focus();
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        setActiveIndex((current) => Math.min(current + 1, Math.max(0, results.length - 1)));
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        setActiveIndex((current) => Math.max(0, current - 1));
      } else if (event.key === "Enter" && results[activeIndex]) {
        event.preventDefault();
        onSelect(results[activeIndex]);
      } else if (event.key === "Tab") {
        const focusable = [...(dialog.current?.querySelectorAll<HTMLElement>("input,button:not([disabled]),[tabindex]:not([tabindex='-1'])") || [])];
        if (!focusable.length) return;
        const first = focusable[0];
        const last = focusable.at(-1)!;
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeIndex, onClose, onSelect, open, results]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  useEffect(() => {
    setActiveIndex((current) => Math.min(current, Math.max(0, results.length - 1)));
  }, [results.length]);

  if (!open) return null;
  return (
    <>
      <button type="button" className="home-search-backdrop" aria-label="关闭创作搜索" onClick={onClose} />
      <section ref={dialog} className="home-search-palette" role="dialog" aria-modal="true" aria-label="创作搜索">
        <div className="home-search-input-row">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5" /><path d="m16 16 4 4" /></svg>
          <input ref={input} value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索稿件、报告、对标资料与工作区" aria-label="搜索创作内容" />
          <kbd>Esc</kbd>
        </div>
        <div className="home-search-results" role="listbox" aria-label="搜索结果">
          {results.length ? results.map((entry, index) => (
            <button
              type="button"
              role="option"
              aria-selected={index === activeIndex}
              className={`home-search-result${index === activeIndex ? " is-active" : ""}`}
              key={entry.id}
              onMouseEnter={() => setActiveIndex(index)}
              onClick={() => onSelect(entry)}
            >
              <span className="home-search-kind">{entry.kind}</span>
              <span className="home-search-copy"><strong>{entry.title}</strong><small>{entry.subtitle}</small></span>
              <span className="home-search-arrow" aria-hidden="true">↗</span>
            </button>
          )) : (
            <div className="home-search-empty">没有找到“{query.trim()}”。换一个标题、业务词或资料名称试试。</div>
          )}
        </div>
        <footer className="home-search-footer"><span>↑ ↓ 选择</span><span>Enter 打开</span><span>Esc 关闭</span></footer>
      </section>
    </>
  );
}
