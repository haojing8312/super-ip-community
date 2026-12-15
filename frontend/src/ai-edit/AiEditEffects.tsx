import { isAuthenticationError } from "../feedback-policy";
import { useScopedError } from "../Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import EditEffectsWorkspace from "../EditEffectsWorkspace";
import { isEffectsDraft, type EffectsAdapter, type EffectsDraft } from "../edit-effects-types";
import { useLocalDraft } from "../localDraft";
import { aiEditEffectsApi, type AiEditEffectsContext } from "./effects-api";
import type { AiEditProject } from "./types";

type Props = { sourceAspect?: string; userId: string; project: AiEditProject; active: boolean; blocked: boolean; onAuthError: (error: unknown) => void; onRefresh: () => Promise<void>; onSelected: (project: AiEditProject) => void;
  materialIntent?: { token: string; items: import("../material-library-api").MaterialRef[] } | null; onMaterialsHandled?: (token: string) => void };
export default function AiEditEffects(props: Props) {
  return <SourceEffects key={`${props.userId}:${props.project.id}:${props.project.current_version}`} {...props} />;
}
function SourceEffects({ sourceAspect, userId, project, active, blocked, onAuthError, onRefresh, onSelected, materialIntent, onMaterialsHandled }: Props) {
  const sourceId = String(project.current_version);
  const key = `ai-edit-effects:${project.id}:${sourceId}`;
  const draft = useLocalDraft<EffectsDraft>({ userId, kind: key, initialValue: () => ({ effectIds: [], instruction: "" }), validate: isEffectsDraft });
  const [context, setContext] = useState<AiEditEffectsContext | null>(null);
  const [error, setError] = useScopedError();
  const live = useRef(true);
  const latest = useRef({ onAuthError, onRefresh, onSelected });
  latest.current = { onAuthError, onRefresh, onSelected };
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const refreshContext = useCallback(async () => {
    const value = await aiEditEffectsApi.context(project.id);
    if (!live.current) return;
    if (value.project_id !== project.id || value.source_version !== project.current_version) { await latest.current.onRefresh(); return; }
    setContext(value); setError("");
  }, [project.id, project.current_version]);
  const refresh = useCallback(async () => { await Promise.all([refreshContext(), latest.current.onRefresh()]); }, [refreshContext]);
  useEffect(() => {
    if (!active) return;
    const load = () => void refreshContext().catch(failure => { if (live.current) { setError(failure instanceof Error ? failure : "剪辑记录暂不可读，请重试。"); if (isAuthenticationError(failure)) latest.current.onAuthError(failure); } });
    load();
    const timer = setInterval(load, 4500);
    return () => clearInterval(timer);
  }, [active, refreshContext]);
  const draftBlocked = ["error", "conflict"].includes(draft.status.state);
  const adapter: EffectsAdapter = {
    selectionMode: "single", sourceAspect,
    feeScope: 'ai-edit', presenterMode: 'presenter', preferencesKey: userId, sourceLabel: '本次视频',
    key, projectId: project.id, sourceId, hasSource: true, includeSourceHistory: true,
    ready: context?.capability.available === true,
    methodReadiness: context?.capability.methods,
    sourceDuration: project.output_duration,
    unavailableMessage: error || (!context ? "正在读取剪辑能力…" : !context.capability.available ? context.capability.message || "自动剪辑暂不可用，请检查设置后重试。" : undefined),
    jobs: context?.jobs || [], selectedId: context?.selected_job_id || undefined,
    draft: draft.value, updateDraft: patch => draft.update(previous => ({ ...previous, ...patch })),
    list: () => aiEditEffectsApi.list(project.id), get: aiEditEffectsApi.get, start: aiEditEffectsApi.start, run: aiEditEffectsApi.run, cancel: aiEditEffectsApi.cancel, resume: aiEditEffectsApi.resume,
    select: async id => {
      const result = await aiEditEffectsApi.select(project.id, project.current_version, id);
      if (live.current && result.project.id === project.id && result.project.current_version === project.current_version && result.selected_job_id === id) latest.current.onSelected(result.project);
      return result;
    },
  };
  return <div className="ae-effects-workspace">
    {materialIntent && <div className="ml-linked">已带入 {materialIntent.items.length} 份素材。<button className="pd-primary" disabled={blocked || draftBlocked || !!draft.value.pending || !!draft.value.pendingJob} onClick={() => { if (draft.update(previous => ({ ...previous, materials: materialIntent.items })) !== false) onMaterialsHandled?.(materialIntent.token); }}>关联到当前视频</button></div>}
    {draftBlocked && <p className="ee-notice" role="alert">{draft.status.message}<button type="button" className="pd-text-button" onClick={() => { if (window.confirm("重新载入会替换尚未保存的剪辑要求。请先复制需要保留的内容，继续吗？")) draft.reload(); }}>重新载入</button></p>}
    <EditEffectsWorkspace adapter={adapter} active={active} blocked={blocked || draftBlocked || !!error} onRefresh={refresh} onAuthError={onAuthError} />
  </div>;
}
