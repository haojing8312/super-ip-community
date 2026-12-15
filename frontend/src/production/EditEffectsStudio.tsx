import { pictureAspect } from "../template-browser-model";
import { api } from "../api";
import EditEffectsWorkspace from "../EditEffectsWorkspace";
import { editEffectsApi, type EditBatch } from "../edit-effects-api";
import { isEffectId, type EffectsAdapter, type EffectVersion } from "../edit-effects-types";
import { productionApi, productionFile, type ProductionContext, type ProductionJob } from "../production-api";
import type { DraftChange, ProductionDraft } from "./types";
import type { WorkflowLocation } from "../task-records";

type Props = { onEditAspect?: () => void; userId?: string; active?: boolean; navigationTarget?: WorkflowLocation | null; context: ProductionContext; form: ProductionDraft; change: DraftChange; source?: ProductionJob; blocked: boolean; recoveryBlocked?: boolean; onRun: (options: Record<string, unknown>, sourceId: string) => void; onRefresh?: () => void | Promise<void>; onAuthError: (error: unknown) => void };
const version = (job: ProductionJob): EffectVersion => ({ ...job, file_url: productionFile(job), report_url: job.output?.engine === "video-talkcraft" || isEffectId(job.effect_id || job.inputs.options?.effect_id) ? `/api/production/jobs/${encodeURIComponent(job.id)}/artifacts/QA.md` : undefined });
const batch = (value: EditBatch) => ({ ...value, jobs: value.jobs.map(version) });

/** Workflow adapter: all selection, execution, recovery and review behavior lives in the shared workspace. */
export default function EditEffectsStudio({ onEditAspect, userId, context, form, change, source, blocked, recoveryBlocked, onRun, onRefresh, onAuthError, navigationTarget, active = true }: Props) {
  const sourceId = source?.id || "";
  const mediaAspect = source?.kind === "narration" ? undefined : pictureAspect(source?.output?.width, source?.output?.height);
  const sourceAspect = form.videoAspect || mediaAspect;
  const conflict = Boolean(form.videoAspect && mediaAspect && form.videoAspect !== mediaAspect);
  const capability = context.capabilities.edit?.agent;
  const adapter: EffectsAdapter = {
    selectionMode: "multiple", sourceAspect, onEditAspect,
    articlePicturesOnly: source?.kind === "narration" && form.articlePicturesOnly === true,
    preferencesKey: userId, sourceLabel: source ? (source.kind==='narration'?'本次配音':'本次人物视频') : undefined,
    presenterMode: source ? (source.kind === 'narration' ? 'narration' : 'presenter') : undefined, feeScope: 'production', articleShort: context.article_short, resumeBlocked: recoveryBlocked ?? blocked,
    key: `production:${context.project_id}:${sourceId}`, projectId: context.project_id, sourceId, hasSource: !!source,
    ready: !!sourceAspect && !conflict && !!source && !source.stale && capability?.available === true,
    methodReadiness: capability?.methods,
    sourceDuration: source?.output?.duration,
    unavailableMessage: conflict ? "已选人物视频与成片比例不一致，请更改比例或重新选择形象视频。" : source && !sourceAspect ? "请先选择本次成片比例。" : !source ? "可先浏览和选择模板，开始制作前请选用配音或人物视频。" : source.stale ? "当前视频对应的稿件已更改，请重新选择视频。" : !capability?.available ? capability?.message || "自动剪辑暂不可用，请检查设置后重试。" : undefined,
    jobs: context.jobs.filter(job => job.kind === "edit").map(version), selectedId: context.workspace.selected.edit, includeSourceHistory: Boolean(navigationTarget?.job_id),
    draft: { materials: form.editMaterials || [], requiredArticleImages: form.requiredArticleImages, effectIds: form.editEffectIdsBySource?.[sourceId] ?? form.editEffectIdsBySource?.[""] ?? [], instruction: form.aiEditInstruction || "", pending: form.editBatchRequestsBySource?.[sourceId], pendingJob: form.editEffectRequestsBySource?.[sourceId] },
    updateDraft: patch => {
      if ("requiredArticleImages" in patch && change("requiredArticleImages", patch.requiredArticleImages) === false) return false;
      if ("materials" in patch && change("editMaterials", patch.materials) === false) return false;
      if ("effectIds" in patch && change("editEffectIdsBySource", { ...form.editEffectIdsBySource, [sourceId]: patch.effectIds! }) === false) return false;
      if ("instruction" in patch && change("aiEditInstruction", patch.instruction) === false) return false;
      if ("pending" in patch) { const next = { ...form.editBatchRequestsBySource }; if (patch.pending) next[sourceId] = patch.pending; else delete next[sourceId]; if (change("editBatchRequestsBySource", next) === false) return false; }
      if ("pendingJob" in patch) { const next = { ...form.editEffectRequestsBySource }; if (patch.pendingJob) next[sourceId] = patch.pendingJob; else delete next[sourceId]; if (change("editEffectRequestsBySource", next) === false) return false; }
      return true;
    },
    list: async () => (await editEffectsApi.list(context.project_id)).items.map(batch),
    get: async id => batch((await editEffectsApi.get(id)).batch),
    start: async input => batch((await editEffectsApi.start({ ...input, ...(source?.kind === "narration" ? { presenter_mode: "narration" } : {}) })).batch),
    run: async input => version((await productionApi.start({ ...input, options: {...input.options, ...(source?.kind === "narration" ? {presenter_mode: "narration"} : {})}, kind: "edit" })).job),
    reuseSource: async job => {
      const result = await api<{project: {id: string}}>('/ai-edit/projects/from-retired-edit', {method: 'POST', body: JSON.stringify({media_job_id: job.id, request_id: 'retired-edit:' + job.id}), signal: AbortSignal.timeout(660000)});
      window.dispatchEvent(new CustomEvent('superip-open-existing-edit-project', {detail: {projectId: result.project.id, userId}}));
    },
    cancel: productionApi.cancel,
    resume: async (id, originalInputs) => version((await editEffectsApi.resume(id, originalInputs)).job),
    retryLegacy: job => onRun(job.inputs.options || {}, sourceId),
    select: id => productionApi.select(context.project_id, "edit", id),
  };
  return <EditEffectsWorkspace active={active} navigationTarget={navigationTarget} adapter={adapter} blocked={blocked} onRefresh={onRefresh} onAuthError={onAuthError} />;
}
