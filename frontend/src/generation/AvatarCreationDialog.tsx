import { isAuthenticationError } from "../feedback-policy";
import { useScopedError } from "../Notifications";
import { useEffect, useId, useRef, useState } from "react";
import { ApiError } from "../api";
import AvatarSceneGeneration from "../AvatarSceneGeneration";
import { managedAssetUrl, type ManagedAsset } from "../management-api";
import type { ProductionAsset } from "../production-api";
import AssetImportDialog from "../production/AssetImportDialog";
import { ProductionModal } from "../production/common";
import type { AvatarType } from "./AvatarSelection";
import "../production-studio.css";
import "../avatar-image-prompts.css";
import "./avatar-creation-dialog.css";

export interface AvatarCreationDialogProps {
  kind: AvatarType;
  onClose: () => void;
  onImported: (asset: ProductionAsset) => Promise<void>;
  onAuthError: (error: unknown) => void;
  onAssetsChanged?: () => void | Promise<void>;
  referenceAssetId?: string;
  active?: boolean;
}

function productionAsset(asset: ManagedAsset): ProductionAsset {
  return {
    id: asset.id, kind: asset.kind, name: asset.name, version: asset.version,
    width: asset.width, height: asset.height, duration: asset.duration,
    file_url: managedAssetUrl(asset),
  };
}

/** Upload and scene generation share the same result handoff in every creation entry. */
export default function AvatarCreationDialog({ kind, onClose, onImported, onAuthError, onAssetsChanged, referenceAssetId, active = true }: AvatarCreationDialogProps) {
  const [view, setView] = useState<"choose" | "upload" | "generate" | "saved">("choose");
  const [saved, setSaved] = useState<ManagedAsset[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [applying, setApplying] = useState(false);
  const [error, setError] = useScopedError();
  const radioName = useId();
  const content = useRef<HTMLDivElement>(null);
  const mounted = useRef(true);
  const submitting = useRef(false);
  const current = useRef({ active, onImported, onClose, onAuthError });
  current.current = { active, onImported, onClose, onAuthError };
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (!active) return;
    const frame = requestAnimationFrame(() => content.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [active, view]);

  async function useAsset(asset: ManagedAsset) {
    if (submitting.current || !current.current.active) return;
    submitting.current = true; setApplying(true); setError("");
    try {
      await current.current.onImported(productionAsset(asset));
      if (mounted.current && current.current.active) current.current.onClose();
    } catch (reason) {
      if (!mounted.current) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) current.current.onAuthError(reason);
      else setError(reason instanceof Error ? reason : "形象已保存，但暂时无法选用，请重试。");
    } finally { submitting.current = false; if (mounted.current) setApplying(false); }
  }

  async function assetsSaved(assets: ManagedAsset[]) {
    if (!mounted.current || !current.current.active) return;
    const photos = assets.filter(asset => asset.kind === "avatar_image");
    setSaved(photos); setSelectedId(photos.length === 1 ? photos[0].id : ""); setView("saved"); setError("");
    if (photos.length === 1) await useAsset(photos[0]);
    else if (!photos.length) setError("没有读取到已保存的形象，请返回形象库查看。");
  }

  if (!active) return null;
  // Replace the chooser with the existing upload modal; never stack two form dialogs.
  if (kind === "avatar" || view === "upload") return <div className="reference-clone avatar-creation-host">
    <AssetImportDialog kind={kind} onClose={onClose} onImported={onImported} onAuthError={onAuthError} />
  </div>;

  const selected = saved.find(asset => asset.id === selectedId);
  return <div className="reference-clone avatar-creation-host">
    <ProductionModal title={view === "saved" ? "选择本次使用的形象" : "添加人物照片"} wide={view !== "choose"} onClose={() => { if (!submitting.current) onClose(); }}>
      <div ref={content} className="avatar-creation-content" tabIndex={-1}>
        {view === "choose" && <div className="avatar-creation-options">
          <button type="button" onClick={() => setView("upload")}><strong>上传已有照片</strong><span>选择电脑中的人物照片</span></button>
          <button type="button" onClick={() => setView("generate")}><strong>生成场景照片</strong><span>用人物参考图生成不同场景，提交前确认提交</span></button>
        </div>}
        {view === "generate" && <>
          <div className="avatar-creation-toolbar"><button type="button" className="pd-text-button" onClick={() => setView("choose")}>返回添加方式</button><p>关闭窗口后，已提交的生成任务会继续，可稍后回来查看。</p></div>
          <AvatarSceneGeneration active={active} onAuthError={onAuthError} onAssetsChanged={onAssetsChanged} onAssetsSaved={assetsSaved} referenceAssetId={referenceAssetId} />
        </>}
        {view === "saved" && <>
          {error && <p role="alert" className="avatar-creation-error">{error}</p>}
          {saved.length > 1 && <p className="avatar-creation-hint">这 {saved.length} 张照片已保存到形象库。请选择一张用于当前视频。</p>}
          <div className="avatar-creation-results" role="radiogroup" aria-label="本次使用的形象">
            {saved.map(asset => <label key={asset.id} className={asset.id === selectedId ? "is-selected" : ""}>
              <img src={managedAssetUrl(asset)} alt={asset.name} />
              <span><input type="radio" aria-label={asset.name} name={radioName} value={asset.id} checked={selectedId === asset.id} disabled={applying} onChange={() => setSelectedId(asset.id)} /><strong>{asset.name}</strong></span>
            </label>)}
          </div>
          <footer className="pd-dialog-actions"><button type="button" className="pd-secondary" disabled={applying} onClick={onClose}>暂不使用</button><button type="button" className="pd-primary" aria-busy={applying} disabled={!selected || applying} onClick={() => { if (selected) void useAsset(selected); }}>{applying ? "正在选用…" : "使用所选形象"}</button></footer>
        </>}
      </div>
    </ProductionModal>
  </div>;
}
