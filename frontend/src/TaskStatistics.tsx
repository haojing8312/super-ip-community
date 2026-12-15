import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { formatPoints } from "./points";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { formatTaskDuration, historyQuery, type HistoryFilters } from "./task-history-api";

type Totals = { count: number; succeeded: number; failed: number; failure_rate: number | null; timed_successes: number; actual_points: string | null; settled_count: number };
type Group = Totals & { label: string; model: string; timing_basis: string; average_seconds: number | null; average_provider_seconds: number | null; provider_timed_successes: number };
type Statistics = { summary: Totals; groups: Group[] };
const bases: Record<string, string> = { local: "本机处理", cloud: "云端处理", local_tracking: "本机跟踪" };
export default function TaskStatistics({ query, filters, onAuthError }: { query: string; filters: HistoryFilters; onAuthError?: (reason: unknown) => void }) {
  const [data, setData] = useState<Statistics | null>(null), [error, setError] = useScopedError(), [tick, setTick] = useState(0);
  const [exporting, setExporting] = useState(false);
  const auth = useRef(onAuthError); auth.current = onAuthError;
  const params = historyQuery(query, filters).toString();
  useEffect(() => {
    let stopped = false; const controller = new AbortController(); setError("");
    api<Statistics>(`/task-activity/analytics?${params}`, { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) }).then(value => { if (!stopped) setData(value); }).catch(reason => {
      if (stopped) return; setError("统计暂时无法读取，请重试。"); if (reason instanceof ApiError && isAuthenticationError(reason)) auth.current?.(reason);
    });
    return () => { stopped = true; controller.abort(); };
  }, [params, tick]);
  async function exportCsv() {
    if (exporting) return; setExporting(true); setError("");
    try {
      const response = await fetch(`/api/task-activity/export.csv?${params}`, { signal: AbortSignal.timeout(20000) });
      if (!response.ok) throw new ApiError(response.status, "export_failed", "导出未完成，请重试。");
      if (!response.headers.get("content-type")?.includes("text/csv")) throw new Error("导出内容无法读取，请重试。");
      const url = URL.createObjectURL(await response.blob()), link = document.createElement("a");
      link.href = url; link.download = "task-history.csv"; document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    } catch (reason) {
      setError(reason instanceof Error ? reason : "导出未完成，请重试。");
      if (reason instanceof ApiError && isAuthenticationError(reason)) auth.current?.(reason);
    } finally { setExporting(false); }
  }
  return <section className="task-statistics" aria-label="任务统计"><div className="task-detail-heading"><h3>任务统计</h3><button type="button" className="secondary" disabled={exporting} onClick={() => void exportCsv()}>{exporting ? "正在导出…" : "导出 CSV"}</button></div>
    <p className="task-detail-note">按名称或编号、类型、模型与时间筛选，保留全部执行状态；同一执行不重复统计。</p>
    {error && <p role="alert" className="task-warning">{error}<button className="text-button" type="button" onClick={() => setTick(v => v + 1)}>重试</button></p>}
    {data ? <><dl className="task-facts task-overview"><div><dt>执行记录</dt><dd>{data.summary.count} 次</dd></div><div><dt>已完成 / 明确失败</dt><dd>{data.summary.succeeded} / {data.summary.failed}</dd></div><div><dt>完整耗时覆盖</dt><dd>{data.summary.timed_successes} / {data.summary.succeeded} 次已完成任务</dd></div></dl>
      <div className="task-statistics-table"><table><thead><tr><th>步骤 / 模型</th><th>耗时口径</th><th>完成 / 失败</th><th>平均耗时</th><th>第三方平均运行</th><th>失败率</th></tr></thead><tbody>{data.groups.map(row => <tr key={`${row.label}:${row.model}:${row.timing_basis}`}><td>{row.label}<small>{row.model === "provider-default" ? "默认模型" : row.model || "未记录模型"}</small></td><td>{bases[row.timing_basis] || "未记录"}</td><td>{row.succeeded} / {row.failed}</td><td>{formatTaskDuration(row.average_seconds)}<small>{row.timed_successes} 次有记录</small></td><td>{formatTaskDuration(row.average_provider_seconds)}<small>{row.provider_timed_successes} 次有记录</small></td><td>{row.failure_rate == null ? "—" : `${(row.failure_rate * 100).toFixed(1)}%`}</td></tr>)}</tbody></table></div>
      {!data.groups.length && <p className="task-empty">此范围内没有可统计的执行记录。</p>}
      <p className="task-detail-note">平均耗时只使用已完成且时间完整的记录。失败率按完成与明确失败计算，取消、处理中和结果待核对不计入。不同耗时口径分开统计，缺失数据不补成零。</p>
    </> : !error && <p role="status">正在读取统计…</p>}
  </section>;
}
