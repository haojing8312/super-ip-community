import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { formatPoints } from "./points";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { taskHistory, formatTaskDuration, formatTaskTime, type HistoryAttempt, type HistoryDetail, type HistoryTarget } from "./task-history-api";
import type { TaskTarget } from "./task-records";
import { FileDownloadLink } from "./LocalFileActions";
import TaskNumber from "./TaskNumber";
import WorkflowExecutionProgress from "./WorkflowExecutionProgress";

const parameterNames: Record<string, string> = { model_code: "模型", speed: "语速", emotion: "情绪", pitch: "音高", volume: "音量", emotion_prompt: "情绪描述", emotion_strength: "情绪强度", dialect: "方言", target_seconds: "目标时长（秒）", target_words: "目标字数", style: "风格", width: "宽度", height: "高度", at: "取帧时间（秒）", template: "模板", instruction: "制作要求", remove_silence: "移除静音", voice_volume: "人声音量", bgm_volume: "配乐音量", prompt_template_id: "模板编号", prompt_template_version: "模板版本", language: "语言", seed: "随机种子", voice_modify: "声音调整", similarity: "相似度", denoise: "降噪", normalize: "音量归一", language_boost: "语言增强" };
const order = ["transcription", "brain", "topics", "scripts", "writing", "narration", "tts", "audio_generate", "avatar", "lip_sync", "photo_avatar", "economy_avatar", "captions", "edit", "metadata", "cover"];
const roles: Record<string, string> = { voice: "声音", audio: "配音", avatar: "形象", emotion_audio: "情绪参考", video: "视频" };

function Attempt({ item, attempts }: { item: HistoryAttempt; attempts: HistoryAttempt[] }) {
  const parent = attempts.find(row => row.id === item.source_job_id);
  const media = ["narration", "tts", "audio_generate", "avatar", "lip_sync", "photo_avatar", "economy_avatar", "edit", "media", "video_generate"].includes(item.kind);
  const cloudClock = item.timing_basis === "cloud";
  const processingLabel = cloudClock ? "云端处理耗时" : item.timing_basis === "local_tracking" ? "本机跟踪耗时" : "处理耗时";
  return <details className="task-attempt" data-attempt-id={item.id}>
    <summary><span><strong>{item.label} · 第 {item.attempt_number} 次</strong><small>{formatTaskTime(item.timing.created_at)}</small></span><span className="task-attempt-badges">{item.selected && <span className="task-selected">已选用</span>}{item.reference && <span>引用已有记录</span>}<span className={`task-status ${item.state}`}>{item.status}</span></span></summary>
    <div className="task-attempt-body">
      <TaskNumber label={cloudClock ? "云端任务编号" : "执行编号"} value={item.business_number || item.id} />
      {!cloudClock && <TaskNumber label="云端任务编号" value={item.cloud_business_number || item.identifiers.cloud_job_id} />}
      <dl className="task-facts task-attempt-summary">
        <div><dt>{processingLabel}</dt><dd>{formatTaskDuration(item.timing.processing_seconds)}</dd></div>
        <div><dt>总等待时间</dt><dd>{formatTaskDuration(item.timing.total_seconds)}</dd></div>
        {media && <div><dt>音视频时长</dt><dd>{formatTaskDuration(item.duration_seconds)}</dd></div>}
        {item.model && <div><dt>模型</dt><dd>{item.model === "provider-default" ? "默认模型" : item.model}</dd></div>}
        {item.provider_run_seconds != null && <div><dt>第三方运行耗时</dt><dd>{formatTaskDuration(item.provider_run_seconds)}</dd></div>}
        {item.revision !== null && <div><dt>{item.revision_role === "output" ? "生成稿件" : "使用稿件"}</dt><dd>第 {item.revision} 版</dd></div>}
        {item.source_job_id && <div><dt>使用的生成结果</dt><dd>{parent ? `${parent.label} · 第 ${parent.attempt_number} 次` : "此前生成的结果"}</dd></div>}
      </dl>
      {item.stale && <p className="task-detail-note">当前稿件已有变化，此结果使用的是此前的稿件版本。</p>}
      {item.timing_basis === "local_tracking" && <p className="task-detail-note">本机跟踪耗时包含等待云端结果和保存文件的时间。</p>}
      <details className="task-input-details"><summary>详细时间</summary><dl className="task-facts">
        <div><dt>{item.timing.imported ? "保存时间" : cloudClock ? "云端提交时间" : "提交时间"}</dt><dd>{formatTaskTime(item.timing.created_at)}</dd></div>
        <div><dt>{cloudClock ? "云端开始时间" : "开始时间"}</dt><dd>{formatTaskTime(item.timing.started_at)}</dd></div>
        <div><dt>{cloudClock ? "云端结束时间" : "结束时间"}</dt><dd>{formatTaskTime(item.timing.finished_at)}</dd></div>
        <div><dt>{cloudClock ? "云端排队" : "本机排队"}</dt><dd>{formatTaskDuration(item.timing.queue_seconds)}</dd></div>
        {!cloudClock && item.cloud_timing && <><div><dt>云端处理耗时</dt><dd>{formatTaskDuration(item.cloud_timing.processing_seconds)}</dd></div><div><dt>云端排队</dt><dd>{formatTaskDuration(item.cloud_timing.queue_seconds)}</dd></div></>}
      </dl>{item.execution === "cloud" && <p className="task-detail-note">云端排队是平台开始处理前的等待，不代表第三方内部排队时间。</p>}</details>
      {item.assets.length > 0 && <div className="task-asset-list">{item.assets.map((asset, index) => <div className="task-asset" key={`${asset.role}:${asset.id}:${index}`}>{asset.preview_url && <img src={asset.preview_url} alt={asset.name || roles[asset.role] || "参考素材"} loading="lazy" />}<div><small>{roles[asset.role] || "素材"}</small><span>{asset.name || `${roles[asset.role] || "已选"}资料`}{asset.version ? ` · 第 ${asset.version} 版` : ""}</span></div></div>)}</div>}
      {Object.keys(item.parameters).length > 0 && <details className="task-input-details"><summary>生成参数</summary><dl className="task-facts">{Object.entries(item.parameters).map(([name, value]) => <div key={name}><dt>{parameterNames[name] || name}</dt><dd>{typeof value === "boolean" ? value ? "是" : "否" : value === "provider-default" ? "默认模型" : value}</dd></div>)}</dl></details>}
      {item.input_text && <details className="task-input-details"><summary>输入正文</summary><pre>{item.input_text}</pre></details>}
      {item.output_text && <details className="task-input-details"><summary>生成正文</summary><pre>{item.output_text}</pre></details>}
      <details className="task-input-details"><summary>任务关联与素材编号</summary>
        <TaskNumber label="主任务编号" value={item.workflow_number || item.identifiers.workflow_id} />
        {item.business_number && <TaskNumber label="原始记录 ID" value={item.id} />}
        {!cloudClock && item.cloud_business_number && <TaskNumber label="云端记录 ID" value={item.identifiers.cloud_job_id} />}
        {item.identifiers.request_id !== item.id && <TaskNumber label="请求编号" value={item.identifiers.request_id} />}
        <TaskNumber label="来源执行编号" value={item.source_job_id} />
        {item.assets.map((asset, index) => <TaskNumber key={`${asset.id}:${index}`} label={`${roles[asset.role] || "素材"}编号`} value={asset.id} />)}
      </details>
      {item.error && <p role="status" className="task-warning">{item.error}</p>}
      {item.file_url && <div className="task-result-links"><a href={item.file_url} target="_blank" rel="noreferrer">打开生成结果</a><FileDownloadLink fileUrl={item.file_url}>下载</FileDownloadLink></div>}
    </div>
  </details>;
}

