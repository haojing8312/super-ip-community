import { useEffect, useRef, useState } from "react";
import { AudioPreview } from "../MediaPreview";
import { useConfirmDialog } from "../ConfirmDialog";
import { productionAssetFile, type ProductionContext } from "../production-api";
import GenerationStatus from "./GenerationStatus";

type AudioContext = Pick<ProductionContext, "creation" | "assets" | "jobs">;
export function currentImportedNarration(context: AudioContext, value: string) {
  const selected = context.assets.find(asset => asset.id === value && asset.kind === "reference_audio");
  return context.jobs.filter(job => job.kind === "narration" && job.creation_id === context.creation?.id && job.revision === context.creation?.revision
    && job.inputs.options?.source_audio_asset_id === value && job.inputs.options?.source_audio_version === selected?.version && !!value).sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
}

export default function ImportedNarrationPicker({ context, value, onChange, blocked, active, onImport, onUse }: {
  context: AudioContext; value: string; onChange: (id: string) => void;
  blocked: boolean; active: boolean; onImport?: () => void; onUse: (options: Record<string, unknown>) => Promise<void> | void;
}) {
  const selected = context.assets.find(asset => asset.id === value && asset.kind === "reference_audio");
  const job = currentImportedNarration(context, value);
  const inputs = useRef({ creationId: context.creation?.id, revision: context.creation?.revision, assetId: selected?.id, version: selected?.version, active });
  inputs.current = { creationId: context.creation?.id, revision: context.creation?.revision, assetId: selected?.id, version: selected?.version, active };
  const alive = useRef(true), locked = useRef(false);
  const [busy, setBusy] = useState(false);
  const holder = useRef<HTMLDivElement>(null);
  const confirm = useConfirmDialog(active);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const audio = holder.current?.querySelector("audio");
    if (!active) audio?.pause();
    return () => { audio?.pause(); };
  }, [active, value, selected?.version]);
  async function useAudio() {
    if (locked.current || blocked || !selected?.version || !context.creation?.approved) return;
    locked.current = true; setBusy(true);
    const source = { ...inputs.current };
    try {
      if (!await confirm({ title: "使用已有配音？", message: `请确认这段配音对应当前稿件第 ${source.revision} 版。现有配音与视频会保留，新的视频将使用这段音频。`, confirmLabel: "使用这段配音", cancelLabel: "继续编辑" })) return;
      if (!alive.current || !inputs.current.active || Object.keys(source).some(key => source[key as keyof typeof source] !== inputs.current[key as keyof typeof source])) return;
      await onUse({ execution: "local", source_audio_asset_id: source.assetId, source_audio_version: source.version,
        audio_source_creation_id: source.creationId, audio_source_revision: source.revision, confirmed_audio_content: true });
    } finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  return <div ref={holder} className="generation-imported-narration">
    <details><summary>选择已有音频</summary><label className="pd-field">已有配音<select aria-label="已有配音" disabled={blocked || busy || !active} value={value} onChange={event => onChange(event.target.value)}><option value="">选择配音文件</option>{context.assets.filter(asset => asset.kind === "reference_audio").map(asset => <option key={asset.id} value={asset.id}>{asset.name}</option>)}</select></label>
      {onImport && <button type="button" className="pd-text-button" disabled={blocked || busy || !active} onClick={onImport}>导入配音</button>}
      {selected && <AudioPreview controls preload="none" aria-label="所选配音试听" src={productionAssetFile(selected)} />}
      <button type="button" className="pd-secondary" disabled={blocked || busy || !active || !selected?.version || !context.creation?.approved} onClick={() => void useAudio()}>{busy ? "正在核对配音…" : "使用这段配音"}</button>
    </details>
    {job && job.status !== "succeeded" && <GenerationStatus action="准备配音" status={job.status} stage={job.stage} startedAt={job.created_at} error={job.error?.message} active={active} />}
  </div>;
}
