import { useEffect, useRef, useState, type MouseEvent } from "react";
import { createPortal } from "react-dom";

/** A selectable caption with a copy menu even when the desktop disables native menus. */
export default function PublishCopyText({ text, label, onCopy }: {
  text: string; label: string; onCopy: (text: string, label: string) => Promise<void>;
}) {
  const content = useRef<HTMLParagraphElement>(null), panel = useRef<HTMLDivElement>(null);
  const [menu, setMenu] = useState<{ x: number; y: number; selected: string } | null>(null);
  useEffect(() => { setMenu(null); }, [text]);
  useEffect(() => {
    if (!menu) return;
    const element = panel.current;
    element?.showPopover();
    if (element) {
      const bounds = element.getBoundingClientRect();
      element.style.left = `${Math.max(6, Math.min(menu.x, innerWidth - bounds.width - 6))}px`;
      element.style.top = `${Math.max(6, Math.min(menu.y, innerHeight - bounds.height - 6))}px`;
      element.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus({ preventScroll: true });
    }
    const outside = (event: PointerEvent) => { if (!panel.current?.contains(event.target as Node)) setMenu(null); };
    const close = () => setMenu(null);
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [menu]);
  const show = (event: MouseEvent) => {
    event.preventDefault(); event.stopPropagation();
    const selection = window.getSelection();
    const ownSelection = selection && !selection.isCollapsed && content.current?.contains(selection.anchorNode)
      && content.current.contains(selection.focusNode);
    const bounds = event.currentTarget.getBoundingClientRect();
    setMenu({ x: event.clientX || bounds.left, y: event.clientY || bounds.top,
      selected: ownSelection ? selection.toString() : "" });
  };
  const restoreFocus = () => content.current?.focus({ preventScroll: true });
  return <>
    <p ref={content} className="manual-copy-text" tabIndex={0} aria-label={`${label}，可选中复制`} onContextMenu={show}>{text || "未填写"}</p>
    {menu && createPortal(<div ref={panel} className="manual-copy-menu" popover="manual" role="menu" aria-label={`${label}文字操作`}
      onPointerDown={event => event.preventDefault()} onKeyDown={event => {
        if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setMenu(null); restoreFocus(); }
        else if (event.key === "Tab") setMenu(null);
        else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
          event.preventDefault();
          const items = Array.from(panel.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") || []);
          const current = items.indexOf(document.activeElement as HTMLButtonElement);
          const index = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
            : (current + (event.key === "ArrowUp" ? -1 : 1) + items.length) % items.length;
          items[index]?.focus();
        }
      }}>
      <button type="button" role="menuitem" disabled={!menu.selected} onClick={() => {
        const selected = menu.selected; setMenu(null); restoreFocus(); void onCopy(selected, "所选文字");
      }}>复制所选文字</button>
      <button type="button" role="menuitem" disabled={!text} onClick={() => {
        setMenu(null); restoreFocus();
        if (content.current) { const range = document.createRange(); range.selectNodeContents(content.current);
          const selection = window.getSelection(); selection?.removeAllRanges(); selection?.addRange(range); }
      }}>全选</button>
    </div>, document.body)}
  </>;
}
