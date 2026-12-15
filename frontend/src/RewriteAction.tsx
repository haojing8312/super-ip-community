import type { ReactNode } from "react";
type Icon = "wand" | "check" | "settings" | "stop";
const paths: Record<Icon, ReactNode> = {
  wand: <><path d="m4 20 12-12 4 4L8 24M14 10l4 4" transform="translate(0 -3)"/><path d="M6 3v4M4 5h4M18 2v4M16 4h4M20 17v4M18 19h4"/></>,
  check: <><path d="M14 3H5v18h14V10M14 3v7h5M14 3l5 7M8 15l2 2 5-5"/></>,
  settings: <><path d="M4 7h7m4 0h5M4 17h3m4 0h9"/><circle cx="13" cy="7" r="2"/><circle cx="9" cy="17" r="2"/></>,
  stop: <rect x="6" y="6" width="12" height="12" rx="2"/>,
};
export default function RewriteAction({ icon, label, hint, disabled, pressed, onClick }: {
  icon: Icon; label: string; hint: string; disabled?: boolean; pressed?: boolean; onClick: () => void;
}) {
  return <span className="vc-icon-action" data-disabled={disabled || undefined}>
    <button type="button" aria-label={label} title={hint} aria-pressed={pressed} disabled={disabled} onClick={onClick}>
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[icon]}</svg>
    </button><span className="vc-action-tooltip" aria-hidden="true">{hint}</span>
  </span>;
}
