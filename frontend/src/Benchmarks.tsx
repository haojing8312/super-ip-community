import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, BenchmarkReport, BenchmarkSource } from "./api";
import Discovery from "./Discovery";
import PlatformBrowser from './PlatformBrowser';
import LocalAgentPanel from "./LocalAgent";
import { useConfirmDialog } from "./ConfirmDialog";
import "./creation-benchmark-layout.css";

const statuses: Record<string, string> = {
  pending: "等待读取",
  provided: "你提供的资料",
  retrieved: "已获取原文",
  unavailable: "暂时无法读取",
};

type Fields = Pick<
  BenchmarkSource,
  "title" | "kind" | "url" | "notes" | "evidence_text" | "access_status"
>;
type Editor = { id?: string; version?: number; fields: Fields };
const blank = (): Editor => ({
  fields: {
    title: "",
    kind: "account",
    url: "",
    notes: "",
    evidence_text: "",
    access_status: "pending",
  },
});
function safeUrl(url: string) {
  try {
    return ["http:", "https:"].includes(new URL(url).protocol)
      ? url
      : undefined;
  } catch {
    return undefined;
  }
}

export default function Benchmarks({
  onAuthError,
  active,
  onCreateFromReport,
  onRadar,
  onOpenCreation,
}: {
  onAuthError: (error: unknown) => void;
  active: boolean;
  onRadar?: (sourceId:string)=>void;
  onCreateFromReport: (reportId: string) => void;
  onOpenCreation: (creationId: string) => void;
}) {
  const confirm = useConfirmDialog(active);
  const [sources, setSources] = useState<BenchmarkSource[]>([]);
  const [reports, setReports] = useState<BenchmarkReport[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [conflict, setConflict] = useState(false);
  const [analysisRequest,setAnalysisRequest]=useState<{id:string;message:string;contextId:string}|null>(null);
  const [analyzing,setAnalyzing]=useState(false);
  const analysisLock=useRef(false);
  const analysisBusy=useCallback((value:boolean)=>{analysisLock.current=value;setAnalyzing(value);},[]);
  const alive = useRef(false);
  const request = useRef(0);
  const handleError = useCallback(
    (failure: unknown) => {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) {
        onAuthError(failure);
        return;
      }
      if (failure instanceof ApiError && failure.status === 409) {
        setConflict(true);
        setError(
          "资料已被更新，你的文字仍保留在编辑框。本次没有覆盖新版本。请复制要保留的文字，取消编辑后重新打开最新资料再调整。",
        );
      } else
        setError(
          failure instanceof Error ? failure : "操作未完成，请重试。",
        );
    },
    [onAuthError],
  );
  const load = useCallback(async (silent = false) => {
    const id = ++request.current;
    if (!silent) { setLoading(true); setError(""); }
    try {
      const [sourceResult, reportResult] = await Promise.all([
        api<{ items: BenchmarkSource[] }>("/benchmarks"),
        api<{ items: BenchmarkReport[] }>("/benchmarks/reports"),
      ]);
      if (!alive.current || request.current !== id) return;
      setSources(sourceResult.items);
      setReports(reportResult.items);
      setLoaded(true);
      setError("");
    } catch (failure) {
      if (request.current === id) handleError(failure);
    } finally {
      if (alive.current && request.current === id) setLoading(false);
    }
  }, [handleError]);
  useEffect(() => {
    if (active && alive.current) void load();
  }, [active, load]);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
      request.current++;
    };
  }, [load]);
  useEffect(() => {
    if (!active || editor || loading || saving) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) void load(true);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [active, editor, loading, saving, load]);
  async function edit(next: Editor) {
    if (editor && !await confirm({
      title: "放弃未保存的修改？",
      message: "切换资料后，当前尚未保存的文字会丢失。",
      confirmLabel: "放弃修改",
      cancelLabel: "继续编辑",
      tone: "danger",
    }))
      return;
    setEditor(next);
    setConflict(false);
    setError("");
    setNotice("");
  }
  function field<K extends keyof Fields>(key: K, value: Fields[K]) {
    setEditor((current) =>
      current
        ? { ...current, fields: { ...current.fields, [key]: value } }
        : null,
    );
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!editor || saving || conflict) return;
    const fields = editor.fields;
    if (!fields.url.trim() && !fields.evidence_text.trim()) {
      setError("请至少提供链接或原文资料。");
      return;
    }
    if (fields.url.trim() && !safeUrl(fields.url.trim())) {
      setError("链接需要以 http:// 或 https:// 开头。");
      return;
    }
    if (
      editor.id &&
      ["provided", "retrieved"].includes(fields.access_status) &&
      !fields.evidence_text.trim()
    ) {
      setError("标记已提供或已获取时，需要填写真实原文资料。");
      return;
    }
    if (
      editor.id &&
      fields.access_status === "unavailable" &&
      !fields.notes.trim()
    ) {
      setError("请在关注点中补充无法读取的原因。");
      return;
    }
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const { access_status, ...creation } = fields;
      await api(
        editor.id
          ? `/benchmarks/${encodeURIComponent(editor.id)}`
          : "/benchmarks",
        {
          method: editor.id ? "PUT" : "POST",
          body: JSON.stringify(
            editor.id
              ? { ...fields, expected_version: editor.version }
              : creation,
          ),
        },
      );
      if (!alive.current) return;
      setEditor(null);
      setNotice(
        "资料已保存。仅保存链接不会自动抓取内容，请在 WorkBuddy 中继续分析。",
      );
      await load();
    } catch (failure) {
      handleError(failure);
    } finally {
      if (alive.current) setSaving(false);
    }
  }
  function analyze(selected:BenchmarkSource[]) {
    if(analysisLock.current||!selected.length)return;
    analysisLock.current=true;setAnalyzing(true);
    setNotice("");
    setAnalysisRequest({id:crypto.randomUUID(),contextId:selected.length===1?selected[0].id:'',message:`请分析以下已保存的对标资料：${selected.map(s=>`${s.title}（版本${s.version}，保存时间${new Date(s.updated_at).toLocaleString()}）`).join('；')}。先读取最新资料及已确认IP，只使用这些来源已有的真实证据；资料已读取，无需重复抓取。说明样本范围，区分观察、可借鉴方法和差异化建议，不把标题或发布文案当作视频完整逐字稿。完成后通过工作台工具保存报告。此次只做对标分析，不创建选题、媒体生成或发布任务。`});
  }

  return (
    <div className="benchmark-page">
      <div className="page-heading">
        <div>
          <h1>对标分析</h1>
          <p className="muted">
            收集值得参考的账号与作品，把分析结论带入下一次创作。
          </p>
        </div>
        <div className="page-actions">
        <LocalAgentPanel scene="benchmarks" contextId={analysisRequest?.contextId||''} active={active} onAuthError={onAuthError} launchRequest={analysisRequest} onBusyChange={analysisBusy} onDone={()=>void load(true)} />
        <button
          className="secondary"
          onClick={() => void load()}
          disabled={loading || saving}
        >
          {loading ? "正在读取…" : "刷新资料与报告"}
        </button>
        </div>
      </div>
      <PlatformBrowser active={active} onAuthError={onAuthError} onImported={()=>void load(true)}/>
      <ol className="benchmark-flow" aria-label="对标分析流程">
        <li><span>01</span><strong>收集对标资料</strong><small>添加链接，或让 WorkBuddy 寻找</small></li>
        <li><span>02</span><strong>分析内容与方法</strong><small>在 WorkBuddy 执行，保存有依据的报告</small></li>
        <li><span>03</span><strong>转成自己的选题</strong><small>选择报告，带入创作任务</small></li>
      </ol>
      <Discovery onAuthError={onAuthError} onAccepted={load} />
      {error && (
        <div className="alert error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="alert notice" role="status">
          {notice}
        </div>
      )}
      {editor && (
        <section className="panel ip-editor benchmark-editor">
          <h2>{editor.id ? "修改对标资料" : "添加你关注的账号或作品"}</h2>
          <p className="muted">
            起个方便辨认的名字，粘贴链接，说说想学什么即可。没有链接也可以在下方粘贴原文。
          </p>
          <form onSubmit={save}>
            <fieldset className="ip-fieldset" disabled={saving}>
              <div className="ip-form-grid">
                <div>
                  <label htmlFor="benchmark-title">资料名称 *</label>
                  <input
                    id="benchmark-title"
                    value={editor.fields.title}
                    required
                    onChange={(e) => field("title", e.target.value)}
                    placeholder="例如：我关注的知识分享账号"
                  />
                </div>
                <div>
                  <label htmlFor="benchmark-kind">这是什么？</label>
                  <select
                    id="benchmark-kind"
                    value={editor.fields.kind}
                    onChange={(e) =>
                      field("kind", e.target.value as Fields["kind"])
                    }
                  >
                    <option value="account">一个账号</option>
                    <option value="work">一篇图文或一个视频</option>
                  </select>
                </div>
                <div className="ip-wide">
                  <label htmlFor="benchmark-url">账号主页或作品链接</label>
                  <input
                    id="benchmark-url"
                    type="url"
                    value={editor.fields.url}
                    onChange={(e) => field("url", e.target.value)}
                    placeholder="https://…"
                  />
                </div>
                <div className="ip-wide">
                  <label htmlFor="benchmark-notes">你关注它什么？</label>
                  <textarea
                    id="benchmark-notes"
                    rows={2}
                    value={editor.fields.notes}
                    onChange={(e) => field("notes", e.target.value)}
                    placeholder="例如：选题贴近客户、开头吸引人，想学习它如何讲清楚专业知识。"
                  />
                </div>
              </div>
              <details
                className="benchmark-evidence-editor"
                open={!!editor.id || undefined}
              >
                <summary>补充原文或截图文字（可选）</summary>
                <p className="muted">
                  粘贴真实原文，或注明截图来源、日期及其中可见的文字。未知粉丝数、播放量等留空，不要估算。
                </p>
                <label htmlFor="benchmark-evidence">原文资料</label>
                <textarea
                  id="benchmark-evidence"
                  rows={6}
                  value={editor.fields.evidence_text}
                  onChange={(e) => field("evidence_text", e.target.value)}
                />
                {editor.id && (
                  <>
                    <label htmlFor="benchmark-status">资料读取状态</label>
                    <select
                      id="benchmark-status"
                      value={editor.fields.access_status}
                      onChange={(e) =>
                        field(
                          "access_status",
                          e.target.value as Fields["access_status"],
                        )
                      }
                    >
                      {Object.entries(statuses).map(([value, label]) => (
                        <option key={value} value={value}>
                          {label}
                        </option>
                      ))}
                    </select>
                    <p className="footnote">
                      仅有链接请选择“等待读取”；无法读取时，请在关注点中说明原因。
                    </p>
                  </>
                )}
              </details>
              {conflict && (
                <p className="alert error">
                  请先保留文字，再取消编辑、刷新资料并重新打开最新版本。
                </p>
              )}
              <div className="ip-actions">
                <button
                  className="primary"
                  disabled={conflict || loading || !editor.fields.title.trim()}
                >
                  {saving ? "正在保存…" : "保存资料"}
                </button>
                <button
                  type="button"
                  className="secondary"
                  onClick={async () => {
                    if (await confirm({
                      title: "放弃未保存的修改？",
                      message: "关闭编辑后，尚未保存的资料修改会丢失。",
                      confirmLabel: "放弃修改",
                      cancelLabel: "继续编辑",
                      tone: "danger",
                    })) {
                      setEditor(null);
                      setConflict(false);
                      setError("");
                    }
                  }}
                >
                  取消编辑
                </button>
              </div>
            </fieldset>
          </form>
        </section>
      )}
      {!loaded && loading && (
        <p role="status" className="muted">
          正在读取对标资料…
        </p>
      )}
      <div className="benchmark-columns">
      {loaded && (
        <section className="benchmark-sources">
          <div className="benchmark-column-heading">
          <h2>
            我的对标资料 <span className="count">{sources.length}</span>
          </h2>
          <button className="primary" onClick={() => edit(blank())} disabled={saving}>添加账号／作品</button>
          </div>
          <p className="muted benchmark-column-caption">保存链接、关注点和原文，作为分析的依据。</p>
          {!sources.length && (
            <div className="panel empty-state">
              <h3>从一个参考账号开始</h3>
              <p>添加你想学习的账号或作品链接，记录你关注的内容与表达方式。</p>
            </div>
          )}
          <div className="benchmark-source-grid">
            {sources.map((source) => (
              <article className="panel ip-draft" key={source.id}>
                <div className="ip-draft-heading">
                  <h3>{source.title}</h3>
                  {source.kind==="account"&&onRadar&&<button className="text-button" onClick={()=>onRadar(source.id)}>雷达关注设置</button>}
                  <span
                    className={`status-tag ${["pending", "unavailable"].includes(source.access_status) ? "warning" : ""}`}
                  >
                    {statuses[source.access_status] || "状态未知"}
                  </span>
                </div>
                <p className="footnote">
                  {source.kind === "account" ? "账号" : "作品"} · 版本{" "}
                  {source.version} ·{" "}
                  {new Date(source.updated_at).toLocaleString()}
                </p>
                {source.url && (
                  <p className="benchmark-link">
                    {safeUrl(source.url) ? (
                      <a href={source.url} target="_blank" rel="noreferrer">
                        {source.url}
                      </a>
                    ) : (
                      source.url
                    )}
                  </p>
                )}
                <p className="ip-summary">{source.notes || "尚未填写关注点"}</p>
                {source.evidence_text ? (
                  <details className="benchmark-evidence">
                    <summary>查看原文资料</summary>
                    <p>{source.evidence_text}</p>
                  </details>
                ) : (
                  <p className="muted">
                    尚无原文证据，不能仅凭链接生成有依据的分析。
                  </p>
                )}
                <div className="ip-actions"><button className="primary" disabled={analyzing||saving||!source.evidence_text.trim()} onClick={()=>analyze([source])}>{analyzing?'正在分析…':'分析这份资料'}</button><button
                  className="secondary"
                  disabled={saving}
                  onClick={() =>
                    edit({
                      id: source.id,
                      version: source.version,
                      fields: {
                        title: source.title,
                        kind: source.kind,
                        url: source.url,
                        notes: source.notes,
                        evidence_text: source.evidence_text,
                        access_status: source.access_status,
                      },
                    })
                  }
                >
                  编辑资料
                </button>
                </div>
              </article>
            ))}
          </div>
        </section>
      )}
      {loaded && (
        <section className="benchmark-reports">
          <div className="benchmark-column-heading">
          <h2>
            分析报告 <span className="count">{reports.length}</span>
          </h2>
          <button className="secondary" disabled={analyzing||!sources.some(s=>s.evidence_text.trim())} onClick={()=>analyze(sources.filter(s=>s.evidence_text.trim()))}>{analyzing?'WorkBuddy 正在分析…':'让 WorkBuddy 分析'}</button>
          </div>
          <p className="muted benchmark-column-caption">
            最近 20 份报告；可将有效分析直接带入选题。
          </p>
          {!reports.length && (
            <div className="panel empty-state">
              <h3>还没有分析报告</h3>
              <p>
                保存资料后即可让 WorkBuddy 分析，报告保存后会自动显示在这里。
              </p>
            </div>
          )}
          {reports.map((report, index) => (
            <article key={report.id} className="panel benchmark-report" data-report-id={report.id}>
              <details className="benchmark-report-disclosure" open={index === 0 || undefined}>
              <summary>
              <div className="ip-draft-heading">
                <h3>
                  对标分析 · {new Date(report.created_at).toLocaleString()}
                </h3>
                {report.is_stale && (
                  <span className="status-tag warning">需要更新</span>
                )}
              </div>
              </summary>
              <div className="benchmark-report-content">
              <p className="footnote">
                {report.profile_version
                  ? `基于已确认 IP 版本 ${report.profile_version}`
                  : "未使用已确认 IP 档案，仅作一般分析"}
              </p>
              {report.is_stale && (
                <p className="alert notice">
                  资料或 IP 档案已变化。本报告保留当时的依据，请让 WorkBuddy
                  重新分析后再用于当前决策。
                </p>
              )}
              <div className="ip-actions">
                <button className="primary" disabled={report.is_stale || !report.profile_version} onClick={() => onCreateFromReport(report.id)}>基于这份分析策划选题</button>
              </div>
              {!report.profile_version && <p className="footnote">请先确认 IP 定位，再结合定位重新分析这份资料后策划选题。</p>}
              <h4>分析总结</h4>
              <p className="ip-summary">{report.summary}</p>
              <h4>原文与观察</h4>
              {report.findings.map((finding, index) => (
                <div
                  className="benchmark-finding"
                  key={`${finding.source_id}-${index}`}
                >
                  <p className="footnote">
                    来源：
                    {report.source_snapshots.find(
                      (source) => source.id === finding.source_id,
                    )?.title || finding.source_id}
                  </p>
                  <blockquote>{finding.excerpt}</blockquote>
                  <p className="ip-summary">
                    <strong>观察：</strong>
                    {finding.observation}
                  </p>
                </div>
              ))}
              <h4>给你的建议</h4>
              <p className="ip-summary">
                {report.recommendations || "未提供建议"}
              </p>
              <h4>分析局限</h4>
              <p className="ip-summary">
                {report.limitations || "报告未注明局限，请结合来源资料判断。"}
              </p>
              <details className="benchmark-evidence">
                <summary>
                  查看报告使用的来源资料（{report.source_snapshots.length}{" "}
                  份）
                </summary>
                {report.source_snapshots.map((source) => (
                  <div className="benchmark-snapshot" key={source.id}>
                    <h4>
                      {source.title} · 版本 {source.version}
                    </h4>
                    <p className="footnote">
                      {statuses[source.access_status] || "状态未知"} ·{" "}
                      {source.url || "用户提供的原文资料"}
                    </p>
                    <p>关注点：{source.notes || "未填写"}</p>
                    <p>{source.evidence_text}</p>
                  </div>
                ))}
              </details>
              </div>
              </details>
            </article>
          ))}
        </section>
      )}
      </div>
    </div>
  );
}
