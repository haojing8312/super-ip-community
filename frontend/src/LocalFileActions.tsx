import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { api } from "./api";
import { notificationCenter, notify, notifyFailure } from "./Notifications";
import "./local-file-actions.css";

type FileAction = "reveal" | "directory" | "copy" | "copy-directory" | "save";
const downloadUrl = (fileUrl: string) => `/api/local-files/download?${new URLSearchParams({ file_url: fileUrl })}`;
export async function outputFileAction(fileUrl: string, action: FileAction, copySuccessMessage?: string) {
  try {
    if (action === "save") {
      const save = window.pywebview?.api.save_output_file;
      if (save) {
        const result = await save(fileUrl);
        if (result.status === "saved") notify("文件已保存", "success");
      } else {
        // Preflight gives missing-file/login errors a visible result; the
        // attachment response streams the file without loading it into JS.
        await api(`/local-files/location?${new URLSearchParams({ file_url: fileUrl })}`);
        const link = document.createElement("a");
        link.href = downloadUrl(fileUrl); link.download = "";
        document.body.append(link); link.click(); link.remove();
      }
    } else if ((action === "copy" || action === "copy-directory")) {
      const location = await api<{ path: string; directory: string }>(`/local-files/location?${new URLSearchParams({ file_url: fileUrl })}`);
      await navigator.clipboard.writeText(action === "copy-directory" ? location.directory : location.path);
      if (copySuccessMessage) {
        // Refresh this user action's guidance without stacking duplicate toasts
        // or clearing unrelated errors. Existing callers retain normal deduping.
        const key = "file-copy-guidance";
        for (const message of notificationCenter.snapshot()) {
          if (message.key === key) notificationCenter.dismiss(message.id);
        }
        notificationCenter.resolve(key);
        notify(copySuccessMessage, "success", key, key);
      } else {
        notify(action === "copy-directory" ? "已复制视频所在目录，可粘贴到上传窗口的地址栏" : "已复制文件路径", "success");
      }
    } else {
      const open = window.pywebview?.api.open_output_location;
      if (!open) throw new Error("请在桌面客户端中打开文件目录；浏览器中可复制文件路径。");
      await open(fileUrl, action);
      notify(action === "reveal" ? "已在文件夹中显示文件" : "已打开所在目录", "success");
    }
  } catch (error) {
    const message = typeof error === "string" ? error :
      error && typeof error === "object" && "message" in error ? String(error.message) : "文件操作失败，请重试。";
    notifyFailure(error instanceof Error ? error : new Error(message));
  }
}

export function FileDownloadLink({ fileUrl, children = "下载 / 另存为…", className, role }: {
  fileUrl: string; children?: ReactNode; className?: string; role?: "menuitem";
}) {
  const [busy, setBusy] = useState(false);
  return <a href={downloadUrl(fileUrl)} download className={className} role={role} aria-disabled={busy}
    onClick={async event => {
      event.preventDefault();
      if (busy) return;
      setBusy(true);
      try { await outputFileAction(fileUrl, "save"); } finally { setBusy(false); }
    }}>{busy ? "正在保存…" : children}</a>;
}

export function FileActions({ fileUrl }: { fileUrl: string }) {
  return <div className="local-file-actions"><FileDownloadLink fileUrl={fileUrl} /><FileLocationButton fileUrl={fileUrl} /></div>;
}

export function FileLocationButton({ fileUrl }: { fileUrl: string }) {
  const [busy, setBusy] = useState(false);
  return <button type="button" className="local-file-location" disabled={busy} onClick={async () => {
    if (busy) return;
    setBusy(true);
    try { await outputFileAction(fileUrl, "reveal"); } finally { setBusy(false); }
  }}>在文件夹中显示</button>;
}

type Menu = { fileUrl: string; x: number; y: number; video?: HTMLVideoElement; host: Element };

