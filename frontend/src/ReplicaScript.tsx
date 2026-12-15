import { useEffect, useRef, useState } from "react";
import { api, type VideoCopyRun, type VideoCopyProject } from "./api";
import { useLocalDraft } from "./localDraft";
import ScriptEditor, { ScriptCandidate } from "./generation/ScriptEditor";

type Saved = { requestId: string; rewriteRequestId: string; projectId: string; runId: string; source: string; facts: string; previous: string; adopted: boolean };
const empty = (): Saved => ({ requestId: "", rewriteRequestId: "", projectId: "", runId: "", source: "", facts: "", previous: "", adopted: false });
export default function ReplicaScript({ userId, scope, value, facts, original, disabled, active, onChange, onError }: {
  userId: string; scope: string; value: string; facts: string; original: string; disabled: boolean; active: boolean;
  onChange: (text: string) => void; onError: (error: unknown) => void;
}) {
  const saved = useLocalDraft<Saved>({ userId, kind: `replica-writing:${scope}`, initialValue: empty,
    validate: (v): v is Saved => !!v && typeof (v as Saved).runId === "string" && typeof (v as Saved).source === "string" });
  const [run, setRun] = useState<VideoCopyRun | null>(null), [busy, setBusy] = useState(false);
  const alive = useRef(true); useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!active || !saved.value.runId) return;
    let cancelled = false;
    async function poll() { try { const result = await api<{ run: VideoCopyRun }>(`/video-copy/runs/${encodeURIComponent(saved.value.runId)}`); if (!cancelled) setRun(result.run); } catch (e) { if (!cancelled) onError(e); } }
    void poll(); const timer = window.setInterval(poll, 2500); return () => { cancelled = true; clearInterval(timer); };
  }, [active, saved.value.runId]);
  const running = run?.status === "running" || run?.status === "queued";
  const stale = !saved.value.adopted && !!saved.value.runId && (value !== saved.value.source || facts !== saved.value.facts);
  async function rewrite() {
    if (!value.trim() || disabled || busy || running) return;
    const requestId = saved.value.requestId || crypto.randomUUID();
    const rewriting = saved.value.rewriteRequestId || crypto.randomUUID();
    if (!saved.update(p => ({ ...p, requestId, rewriteRequestId: rewriting, source: value, facts, adopted: false }))) return;
    setBusy(true);
    try {
      const created = await api<{ project: VideoCopyProject }>("/video-copy/manual-projects", { method: "POST", body: JSON.stringify({ request_id: requestId, title: "视频复刻文案", body: value }) });
      saved.update(p => ({ ...p, projectId: created.project.id }));
      const detail = await api<{ project: VideoCopyProject; run?: VideoCopyRun & { request_id?: string } }>(`/video-copy/projects/${created.project.id}`);
      if (detail.run?.request_id === rewriting) { setRun(detail.run); saved.update(p => ({ ...p, runId: detail.run!.id, requestId: "", rewriteRequestId: "" })); return; }
      const inputs = await api<{ project: VideoCopyProject }>(`/video-copy/projects/${created.project.id}/inputs`, { method: "PUT", body: JSON.stringify({ expected_version: detail.project.version, product: "本次视频内容", selling_points: facts, style: "自然口播，使用提供的门店或商品信息，不编造地点、价格或优惠。" }) });
      const result = await api<{ run: VideoCopyRun }>(`/video-copy/projects/${inputs.project.id}/rewrite`, { method: "POST", body: JSON.stringify({ request_id: rewriting, candidate_mode: true, rewrite_mode: facts.trim() ? "business" : "preserve" }) });
      if (!alive.current) return;
      setRun(result.run); saved.update(p => ({ ...p, runId: result.run.id, requestId: "", rewriteRequestId: "" }));
    } catch (e) { if (alive.current) onError(e); } finally { if (alive.current) setBusy(false); }
  }
  async function cancel() { if (!run) return; try { const result = await api<{ run: VideoCopyRun }>(`/video-copy/runs/${run.id}/cancel`, { method: "POST" }); setRun(result.run); } catch (e) { onError(e); } }
  const candidate = run?.candidate?.body || run?.preview_body || "";
  return <div className="replica-writing">
    {original && <details><summary>查看提取的原文</summary><textarea aria-label="视频原文" readOnly value={original} rows={6} /><button className="secondary" type="button" disabled={disabled} onClick={() => onChange(original)}>使用原文</button></details>}
    <ScriptEditor label="本次口播稿" value={value} onChange={onChange} disabled={disabled} rows={7} placeholder="填写自己的台词，也可以先提取参考视频原文再改写。"
      tools={<><button type="button" className="secondary" title="以当前正文生成改写候选，采用后用于制作" disabled={disabled || busy || running || !value.trim()} onClick={() => void rewrite()}>✦ AI改写</button>{running && <button type="button" className="secondary" onClick={() => void cancel()}>停止改写</button>}</>} />
    {run && <ScriptCandidate body={candidate} busy={busy || running} adopted={saved.value.adopted} reason={stale ? "正文或业务资料已经修改，请按当前版本重新改写。" : run.error?.message}
      progress={<span>{running ? "正在改写…" : run.status === "completed" ? "改写完成" : run.stage}</span>}
      onAdopt={run.status === "completed" && !saved.value.adopted ? () => { if (saved.update(p => ({ ...p, previous: value, adopted: true }))) onChange(candidate); } : undefined}
      onUndo={saved.value.adopted ? () => { onChange(saved.value.previous); saved.update(p => ({ ...p, adopted: false })); } : undefined}
      onDiscard={() => { saved.discard(); setRun(null); }} />}
    {["failed", "interrupted", "cancelled"].includes(run?.status || "") && candidate && <button type="button" className="secondary" disabled={disabled} onClick={() => onChange(candidate)}>将已生成文字恢复到编辑区</button>}
  </div>;
}
