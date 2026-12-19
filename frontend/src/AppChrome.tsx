import { useEffect, useId, useRef, useState } from "react";
import type { KeyboardEvent, ReactNode } from "react";
import BrandMark from "./BrandMark";
import { useTenantBrand } from "./TenantBrand";

import ManualOpenPages from "./ManualOpenPages";

import TaskCenter from "./TaskCenter";
import type { TaskTarget } from "./task-records";

export type AppMenuEntry = "home" | "video_copy" | "ai_edit" | "ip" | "plan" | "benchmarks" | "radar" | "creation" | "content" | "publishing" | "reference" | "viral" | "store_replica" | "commerce_replica" | "walking" | "dance" | "omni_reference" | "media" | "voices" | "avatars" | "materials" | "tasks" | "accounts" | "connection" | "settings" | "updates" | "help" | "knowledge" | "customer-service" | "acquisition";
export const APP_MENU_ENTRIES: readonly { id: AppMenuEntry; label: string; icon: string; group?: boolean; section?: string }[] = [
  { id: "video_copy", label: "爆款流水线", icon: "rocket" },
  { id: "ip", label: "我的 IP", icon: "person", group: true, section: "策划与创作" },
  { id: "plan", label: "内容计划", icon: "list-ul" },
  { id: "benchmarks", label: "对标分析", icon: "beaker" },
  { id: "radar", label: "爆款雷达", icon: "lightbulb" },
  { id: "creation", label: "选题与稿件", icon: "pencil" },
  { id: "acquisition", label: "智能获客", icon: "person" },
  { id: "viral", label: "爆款视频复刻", icon: "camera-video", group: true, section: "视频制作" },
  { id: "reference", label: "参考视频改编", icon: "camera-video" },
  { id: "store_replica", label: "探店视频复刻", icon: "camera-video" },
  { id: "commerce_replica", label: "带货视频复刻", icon: "camera-video" },
  { id: "dance", label: "模仿跳舞", icon: "camera-video" },
  { id: "omni_reference", label: "全能参考视频", icon: "camera-video" },
  { id: "media", label: "数字人视频", icon: "camera-video" },
  { id: "ai_edit", label: "AI 剪辑", icon: "camera-video" },
  { id: "content", label: "内容中心", icon: "folder", group: true, section: "内容与资源" },
  { id: "publishing", label: "多渠道发布", icon: "rocket" },
  { id: "materials", label: "素材管理", icon: "image" },
  { id: "voices", label: "声音管理", icon: "volume-up" },
  { id: "avatars", label: "形象管理", icon: "person" },
  { id: "knowledge", label: "企业知识", icon: "folder", group: true, section: "经营支持" },
  { id: "customer-service", label: "客户服务", icon: "person" },
  { id: "settings", label: "设置中心", icon: "gear" },
  { id: "help", label: "帮助", icon: "question-circle" },
];
export function ChromeIcon({ name }: { name: string }) {
  return <img className="chrome-icon" src={new URL(`./reference-clone/icons/${name}.svg`, import.meta.url).href} alt="" aria-hidden="true" />;
}
export function ResourceNavigation({ activePage, onNavigate, isVisible = () => true }: { activePage: string; onNavigate: (entry: AppMenuEntry) => void; isVisible?: (entry: string) => boolean }) {
  const active = ["materials", "voices", "avatars"].includes(activePage);
  const [open, setOpen] = useState(active);
  useEffect(() => { if (active) setOpen(true); }, [active]);
  return <details className="resource-navigation" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="nav-item"><ChromeIcon name="image" />素材库<ChromeIcon name="chevron-down" /></summary>
    <div>{APP_MENU_ENTRIES.filter(item => isVisible(item.id) && ["materials", "voices", "avatars"].includes(item.id)).map(item => <button className={`nav-item${activePage === item.id ? " active" : ""}`} key={item.id} type="button" aria-current={activePage === item.id ? "page" : undefined} onClick={() => onNavigate(item.id)}>{item.label}</button>)}</div>
  </details>;
}
export default function AppChrome({ activePage, userLabel, userId, membershipType, membershipExpiresAt, busy, preparation, onNavigate, taskRequest, onTaskNavigate, onLogout, onQuit, onAuthError }: {
  activePage: string; userLabel: string; userId?: string; membershipType?: string; membershipExpiresAt?: string; busy: boolean; preparation?: ReactNode;
  onNavigate: (entry: AppMenuEntry) => void; taskRequest: number; onTaskNavigate: (target: TaskTarget) => void;
  onLogout: () => void; onQuit?: () => void; onAuthError?: (failure: unknown) => void;
}) {
  const brand = useTenantBrand();
  const [open, setOpen] = useState(false);
  const [index, setIndex] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const items = useRef<(HTMLButtonElement | null)[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const focusMenu = useRef(false);
  const id = useId();
  const actions = [
    { label: "设置中心", run: () => onNavigate("settings"), disabled: busy },
    ...(onQuit ? [{ label: "退出工作台", run: onQuit, disabled: false }] : []),
  ];
  function close(restore = false) { clearTimeout(timer.current); setOpen(false); if (restore) trigger.current?.focus(); }
  function show(focus = false, first = 0) { clearTimeout(timer.current); focusMenu.current = focus; setIndex(first); setOpen(true); if (open && focus) items.current[first]?.focus(); }
  useEffect(() => { if (open && focusMenu.current) items.current[index]?.focus(); }, [open, index]);
  useEffect(() => { close(); }, [activePage]);
  useEffect(() => () => clearTimeout(timer.current), []);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => { if (event.target instanceof Node && !root.current?.contains(event.target)) close(); };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  function keys(event: KeyboardEvent) {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(true); return; }
    if (event.key === "Tab") { close(); return; }
    const next = event.key === "ArrowDown" ? (index + 1) % actions.length : event.key === "ArrowUp" ? (index + actions.length - 1) % actions.length : event.key === "Home" ? 0 : event.key === "End" ? actions.length - 1 : null;
    if (next !== null) { event.preventDefault(); focusMenu.current = true; setIndex(next); items.current[next]?.focus(); }
  }
  return <header className="app-chrome">
    <button type="button" className="chrome-brand" onClick={() => onNavigate("home")} aria-label={`${brand.name}，打开 AI 传媒总部`}><BrandMark /><span>{brand.name}</span></button>
    {preparation && <div className="chrome-preparation">{preparation}</div>}
    <div className="chrome-actions">
      <ManualOpenPages key={`pages-${userId || userLabel}`} />
      <TaskCenter key={`tasks-${userId || userLabel}`} request={taskRequest} onNavigate={onTaskNavigate} onAuthError={onAuthError} />

      <div className="chrome-account-anchor" ref={root}
        onPointerEnter={event => { if (event.pointerType === "mouse") { clearTimeout(timer.current); timer.current = setTimeout(() => show(), 250); } }}
        onPointerLeave={() => { clearTimeout(timer.current); if (!root.current?.contains(document.activeElement)) timer.current = setTimeout(() => close(), 250); }}
        onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) close(); }}>
        <button type="button" className="chrome-account-trigger" ref={trigger} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined} title="个人账号"
          onClick={() => open ? close(true) : show(true)} onKeyDown={event => { if (["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); show(true, event.key === "ArrowUp" ? actions.length - 1 : 0); } else if (event.key === "Escape") close(true); }}>
          <span className="chrome-avatar"><ChromeIcon name="person" /></span><span>{userLabel}</span><ChromeIcon name="chevron-down" />
        </button>
        {open && <div id={id} className="chrome-account-menu" role="menu" aria-label="个人账号" onKeyDown={keys}>
          <div className="chrome-account-summary" role="presentation"><strong>{userLabel}</strong><small>社区版 · 本机工作区</small></div>
          {actions.map((action, i) => <button type="button" role="menuitem" key={action.label} ref={node => { items.current[i] = node; }} tabIndex={i === index ? 0 : -1} aria-disabled={action.disabled || undefined} onFocus={() => setIndex(i)} onClick={() => { if (!action.disabled) { close(true); action.run(); } }}>{action.label}</button>)}
        </div>}
      </div>
    </div>
  </header>;
}
