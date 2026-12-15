import MediaPreview, { AudioPreview } from "../MediaPreview";
import { pauseOtherVideoPreviews } from "../media-playback";
import EditEffectsStudio from "./EditEffectsStudio";
import { resolveEditInstruction } from "./editing-instruction";
import { productionFile, type ProductionContext, type ProductionJob, type ProductionKind } from "../production-api";
import type { ImportKind } from "./AssetImportDialog";
import type { CatalogItem } from "./MaterialPicker";
import type { DraftChange, ProductionDraft } from "./types";
import type { WorkflowLocation } from "../task-records";
export function editOptions(form: ProductionDraft) { return { instruction: resolveEditInstruction(form.aiEditInstruction), materials: form.editMaterials || [] }; }
export default function EditingStep({ onEditAspect, userId, context, form, change, blocked, source, onRun, onAuthError, onRefresh, effectsBlocked, effectsRecoveryBlocked, navigationTarget, active = true }: {
  onEditAspect?: () => void; userId?: string; active?: boolean;
  navigationTarget?: WorkflowLocation | null;
  context: ProductionContext; form: ProductionDraft; change: DraftChange; blocked: boolean; source?: ProductionJob; result?: ProductionJob; captionsJob?: ProductionJob; selectedId?: string;
  onRun: (kind: ProductionKind, options: Record<string, unknown>, sourceId?: string) => void; onSelect: (job: ProductionJob) => void; onImport: (kind: ImportKind) => void; onApplyCaptions: (job: ProductionJob) => void;
  onUseCatalog: (item: CatalogItem) => Promise<string>; onAuthError: (error: unknown) => void;
  onRefresh?: () => void | Promise<void>; effectsBlocked?: boolean; effectsRecoveryBlocked?: boolean;
}) {
  return <div className="pd-effects-layout" onPlayCapture={pauseOtherVideoPreviews}>
    <EditEffectsStudio onEditAspect={onEditAspect} userId={userId} active={active} navigationTarget={navigationTarget} context={context} form={form} change={change} blocked={effectsBlocked ?? blocked} recoveryBlocked={effectsRecoveryBlocked} source={source} onRun={(options, sourceId) => onRun("edit", options, sourceId)} onRefresh={onRefresh} onAuthError={onAuthError} />
    {source && <details className="tc-edit-manual"><summary>{source.kind === "narration" ? "试听原配音" : "查看原视频"}</summary>{source.kind === "narration" ? <AudioPreview controls preload="metadata" src={productionFile(source)} /> : <MediaPreview controls preload="metadata" src={productionFile(source)} />}</details>}
  </div>;
}
