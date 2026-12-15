import { useEffect, useRef, useState } from "react";
import { ProductionModal } from "./production/common";
import type { EditEffect } from "./edit-effects-api";
import "./article-source.css";

// Match the exact template revision accepted by article_short.freeze_article.
export const articleTemplate = (effect: EditEffect) => effect.id === "tpl.motiongit-605.r1097p1c2"
  && effect.revision === "43062277ad620994f802e646167bf4c2a2c618aa5f6f0be31bd87f0a7dab131a";

type Picture = { id: string; caption?: string; name?: string };
const url = (id: string) => `/api/material-catalog/items/${encodeURIComponent(id)}/file`;

export default function ArticlePictures({ images, selected, onChange, disabled, compatible, onSwitch, reason }: {
  images: Picture[]; selected: string[]; onChange: (ids: string[]) => void; disabled: boolean;
  compatible: boolean; onSwitch?: () => void; reason?: string;
}) {
  const area = useRef<HTMLDivElement>(null);
  const [columns, setColumns] = useState(3);
  const [expanded, setExpanded] = useState(false);
  const [onlySelected, setOnlySelected] = useState(false);
  const [all, setAll] = useState(false);
  const [zoom, setZoom] = useState<Picture>();
  const [failed, setFailed] = useState<string[]>([]);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width) setColumns(Math.max(1, Math.floor((entry.contentRect.width + 10) / 162)));
    });
    observer.observe(area.current!);
    return () => observer.disconnect();
  }, []);
  const picked = new Set(selected);
  const missing = selected.filter(id => !images.some(item => item.id === id));
  const selectedOnly = onlySelected && picked.size > 0;
  const visible = images.map((image, index) => ({ image, label: image.caption || image.name || `原文图片 ${index + 1}` }))
    .filter(({ image }) => !selectedOnly || picked.has(image.id));
  const count = `共 ${images.length} 张，已选 ${picked.size} 张`;
  function toggle(id: string) {
    if (disabled) return;
    if (picked.has(id) && picked.size === 1) setOnlySelected(false);
    onChange(picked.has(id) ? selected.filter(value => value !== id) : [...selected, id]);
  }
  const controls = <div className="article-pick-actions">
    <span role="status">{count}</span>
    <button type="button" disabled={!picked.size} aria-pressed={selectedOnly}
      onClick={() => setOnlySelected(!selectedOnly)}>{selectedOnly ? "显示全部" : "只看已选"}</button>
    {picked.size > 0 && <button type="button" disabled={disabled} onClick={() => { setOnlySelected(false); onChange([]); }}>清除指定画面</button>}
  </div>;
  const grid = (limit?: number) => <div className="article-pick-grid" role="group" aria-label="指定画面">
    {visible.slice(0, limit).map(({ image, label }) => <div key={image.id} className="article-pick-item" data-picked={picked.has(image.id)}>
      <button type="button" aria-label={`放大查看 ${label}`} onClick={() => setZoom(image)}>
        {failed.includes(image.id) ? "预览加载失败" : <img src={url(image.id)} alt="" loading="lazy"
          onError={() => setFailed(old => old.includes(image.id) ? old : [...old, image.id])} />}
      </button>
      <label title={label}><input type="checkbox" checked={picked.has(image.id)} disabled={disabled || (!picked.has(image.id) && picked.size >= 300)}
        onChange={() => toggle(image.id)} /><span>{label}</span></label>
    </div>)}
  </div>;
  return <div className="article-pick" ref={area}>
    <div className="article-pick-heading"><h4>指定画面</h4>{controls}</div>
    {images.length === 0 ? <p>原文没有可用图片。</p> : <>
      {compatible ? <p>未勾选时自动选图。勾选的图片会指定给剪辑，效果请在成片中确认。</p> :
        <div className="article-pick-hint" role={picked.size ? "alert" : undefined}>
          <span>{picked.size ? "已保留选图。开始前请切换模板，或清除指定画面。" : "如需使用原图，请选择「现代图文 · 口播讲解」横屏版。"}{reason}</span>
          {onSwitch && <button type="button" disabled={disabled} onClick={onSwitch}>切换到「现代图文 · 口播讲解」</button>}
        </div>}
      {grid(expanded ? undefined : columns * 2)}
      <div className="article-pick-actions">
        {visible.length > columns * 2 && <button type="button" onClick={() => setExpanded(!expanded)}>{expanded ? "收起图片" : `展开全部 ${visible.length} 张`}</button>}
        {images.length > columns * 2 && <button type="button" onClick={() => setAll(true)}>在独立窗口选图</button>}
      </div>
    </>}
    {missing.length > 0 && <p role="alert">有 {missing.length} 张已选图片已不可用，请清除后重新选择。</p>}
    {picked.size >= 300 && <p>最多指定 300 张图片。</p>}
    {all && <ProductionModal title="选择原文图片" wide onClose={() => setAll(false)}>
      {controls}{grid()}
    </ProductionModal>}
    {zoom && <ProductionModal title={zoom.caption || zoom.name || "查看原图"} wide onClose={() => setZoom(undefined)}>
      <img className="article-pick-original" src={url(zoom.id)} alt="原图暂时无法显示" />
      <div className="article-pick-actions"><button type="button" disabled={disabled || (!picked.has(zoom.id) && picked.size >= 300)}
        onClick={() => toggle(zoom.id)}>{picked.has(zoom.id) ? "取消指定" : "指定这张图片"}</button></div>
    </ProductionModal>}
  </div>;
}
