import { FileDownloadLink } from "../LocalFileActions";
import { productionFile, type ProductionContext, type ProductionJob, type ProductionKind } from "../production-api";
import { ProductionField } from "./common";
import type { DraftChange, ProductionDraft } from "./types";

export default function AiCoverPanel({ context, form, change, blocked, source, result, selectedMatches, onRun, onApplyMetadata, onSelect }: {
  context: ProductionContext; form: ProductionDraft; change: DraftChange; blocked: boolean;
  source?: ProductionJob; result?: ProductionJob; selectedMatches: boolean;
  onRun: (kind: ProductionKind, options: Record<string, unknown>, sourceId?: string) => void;
  onApplyMetadata: (job: ProductionJob) => void;
  onSelect: (job: ProductionJob) => void;
}) {
  const previous = context.jobs.find(job => job.id === context.workspace.selected.cover && !job.stale) || (result?.status === "succeeded" && !result.stale ? result : undefined);
  const available = context.capabilities.cover?.ai_available === true;
  function generate(edit: boolean, metadata: boolean) {
    const reference = edit ? previous?.id || "" : "";
    change("coverEngine", "codebuddy"); change("coverReferenceJobId", reference);
    onRun("cover", { engine: "codebuddy", width: form.coverWidth, height: form.coverHeight,
      ...(form.titleTemplateId ? { prompt_template_id: form.titleTemplateId, prompt_template_version: form.titleTemplateVersion } : {}),
      instruction: form.coverInstruction || "", generate_metadata: metadata, reference_cover_job_id: reference || null }, source?.id);
  }
  const generatedMetadata = previous?.output?.publish_metadata;
  return <section className="pd-panel pd-ai-cover">
    <div className="pd-panel-heading"><div><h3>AI 标题与封面</h3><p className="pd-muted">结合当前标题、描述和视频首帧，设计人物清晰、主题醒目的封面。</p></div><span className="pd-chip">WorkBuddy AI</span></div>
    <div className="pd-ai-cover-workspace">
      <div className="pd-ai-cover-preview">{previous ? <img src={productionFile(previous)} alt="AI 标题封面结果" /> : <div className="pd-ai-cover-empty"><strong>让 AI 完成第一版</strong><p>标题、简介、标签和完整封面<br />生成后都可以继续修改</p></div>}
        {previous && <div className="pd-inline-actions"><FileDownloadLink className="pd-text-button" fileUrl={productionFile(previous)}>下载当前封面</FileDownloadLink>{selectedMatches ? <span className="pd-muted">已选用</span> : <button type="button" className="pd-secondary" disabled={blocked} onClick={() => onSelect(previous)}>使用这张封面</button>}</div>}
      </div>
      <div className="pd-ai-cover-controls">
        <ProductionField label="封面要求 / 修改提示词"><textarea rows={4} maxLength={6000} value={form.coverInstruction || ""} disabled={blocked} placeholder="可以留空，让 AI 根据内容设计。也可以说：保留人物，把封面标题改成「WorkBuddy 口播数字人」，用蓝白配色。" onChange={event => change("coverInstruction", event.target.value)} /></ProductionField>
        <ProductionField label="封面比例"><select disabled={blocked} value={`${form.coverWidth}x${form.coverHeight}`} onChange={event => { const [width, height] = event.target.value.split("x").map(Number); change("coverWidth", width); change("coverHeight", height); }}>
          {!['1080x1920', '1080x1440', '1920x1080', '1440x1080'].includes(`${form.coverWidth}x${form.coverHeight}`) && <option value={`${form.coverWidth}x${form.coverHeight}`}>自定义 {form.coverWidth} × {form.coverHeight}</option>}
          <option value="1080x1920">竖版 9:16</option><option value="1080x1440">竖版 3:4</option><option value="1920x1080">横版 16:9</option><option value="1440x1080">横版 4:3</option>
        </select></ProductionField>
        <div className="pd-inline-actions"><button type="button" className="pd-primary" disabled={blocked || !source || !available || form.metadataDirty && !form.metadata.title.trim()} onClick={() => generate(false, !form.metadata.title.trim())}>{form.metadata.title.trim() ? "生成封面" : "生成标题和封面"}</button>
          {previous && <><button type="button" className="pd-secondary" disabled={blocked || !source || !available || !form.coverInstruction?.trim()} onClick={() => generate(true, false)}>按要求修改封面</button><button type="button" className="pd-secondary" disabled={blocked || !source || !available} onClick={() => generate(false, false)}>重新生成封面</button></>}
        </div>
        <p className="pd-muted">生图会使用 CodeBuddy 账号额度。修改或重新生成封面保留当前发布文案。</p>
        {form.metadataDirty && <p className="pd-muted">生成封面时自动保存并使用当前文案。</p>}
        {!available && <p className="pd-error-text">请先在设置中安装并登录 WorkBuddy，确认账号可使用生图模型。</p>}
        {result && ["queued", "running"].includes(result.status) && <p role="status">{result.stage} · {result.progress}%</p>}
        {result?.error && <p className="pd-error-text" role="alert">{result.error.message}。已有封面保留，可重试。</p>}
        {previous?.output?.prompt && <details className="pd-advanced"><summary>查看这张封面的生成提示词</summary><p>{previous.output.prompt}</p></details>}
        {generatedMetadata && <button className="pd-text-button" disabled={blocked} onClick={() => onApplyMetadata({ ...previous!, output: generatedMetadata })}>采用这次生成的标题文案</button>}
      </div>
    </div>
  </section>;
}