/** Route manifest comes from the same backend registrations that serve files. */
export default function LocalFileMenu({ fileRoutes }: { fileRoutes?: string[] } = {}) {
  const [menu, setMenu] = useState<Menu | null>(null);
  const [busy, setBusy] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let active = true;
    let routes: RegExp[] = [];
    const configure = (templates: string[]) => {
      if (active) routes = templates.map(template => new RegExp("^" + template.split(/(\{[^}]+\})/)
        .map(part => part.startsWith("{") ? "[^/]+" : part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("") + "$"));
    };
    if (fileRoutes) configure(fileRoutes);
    else void api<{ routes: string[] }>("/local-files/routes").then(result => configure(result.routes)).catch(notifyFailure);
    const ownedUrl = (raw: string) => {
      const url = new URL(raw, window.location.href);
      if (url.origin !== window.location.origin || url.hash || !routes.some(route => route.test(url.pathname))) return null;
      return url.pathname + url.search;
    };
    // Legacy download links also use the shared operation while pages migrate.
    const download = (event: MouseEvent) => {
      if (!(event.target instanceof Element)) return;
      const link = event.target.closest<HTMLAnchorElement>("a[download]");
      if (!link) return;
      const url = ownedUrl(link.href);
      if (!url) return;
      event.preventDefault(); event.stopPropagation();
      void outputFileAction(url, "save");
    };
    const show = (event: MouseEvent) => {
      if (!(event.target instanceof Element)) return;
      const target = event.target;
      const media = event.target.closest("video,audio,img,a[href]");
      const source = media instanceof HTMLMediaElement ? media.currentSrc || media.getAttribute("src") :
        media instanceof HTMLImageElement ? media.getAttribute("src") : media?.getAttribute("href");
      const raw = source || event.target.closest("[data-file-url]")?.getAttribute("data-file-url");
      if (!raw) return;
      const fileUrl = ownedUrl(raw);
      if (!fileUrl) return;
      event.preventDefault();
      const showMenu = () => setMenu({ fileUrl, x: event.clientX, y: event.clientY,
        host: document.fullscreenElement || target.closest("dialog[open]") || document.body,
        video: media instanceof HTMLVideoElement ? media : undefined });
      // Native fullscreen video paints its own controls above HTML overlays.
      // Return to the same preview before offering desktop file operations.
      if (document.fullscreenElement instanceof HTMLMediaElement) {
        void document.exitFullscreen().then(() => {
          requestAnimationFrame(() => requestAnimationFrame(showMenu));
        }).catch(notifyFailure);
      } else showMenu();
    };
    const closeOutside = (event: PointerEvent) => { if (!panel.current?.contains(event.target as Node)) setMenu(null); };
    const close = () => setMenu(null);
    document.addEventListener("contextmenu", show);
    document.addEventListener("click", download, true);
    document.addEventListener("pointerdown", closeOutside, true);
    window.addEventListener("resize", close);
    document.addEventListener("scroll", close, true);
    return () => {
      active = false;
      document.removeEventListener("contextmenu", show);
      document.removeEventListener("click", download, true);
      document.removeEventListener("pointerdown", closeOutside, true);
      window.removeEventListener("resize", close);
      document.removeEventListener("scroll", close, true);
    };
  }, [fileRoutes]);
  useLayoutEffect(() => {
    if (!menu || !panel.current) return;
    const node = panel.current;
    // Dialogs and fullscreen video occupy the browser's top layer. A manual
    // popover keeps file operations visible above them; dialog ancestry keeps
    // the menu inside the modal's focus boundary.
    if (typeof node.showPopover === "function") node.showPopover();
    node.style.left = `${Math.max(8, Math.min(menu.x, window.innerWidth - node.offsetWidth - 8))}px`;
    node.style.top = `${Math.max(8, Math.min(menu.y, window.innerHeight - node.offsetHeight - 8))}px`;
    node.querySelector<HTMLElement>("a,button")?.focus({ preventScroll: true });
    return () => { if (typeof node.hidePopover === "function" && node.matches(":popover-open")) node.hidePopover(); };
  }, [menu]);
  const perform = async (action: FileAction) => {
    if (!menu || busy) return;
    setBusy(true);
    try { await outputFileAction(menu.fileUrl, action); } finally { setBusy(false); setMenu(null); }
  };
  if (!menu) return null;
  return createPortal(<div ref={panel} className="local-file-menu" popover="manual" role="menu" aria-label="制作文件操作" onKeyDown={event => {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setMenu(null); return; }
    if (event.key === "Tab") { setMenu(null); return; }
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const items = Array.from(panel.current?.querySelectorAll<HTMLElement>('a,button:not(:disabled)') || []);
      const current = items.indexOf(document.activeElement as HTMLElement);
      const index = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 :
        (current + (event.key === "ArrowUp" ? -1 : 1) + items.length) % items.length;
      items[index]?.focus({ preventScroll: true });
    }
  }}>

    <button role="menuitem" disabled={busy} onClick={() => void perform("save")}>下载 / 另存为…</button>
    <button role="menuitem" disabled={busy} onClick={() => void perform("reveal")}>在文件夹中显示</button>
    <button role="menuitem" disabled={busy} onClick={() => void perform("directory")}>打开所在目录</button>
    <button role="menuitem" disabled={busy} onClick={() => void perform("copy")}>复制文件路径</button>
    {menu.video && <><div className="local-file-menu-divider" /><button role="menuitem" onClick={() => {
      if (menu.video!.paused) void menu.video!.play().catch(notifyFailure); else menu.video!.pause(); setMenu(null);
    }}>{menu.video.paused ? "播放" : "暂停"}</button><div className="local-file-speeds" aria-label="播放速度">{[0.5, 1, 1.5, 2].map(rate =>
      <button key={rate} role="menuitemradio" aria-checked={menu.video!.playbackRate === rate} onClick={() => { menu.video!.playbackRate = rate; setMenu(null); }}>{rate}×</button>)}</div>
      {document.pictureInPictureEnabled && <button role="menuitem" onClick={() => {
        void menu.video!.requestPictureInPicture().catch(notifyFailure); setMenu(null);
      }}>画中画</button>}</>}
  </div>, menu.host);
}
