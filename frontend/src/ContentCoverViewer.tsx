import { useEffect, useRef, useState } from "react";
import MediaDialog from "./MediaDialog";

export type CoverPreviewImage = { url: string; title: string; description: string; metadata: string };

/** Uses the existing modal and the original authenticated cover URL; no media writes. */
export default function ContentCoverViewer({ images, initialUrl, onClose }: {
  images: CoverPreviewImage[]; initialUrl: string; onClose: () => void;
}) {
  const [index, setIndex] = useState(() => Math.max(0, images.findIndex(image => image.url === initialUrl)));
  const [originalSize, setOriginalSize] = useState(false);
  const [dimensions, setDimensions] = useState("");
  const [failed, setFailed] = useState(false);
  const stage = useRef<HTMLDivElement>(null);
  const image = images[index];
  function move(direction: number) {
    setIndex(previous => (previous + direction + images.length) % images.length);
    setOriginalSize(false); setDimensions(""); setFailed(false);
    stage.current?.scrollTo(0, 0);
  }
  useEffect(() => {
    const dialog = stage.current?.closest("dialog");
    const handleKey = (event: KeyboardEvent) => {
      if (images.length < 2 || document.activeElement?.closest("dialog") !== dialog) return;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault(); move(event.key === "ArrowLeft" ? -1 : 1);
      }
    };
    dialog?.addEventListener("keydown", handleKey);
    return () => dialog?.removeEventListener("keydown", handleKey);
  }, [images.length]);
  if (!image) return null;
  return <MediaDialog title="封面预览" onClose={onClose}>
    <div className="cc-cover-viewer">
      <div className="cc-cover-viewer-layout">
        <div ref={stage} className={`cc-cover-viewer-stage${originalSize ? " cc-cover-original" : ""}`}>
          {failed ? <p role="status">封面暂时无法读取，请关闭后重新打开。</p> : <img key={image.url}
            src={image.url} alt={`${image.title}的完整封面`} onError={() => setFailed(true)}
            onLoad={event => {
              const { naturalWidth: width, naturalHeight: height } = event.currentTarget;
              const gcd = (a: number, b: number): number => b ? gcd(b, a % b) : a;
              const divisor = gcd(width, height);
              setDimensions(`${width} × ${height} · ${width / divisor}:${height / divisor}`);
            }} />}
        </div>
        <aside className="cc-cover-viewer-info">
          <h3>{image.title}</h3><p className="cc-cover-dimensions">{failed ? "未能读取封面" : dimensions || "正在读取封面…"}</p>
          <p>{image.metadata}</p>{image.description && <><h4>内容简介</h4><p className="cc-cover-description">{image.description}</p></>}
        </aside>
      </div>
      <footer className="cc-cover-viewer-actions">
        <button type="button" className="secondary" aria-pressed={originalSize} disabled={failed}
          onClick={() => { setOriginalSize(value => !value); stage.current?.scrollTo(0, 0); }}>
          {originalSize ? "适应窗口" : "原始尺寸"}
        </button>
        <div><button type="button" className="secondary" disabled={images.length < 2} onClick={() => move(-1)}>上一张</button>
          <span aria-live="polite">{index + 1} / {images.length}</span>
          <button type="button" className="secondary" disabled={images.length < 2} onClick={() => move(1)}>下一张</button></div>
        <span>方向键切换 · Esc 关闭</span>
      </footer>
    </div>
  </MediaDialog>;
}
