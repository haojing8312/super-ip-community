export type WorkflowReadinessReport = {
  checked_at: string;
  attention_count: number;
  all_prerequisites_ready: boolean;
  availability_verified: boolean;
  message: string;
  stages: { step: number; id: string; title: string; status: "prerequisites_ready" | "needs_attention"; message: string; action: string }[];
  observations: {
    window_days: number; note: string; truncated: boolean;
    items: { kind: string; successful: number; failed: number; incomplete: number; terminal: number }[];
  };
};

export default function WorkflowReadiness({ report, onAction, disabled = false }: {
  report: WorkflowReadinessReport; onAction: (action: string) => void; disabled?: boolean;
}) {
  const counts = report.observations.items.reduce((sum, item) => ({
    successful: sum.successful + item.successful, failed: sum.failed + item.failed,
    incomplete: sum.incomplete + item.incomplete,
  }), { successful: 0, failed: 0, incomplete: 0 });
  return <section className="cc-workflow" aria-label="爆款流水线就绪检查">
    <header><div><h2>爆款流水线 · 使用前检查</h2>{report.attention_count > 0 && <p>{report.attention_count} 个环节需要处理。</p>}</div>
      <span className={`cc-status ${report.attention_count ? "is-error" : "is-ready"}`}>{report.attention_count ? "有待处理项" : "基础条件已检查"}</span></header>
    <ol>{report.stages.map(stage => <li key={stage.id}>
      <div><strong>{stage.step}. {stage.title}</strong><span>{stage.status === "prerequisites_ready" ? "基础条件已检查" : "需要处理"}</span></div>
      {(stage.status === "needs_attention" || ["extract", "writing", "publishing"].includes(stage.id)) && <p>{stage.message}</p>}
      {stage.action !== "components" && <button type="button" className="text-button" disabled={disabled} onClick={() => onAction(stage.action)}>{stage.action === "integrations" ? "配置发布连接" : stage.action === "agent" ? "检查 AI 工具" : "检查制作设置"}</button>}
    </li>)}</ol>
    <details><summary>查看近期任务记录与检查说明</summary>
      <p>近 {report.observations.window_days} 天已保存的任务中，成功 {counts.successful} 次，失败或中断 {counts.failed} 次，部分完成 {counts.incomplete} 次。</p>
      <p>{report.observations.note}</p><p>{report.message}</p>
      {report.observations.truncated && <p>历史记录较多，本次展示有数量上限。</p>}
    </details>
  </section>;
}
