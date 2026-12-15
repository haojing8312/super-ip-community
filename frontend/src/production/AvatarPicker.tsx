import MediaPreview from "../MediaPreview";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { productionAssetFile, type ProductionAsset } from "../production-api";
import "./avatar-picker.css";

export function AvatarThumbnail({ asset }: { asset: ProductionAsset }) {
  const holder = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { setVisible(true); observer.disconnect(); }
    }, { rootMargin: "80px" });
    if (holder.current) observer.observe(holder.current);
    return () => observer.disconnect();
  }, []);
  return <span ref={holder} className="avatar-thumb" aria-hidden="true">
    {visible && !failed ? asset.kind === "avatar_image"
      ? <img src={productionAssetFile(asset)} alt="" loading="lazy" onError={() => setFailed(true)} />
      : <MediaPreview src={productionAssetFile(asset)} muted playsInline preload="metadata" onError={() => setFailed(true)} onLoadedMetadata={event => { const video = event.currentTarget; if (Number.isFinite(video.duration) && video.duration > 0) video.currentTime = Math.min(.1, video.duration / 2); }} />
      : <span>{failed ? "预览失败" : asset.kind === "avatar_image" ? "照片" : "视频"}</span>}
  </span>;
}

export default function AvatarPicker({ assets, value, disabled, onChange, label = "选择形象" }: {
  assets: ProductionAsset[]; value: string; disabled?: boolean; onChange: (id: string) => void; label?: string;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [position, setPosition] = useState({ top: 0, left: 0, width: 320, maxHeight: 360 });
  const selected = assets.find(item => item.id === value);
  const matches = assets.filter(item => item.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  function close(restore = false) { setOpen(false); if (restore) trigger.current?.focus(); }
  function choose(index: number) { if (matches[index] && matches[index].available !== false) { onChange(matches[index].id); close(true); } }
  function keys(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Escape") { event.preventDefault(); close(true); }
    else if (event.key === "Tab") close();
    else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      setIndex(previous => event.key === "Home" ? 0 : event.key === "End" ? Math.max(0, matches.length - 1)
        : Math.max(0, Math.min(matches.length - 1, previous + (event.key === "ArrowDown" ? 1 : -1))));
    } else if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); choose(index); }
  }
  useEffect(() => { if (disabled) setOpen(false); }, [disabled]);
  useEffect(() => {
    if (!open) return;
    function locate() {
      const rect = trigger.current?.getBoundingClientRect(); if (!rect) return;
      const width = Math.min(Math.max(rect.width, 280), innerWidth - 24);
      const below = innerHeight - rect.bottom - 16;
      const above = rect.top - 16;
      const upwards = below < 240 && above > below;
      const maxHeight = Math.max(120, Math.min(360, upwards ? above : below));
      setPosition({ width, maxHeight, left: Math.max(12, Math.min(rect.left, innerWidth - width - 12)), top: upwards ? Math.max(12, rect.top - maxHeight - 6) : rect.bottom + 6 });
    }
    function outside(event: PointerEvent) {
      if (event.target instanceof Node && !popup.current?.contains(event.target) && !trigger.current?.contains(event.target)) close();
    }
    locate(); search.current?.focus();
    window.addEventListener("resize", locate); window.addEventListener("scroll", locate, true);
    document.addEventListener("pointerdown", outside);
    return () => { window.removeEventListener("resize", locate); window.removeEventListener("scroll", locate, true); document.removeEventListener("pointerdown", outside); };
  }, [open]);
  useEffect(() => { if (open) document.getElementById(`${id}-option-${index}`)?.scrollIntoView({ block: "nearest" }); }, [open, index, id]);
  return <div className="avatar-picker">
    <button ref={trigger} type="button" className="avatar-picker-trigger" aria-label={label} aria-describedby={`${id}-selected`} aria-haspopup="listbox" aria-expanded={open} aria-controls={open ? `${id}-list` : undefined} disabled={disabled}
      onClick={() => { setQuery(""); setIndex(Math.max(0, assets.findIndex(item => item.id === value))); setOpen(previous => !previous); }}
      onKeyDown={event => { if (["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); setQuery(""); setIndex(Math.max(0, assets.findIndex(item => item.id === value))); setOpen(true); } }}>
      {selected && <AvatarThumbnail key={selected.id} asset={selected} />}<span id={`${id}-selected`} className="avatar-picker-name">{selected?.name || "选择数字人形象"}</span><span aria-hidden="true">⌄</span>
    </button>
    {open && createPortal(<div ref={popup} className="avatar-picker-popup" style={position} onKeyDown={keys} onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null) && !trigger.current?.contains(event.relatedTarget as Node | null)) close();
    }}>
      <input ref={search} role="combobox" aria-label="搜索形象名称" aria-expanded="true" aria-controls={`${id}-list`} aria-activedescendant={matches[index] ? `${id}-option-${index}` : undefined} placeholder="搜索中文名或关键词" value={query} onChange={event => { setQuery(event.target.value); setIndex(0); }} />
      <div id={`${id}-list`} role="listbox" aria-label={label} className="avatar-picker-options">
        {matches.map((asset, i) => <button key={asset.id} id={`${id}-option-${i}`} type="button" role="option" tabIndex={-1} aria-selected={asset.id === value} aria-disabled={asset.available === false} className={i === index ? "is-active" : ""} onMouseMove={() => setIndex(i)} onClick={() => choose(i)}>
          <AvatarThumbnail asset={asset} /><span><strong>{asset.name}</strong><small>{asset.available === false ? asset.reason || "暂不可用" : `${asset.kind === "avatar_image" ? "图片数字人" : "视频数字人"}${asset.width && asset.height ? ` · ${asset.width} × ${asset.height}` : ""}`}</small></span>{asset.id === value && <span aria-hidden="true">✓</span>}
        </button>)}
        {!matches.length && <p className="avatar-picker-empty">{assets.length ? "没有匹配的形象，请换个关键词。" : "还没有此类形象，上传后即可选择。"}</p>}
      </div>
    </div>, trigger.current?.closest("dialog") || document.body)}
  </div>;
}
