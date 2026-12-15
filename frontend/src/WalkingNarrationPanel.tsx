import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import VoiceManagement from "./VoiceManagement";
import { useLocalDraft } from "./localDraft";
import { emptyNarration, narrationInputKey, narrationReady, narrationResultAsset, validNarration, type NarrationResult } from "./generation/narration-binding";
import type { ProductionAsset } from "./production-api";

type Props = {
  userId: string; scope: string; active: boolean; disabled: boolean; selectedId: string;
  onUse: (asset: ProductionAsset) => Promise<void>;
  onBusy: (busy: boolean) => void; onReady: (ready: boolean) => void; onAuthError: (error: unknown) => void;
  children: ReactNode;
};
export default function WalkingNarrationPanel(props: Props) {
  const draft = useLocalDraft({ userId: props.userId, kind: `walking-narration:${props.scope}`,
    initialValue: () => ({ ...emptyNarration(), source: props.selectedId ? "existing" as const : "generate" as const }), validate: validNarration });
  const [busy, setBusy] = useState(false);
  const alive = useRef(true), current = useRef({ props, value: draft.value }); current.current = { props, value: draft.value };
  const failed = ["error", "conflict"].includes(draft.status.state);
  const ready = !failed && narrationReady(draft.value, props.selectedId);
  useEffect(() => { props.onReady(ready); }, [ready, props.onReady]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const onBusy = useCallback((value: boolean) => { setBusy(value); current.current.props.onBusy(value); }, []);
  useEffect(() => () => { current.current.props.onBusy(false); }, []);
  async function useResult(result: NarrationResult) {
    const started = current.current;
    const key = narrationInputKey(started.value);
    const saved = started.value.savedAudio?.jobId === result.jobId ? started.value.savedAudio.assetId : undefined;
    const asset = await narrationResultAsset(result, started.props.userId, saved);
    if (!alive.current || !current.current.props.active || current.current.props.disabled || current.current.props.scope !== started.props.scope
      || narrationInputKey(current.current.value) !== key) throw new Error("当前配音设置已变化，请重新核对后选用。");
    if (!draft.update(value => ({ ...value, savedAudio: { jobId: result.jobId, assetId: asset.id } }))) throw new Error("配音已保存，请先恢复草稿保存后再选用。");
    await current.current.props.onUse(asset);
    if (!draft.update(value => ({ ...value, applied: { assetId: asset.id, inputKey: key } }))) throw new Error("配音已选用，本机记录暂未更新，请重新读取草稿。");
  }
  return <section className="replica-panel replica-narration-panel">
    <h2>口播配音</h2>
    <div className="replica-recipes" role="group" aria-label="配音来源">
      <button type="button" className={draft.value.source === "generate" ? "selected" : ""} aria-pressed={draft.value.source === "generate"}
        disabled={props.disabled || busy || failed} onClick={() => draft.update(value => ({ ...value, source: "generate" }))}>输入口播生成配音</button>
      <button type="button" className={draft.value.source === "existing" ? "selected" : ""} aria-pressed={draft.value.source === "existing"}
        disabled={props.disabled || busy || failed} onClick={() => draft.update(value => ({ ...value, source: "existing" }))}>选择已有配音</button>
    </div>
    {failed && <p className="alert error">{draft.status.message}<button type="button" onClick={() => draft.reload()}>重新读取配音草稿</button></p>}
    <fieldset disabled={props.disabled || failed} hidden={draft.value.source !== "generate"}>
      <VoiceManagement active={props.active && draft.value.source === "generate"} onAuthError={props.onAuthError}
        initialJobId={draft.value.localJob?.id} initialRequestKey={draft.value.localJob?.id}
        narration={{ userId: props.userId, value: draft.value, disabled: props.disabled || failed,
          change: patch => draft.update(value => ({ ...value, ...patch })), onUse: useResult, onBusy }} />
      {!ready && props.selectedId && <p className="replica-muted">当前文字或声音设置已改变，请生成并使用对应配音；也可以切换到已有配音。</p>}
      {ready && <p className="replica-muted">这段配音已用于本次视频。</p>}
    </fieldset>
    <div hidden={draft.value.source !== "existing"}>{props.children}</div>
    <p className="replica-muted">视频使用完整配音的实际时长，最长60秒。生成配音和生成视频分别确认提交。</p>
  </section>;
}
