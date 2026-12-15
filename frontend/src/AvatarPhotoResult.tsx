import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { ManagedAsset } from "./management-api";
import { managedAssetUrl } from "./management-api";
import { avatarSceneImageUrl, type AvatarSceneBatch, type AvatarSceneItem } from "./avatar-scene-api";

export type PhotoResult = { batch: AvatarSceneBatch; scene: AvatarSceneItem; index: number };
export default function AvatarPhotoResult({ source, ratio, result, active, onPreview, onSave, onAdjust, busy }: {
  source?: ManagedAsset; ratio: string; result?: PhotoResult; active: boolean; busy: boolean;
  onPreview: (image: { url: string; name: string }) => void;
  onSave: (result: PhotoResult) => void; onAdjust: (result: PhotoResult) => void;
}) {
  const [compare, setCompare] = useState(false);
  const [originalMissing, setOriginalMissing] = useState(false);
  const [comparisonVersion, setComparisonVersion] = useState(0);
  const modal = useRef<HTMLDialogElement>(null); const id = useId();
  const url = result ? avatarSceneImageUrl(result.batch.id, result.scene.id, result.index) : source ? managedAssetUrl(source) : "";
  const output = result?.scene.results.find(item => item.index === result.index);
  useEffect(() => { setCompare(false); setOriginalMissing(false); }, [result?.batch.id, result?.scene.id, result?.index, active]);
  useEffect(() => {
    if (!compare || !active) return;
    const previous = document.activeElement; modal.current?.showModal();
    return () => { modal.current?.close(); if (previous instanceof HTMLElement && previous.isConnected) previous.focus(); };
  }, [compare, active]);
  return <aside className="avatar-photo-preview" aria-label="照片预览">
    <header><h4>{result ? "生成结果" : "人物参考"}</h4><span>{result ? "已生成的真实照片" : "生成后可查看与对比"}</span></header>
    <div className="avatar-photo-frame" style={{ aspectRatio: (result?.batch.aspect_ratio || ratio).replace(":", "/") }}>
      {url ? <button type="button" onClick={() => onPreview({ url, name: result ? result.scene.name : "人物原照片" })} aria-label="放大照片预览"><img src={url} alt={result ? result.scene.name : "当前人物参考照片"} /></button> : <p>选择人物照片后<br />在这里查看原照</p>}
    </div>
    <p className="avatar-photo-preview-note">{result ? "这张照片来自已完成任务，修改当前搭配不会改变它。" : "此处展示原照片，不是换装或换场景的合成结果。"}</p>
    {result && <div className="avatar-photo-result-actions">
      <button type="button" onClick={() => { setOriginalMissing(false); setComparisonVersion(value => value + 1); setCompare(true); }}>对比原照片</button>
      <button type="button" disabled={busy} onClick={() => onAdjust(result)}>用这套设置调整</button>
      <button type="button" className="avatar-scene-primary" disabled={busy || Boolean(output?.saved_asset_id) || output?.aspect_ratio_matches === false} onClick={() => onSave(result)}>{output?.saved_asset_id ? "已保存到形象库" : "保存这张照片"}</button>
      {output?.aspect_ratio_matches === false && <p role="status">结果画幅不符，保留查看。</p>}
    </div>}
    {compare && active && result && createPortal(<dialog ref={modal} className="avatar-photo-compare" aria-labelledby={`${id}-title`} onCancel={event => { event.preventDefault(); setCompare(false); }}>
      <header><h3 id={`${id}-title`}>原照片与生成结果</h3><button type="button" onClick={() => setCompare(false)}>关闭对比</button></header>
      <div><figure><figcaption>本次任务的原照片</figcaption>{originalMissing ? <p role="status">原照片已变化或暂时无法读取，无法可靠对比。</p> : <img src={`/api/avatar-scenes/batches/${encodeURIComponent(result.batch.id)}/reference/file?view=${comparisonVersion}`} alt="本次任务原照片" onError={() => setOriginalMissing(true)} />}</figure><figure><figcaption>生成结果 · {result.scene.name}</figcaption><img src={url} alt="本次生成结果" /></figure></div>
    </dialog>, document.body)}
  </aside>;
}
