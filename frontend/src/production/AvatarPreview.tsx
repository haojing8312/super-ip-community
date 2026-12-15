import MediaPreview from "../MediaPreview";
import { useEffect, useId, useRef, useState } from "react";
import { productionAssetFile, type ProductionAsset } from "../production-api";
import "./avatar-picker.css";

export default function AvatarPreview({ asset, sourceUrl, onClose }: { asset: ProductionAsset; sourceUrl?: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const title = useId();
  const [size, setSize] = useState({ width: asset.width || 0, height: asset.height || 0 });
  const [fit, setFit] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const opener = document.activeElement; const element = dialog.current;
    element?.showModal();
    return () => { element?.close(); if (opener instanceof HTMLElement && opener.isConnected) opener.focus(); };
  }, []);
  const style = !fit && size.width && size.height ? { width: size.width, height: size.height } : undefined;
  return <dialog ref={dialog} className="avatar-original-dialog" aria-labelledby={title} onCancel={event => { event.preventDefault(); onClose(); }}>
    <header><div><h2 id={title}>{asset.name}</h2><p>{size.width ? `${size.width} × ${size.height} 像素` : "正在读取原始尺寸…"}{!fit && size.width ? " · 100%" : ""}</p></div><button type="button" onClick={onClose} aria-label="关闭形象预览">关闭</button></header>
    <div className="avatar-preview-tools" role="group" aria-label="预览大小">
      <button type="button" aria-pressed={!fit} onClick={() => { setFit(false); viewport.current?.scrollTo(0, 0); }}>原始大小</button>
      <button type="button" aria-pressed={fit} onClick={() => { setFit(true); viewport.current?.scrollTo(0, 0); }}>适应窗口</button>
      <span>{fit ? "保持原比例，完整显示" : "超出窗口时可滚动查看"}</span>
    </div>
    <div ref={viewport} className={`avatar-preview-viewport${fit ? " is-fit" : ""}`}>
      {failed ? <p role="alert">预览暂时无法加载，请关闭后重试。</p> : <div className="avatar-preview-canvas">
        {asset.kind === "avatar_image" ? <img src={sourceUrl || productionAssetFile(asset)} alt={asset.name} style={style} onLoad={event => setSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })} onError={() => setFailed(true)} />
          : <MediaPreview src={sourceUrl || productionAssetFile(asset)} controls playsInline preload="metadata" aria-label={asset.name} style={style} onLoadedMetadata={event => setSize({ width: event.currentTarget.videoWidth, height: event.currentTarget.videoHeight })} onError={() => setFailed(true)} />}
      </div>}
    </div>
  </dialog>;
}