export default function TaskHistoryDetail({ target, onNavigate, onAuthError }: { target: HistoryTarget; onNavigate: (target: TaskTarget) => void; onAuthError?: (reason: unknown) => void }) {
  const [destinationChoice, setDestinationChoice] = useState("");
  const [detail, setDetail] = useState<HistoryDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useScopedError();
  const [refresh, setRefresh] = useState(0);
  const [offset, setOffset] = useState(0);
  const auth = useRef(onAuthError); auth.current = onAuthError;
  useEffect(() => {
    const controller = new AbortController(); let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let reading = false;
    async function read() {
      if (stopped || document.hidden || reading) return;
      reading = true; setLoading(true);
      try {
        const value = await taskHistory.detail(target, offset, AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]));
        if (!stopped) { setDetail(previous => ({ ...value, attempts: offset && previous ? [...new Map([...previous.attempts, ...value.attempts].map(item => [item.key, item])).values()] : value.attempts })); setError(""); }
      } catch (reason) {
        if (!stopped) { setError("暂时无法读取任务详情，请重试。"); if (reason instanceof ApiError && isAuthenticationError(reason)) { stopped = true; auth.current?.(reason); } }
      } finally { reading = false; if (!stopped) { setLoading(false); timer = setTimeout(() => void read(), 10000); } }
    }
    const visible = () => { if (!document.hidden) { clearTimeout(timer); void read(); } };
    document.addEventListener("visibilitychange", visible); void read();
    return () => { stopped = true; controller.abort(); clearTimeout(timer); document.removeEventListener("visibilitychange", visible); };
  }, [target.source, target.id, offset, refresh]);
  const grouped = new Map<string, HistoryAttempt[]>();
  for (const item of detail?.attempts || []) { const group = item.label; grouped.set(group, [...(grouped.get(group) || []), item]); }
  const groups = [...grouped.entries()].sort((a, b) => {
    const rank = (kind: string) => order.includes(kind) ? order.indexOf(kind) : 99;
    return rank(a[1][0].kind) - rank(b[1][0].kind);
  });
  for (const [, items] of groups) items.sort((a, b) => Number(b.selected) - Number(a.selected) || b.attempt_number - a.attempt_number);
  const hasDestination = detail && Object.prototype.hasOwnProperty.call(detail, "destination");
  const destination = hasDestination ? detail.destination || detail.destinations?.find(item => `${item.target.source}:${item.target.id}` === destinationChoice)?.target : !["content_prepare", "writing", "transcription", "voices", "scenes", "orchestration", "downloads", "reviews"].includes(target.source) ? target as TaskTarget : null;
  return <section className="task-history-detail" aria-label="任务详情" aria-busy={loading}>
    <div className="task-detail-heading"><h3>{detail?.task.title || "任务详情"}</h3><button className="text-button" type="button" disabled={loading} onClick={() => { setOffset(0); setRefresh(value => value + 1); }}>刷新详情</button></div>
    {error && <p className="task-warning" role="alert">{error}<button type="button" className="text-button" onClick={() => setRefresh(value => value + 1)}>重试</button></p>}
    {detail && <><p className={`task-status ${detail.task.state}`}>{detail.task.status}</p><TaskNumber label={detail.task.is_workflow ? "主任务编号" : "任务编号"} value={detail.task.task_number} />
      {detail.execution && <WorkflowExecutionProgress execution={detail.execution} onNavigate={onNavigate} onAuthError={onAuthError} onUpdated={execution => setDetail(previous => previous ? { ...previous, execution } : previous)} />}
      {detail.task.is_workflow && <details className="task-input-details"><summary>耗时与费用统计</summary><dl className="task-facts task-overview"><div><dt>创建时间</dt><dd>{formatTaskTime(detail.task.created_at)}</dd></div><div><dt>执行记录</dt><dd>{detail.totals.own_attempts} 次</dd></div><div><dt>已记录历时（含操作间隔）</dt><dd>{formatTaskDuration(detail.totals.recorded_span_seconds)}</dd></div><div><dt>已记录处理耗时合计</dt><dd>{formatTaskDuration(detail.totals.processing_seconds_sum)}</dd></div></dl><p className="task-detail-note">{detail.totals.timed_attempts}/{detail.totals.own_attempts} 次执行有完整耗时。合计会累加并行步骤，不代表整条流程的等待时间；引用的已有记录不重复计入。</p></details>}
      {!!detail.destinations?.length && <label>选择所在项目<select aria-label="选择所在项目" value={destinationChoice} onChange={event => setDestinationChoice(event.target.value)}><option value="">请选择项目</option>{detail.destinations.map(item => <option key={`${item.target.source}:${item.target.id}`} value={`${item.target.source}:${item.target.id}`}>{item.label}</option>)}</select></label>}
      {(destination || !!detail.destinations?.length) && <button type="button" className="secondary" disabled={!destination} onClick={() => { if (destination) onNavigate(destination); }}>{destination?.source === "projects" ? "进入对应项目" : "打开对应功能"}</button>}
      {!destination && detail.destination_message && <p className="task-detail-note">{detail.destination_message}</p>}
      {detail.revisions.length > 0 && <details className="task-input-details"><summary>口播稿历史版本 · {detail.revisions.length} 版</summary>{detail.revisions.map(revision => <details className="task-input-details" key={`${revision.creation_id}:${revision.number}`}><summary>{revision.title || "口播稿"} · 第 {revision.number} 版 · {formatTaskTime(revision.created_at)} · {revision.actor === "user" ? "手动保存" : "生成后保存"}</summary><pre>{revision.body}</pre></details>)}</details>}
      {detail.execution && groups.length > 0 && <h3>历史执行记录</h3>}
      {groups.map(([label, items]) => <section className="task-step" key={label}><h4>{label}<span>{items.length} 条{detail.next_offset !== null ? "（已加载）" : ""}</span></h4>{items.map(item => <Attempt key={item.key} item={item} attempts={detail.attempts} />)}</section>)}
      {!detail.total && <p className="task-empty">还没有执行记录，可以打开项目继续创作。</p>}
      {detail.next_offset !== null && <button className="secondary" type="button" disabled={loading} onClick={() => setOffset(detail.next_offset!)}>{loading ? "正在读取…" : "加载更早执行记录"}</button>}
    </>}
    {loading && !detail && <p role="status">正在读取任务详情…</p>}
  </section>;
}
