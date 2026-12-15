import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  api,
  type BenchmarkReport,
  type BenchmarkSource,
  type CreationData,
  type IpProfileData,
  type OperatingPlanData,
  type Workspace,
} from "./api";
import type { WorkbenchDestination } from "./WorkbenchHome";

export type WorkbenchDetailTarget =
  | { kind: "creation"; id: string; title: string; destination: "creation" }
  | { kind: "report"; report: BenchmarkReport; destination: "benchmarks" }
  | { kind: "source"; source: BenchmarkSource; destination: "benchmarks" }
  | { kind: "profile"; profile: IpProfileData; destination: "ip" }
  | { kind: "plan"; plan: OperatingPlanData; destination: "plan" }
  | { kind: "workspace"; workspace: Workspace; destination: "content" };

const creationStatus: Record<CreationData["status"], string> = {
  awaiting_topics: "等待生成选题",
  awaiting_selection: "待选择选题",
  awaiting_draft: "等待生成稿件",
  draft: "稿件待确认",
  approved: "稿件已确认",
};

function Field({ label, children }: { label: string; children: ReactNode }) {
  if (children === null || children === undefined || children === "") return null;
  return <div className="detail-field"><dt>{label}</dt><dd>{children}</dd></div>;
}

function safeHttpUrl(value: string) {
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

export default function WorkbenchDetailDrawer({
  target,
  onClose,
  onNavigate,
  onOpenCreation,
  onError,
}: {
  target: WorkbenchDetailTarget | null;
  onClose: () => void;
  onNavigate: (destination: WorkbenchDestination) => void;
  onOpenCreation: (creationId: string) => void;
  onError: (error: unknown) => void;
}) {
  const [creation, setCreation] = useState<CreationData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useScopedError();
  const drawer = useRef<HTMLElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);

  useEffect(() => {
    setCreation(null);
    setError("");
    if (!target || target.kind !== "creation") return;
    let cancelled = false;
    setLoading(true);
    void api<{ creation: CreationData }>(`/creations/${encodeURIComponent(target.id)}`)
      .then((result) => { if (!cancelled) setCreation(result.creation); })
      .catch((failure) => {
        if (cancelled) return;
        setError(failure instanceof Error ? failure : "暂时无法读取这份稿件。");
        onError(failure);
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [onError, target]);

  useEffect(() => {
    if (!target) return;
    returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const timer = window.setTimeout(() => closeButton.current?.focus(), 30);
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = [...(drawer.current?.querySelectorAll<HTMLElement>("button:not([disabled]),a[href],[tabindex]:not([tabindex='-1'])") || [])];
      if (!focusable.length) return;
      const first = focusable[0], last = focusable.at(-1)!;
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      returnFocus.current?.focus();
    };
  }, [onClose, target]);

  if (!target) return null;
  const openModule = () => {
    onClose();
    if (target.kind === "creation") onOpenCreation(target.id);
    else onNavigate(target.destination);
  };
  return (
    <>
      <button type="button" className="detail-drawer-backdrop" aria-label="关闭详情" onClick={onClose} />
      <aside ref={drawer} className="detail-drawer" role="dialog" aria-modal="true" aria-label="工作对象详情">
        <header className="detail-drawer-head">
          <div><h2>{target.kind === "creation" ? target.title : target.kind === "report" ? "对标分析报告" : target.kind === "source" ? target.source.title : target.kind === "profile" ? "正式 IP 档案" : target.kind === "plan" ? "当前计划" : target.workspace.name}</h2></div>
          <button ref={closeButton} type="button" className="detail-drawer-close" onClick={onClose} aria-label="关闭详情">×</button>
        </header>
        <div className="detail-drawer-body">
          {target.kind === "creation" && (
            loading ? <div className="detail-loading"><span /><span /><span /></div> : error ? <div className="detail-empty">{error}</div> : creation ? <>
              <div className="detail-status-row"><span>{creation.format === "article" ? "图文" : "口播稿"}</span><strong>{creationStatus[creation.status]}</strong><span>v{creation.version}</span></div>
              <section className="detail-section"><h3>{creation.current_draft?.title || creation.selected_topic?.title || "尚未形成稿件"}</h3><div className="detail-prose">{creation.current_draft?.body || creation.brief || "等待选题或稿件生成。"}</div></section>
              {creation.current_draft?.notes && <section className="detail-section"><h3>编辑备注</h3><p>{creation.current_draft.notes}</p></section>}
              <dl className="detail-fields"><Field label="历史版本">{creation.revisions.length} 个</Field><Field label="更新时间">{new Date(creation.updated_at).toLocaleString("zh-CN", { hour12: false })}</Field><Field label="依据状态">{creation.is_context_stale ? "依据已有变化，需要复核" : "当前依据有效"}</Field></dl>
            </> : null
          )}
          {target.kind === "report" && <>
            <div className="detail-status-row"><span>对标报告</span><strong>{target.report.is_stale ? "依据已过时" : "可用于选题"}</strong><span>{new Date(target.report.created_at).toLocaleDateString("zh-CN")}</span></div>
            <section className="detail-section"><h3>报告摘要</h3><div className="detail-prose">{target.report.summary}</div></section>
            {!!target.report.findings.length && <section className="detail-section"><h3>主要发现</h3><div className="detail-findings">{target.report.findings.map((finding, index) => <article key={`${finding.source_id}-${index}`}><blockquote>{finding.excerpt}</blockquote><p>{finding.observation}</p></article>)}</div></section>}
            <section className="detail-section"><h3>建议</h3><div className="detail-prose">{target.report.recommendations || "未提供建议。"}</div></section>
            {target.report.limitations && <section className="detail-section"><h3>适用限制</h3><p>{target.report.limitations}</p></section>}
          </>}
          {target.kind === "source" && <>
            <div className="detail-status-row"><span>{target.source.kind === "account" ? "参考账号" : "参考作品"}</span><strong>{target.source.access_status === "retrieved" || target.source.access_status === "provided" ? "资料可用" : "待补充内容"}</strong><span>v{target.source.version}</span></div>
            <dl className="detail-fields"><Field label="链接">{safeHttpUrl(target.source.url) ? <a href={safeHttpUrl(target.source.url)!} target="_blank" rel="noreferrer">{target.source.url}</a> : target.source.url || "未提供"}</Field><Field label="关注点">{target.source.notes}</Field></dl>
            <section className="detail-section"><h3>原文资料</h3><div className="detail-prose">{target.source.evidence_text || "尚未取得可分析的原文资料。"}</div></section>
          </>}
          {target.kind === "profile" && <>
            <div className="detail-status-row"><span>IP 定位</span><strong>已确认</strong><span>v{target.profile.version}</span></div>
            <dl className="detail-fields"><Field label="定位">{target.profile.fields.positioning}</Field><Field label="业务">{target.profile.fields.business}</Field><Field label="受众">{target.profile.fields.audience}</Field><Field label="目标">{target.profile.fields.goals}</Field><Field label="内容栏目">{target.profile.fields.columns}</Field><Field label="表达方式">{target.profile.fields.voice}</Field></dl>
          </>}
          {target.kind === "plan" && <>
            <div className="detail-status-row"><span>当前计划</span><strong>{target.plan.is_stale ? "需要复核" : "已确认"}</strong><span>v{target.plan.version}</span></div>
            <dl className="detail-fields"><Field label="目标">{target.plan.fields.objective}</Field><Field label="成功信号">{target.plan.fields.success_signal}</Field><Field label="平台">{target.plan.fields.platforms.join("、")}</Field><Field label="内容形式">{target.plan.fields.formats.join("、")}</Field><Field label="每周投入">{target.plan.fields.weekly_hours === null ? "未填写" : `${target.plan.fields.weekly_hours} 小时`}</Field><Field label="每周产出">{target.plan.fields.weekly_output_target === null ? "未填写" : `${target.plan.fields.weekly_output_target} 条`}</Field><Field label="可用资料">{target.plan.fields.available_materials}</Field></dl>
          </>}
          {target.kind === "workspace" && <>
            <div className="detail-status-row"><span>内容工作区</span><strong>已连接</strong></div>
            <dl className="detail-fields"><Field label="工作区名称">{target.workspace.name}</Field><Field label="本地目录"><code>{target.workspace.root_path}</code></Field><Field label="最近扫描任务">{target.workspace.last_scan_job_id || "尚未扫描"}</Field></dl>
          </>}
        </div>
        <footer className="detail-drawer-footer"><span>只读预览</span><button type="button" className="primary" onClick={openModule}>{target.kind === "creation" ? "打开创作任务" : target.kind === "report" || target.kind === "source" ? "打开对标分析" : target.kind === "profile" ? "打开我的 IP" : target.kind === "plan" ? "打开当前计划" : "打开内容工作区"} <span aria-hidden="true">↗</span></button></footer>
      </aside>
    </>
  );
}
