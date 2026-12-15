import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type VideoCopyProject } from "./api";
import { useLocalDraft } from "./localDraft";
import ScriptEditor from "./generation/ScriptEditor";
import "./manual-script.css";

type ManualDraft = { title: string; body: string; requestId: string; requestPayload: string };
const initial = (): ManualDraft => ({ title: "", body: "", requestId: "", requestPayload: "" });
const valid = (value: unknown): value is ManualDraft => Boolean(value && typeof value === "object"
  && ["title", "body", "requestId", "requestPayload"].every(key => typeof (value as Record<string, unknown>)[key] === "string"));

export type ManualScriptState = { canNext: boolean; busy: boolean; summary: string; statusText: string; next: () => void };

export default function ManualScriptStart({ userId, onSaved, onBusyChange, onAuthError, onState, showContinue = true }: {
  userId: string; onSaved: (project: VideoCopyProject) => void;
  onBusyChange: (busy: boolean) => void; onAuthError: (failure: unknown) => void;
  onState?: (state: ManualScriptState) => void; showContinue?: boolean;
}) {
  const draft = useLocalDraft({ userId, kind: "manual-script-start", initialValue: initial, validate: valid });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const locked = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; onBusyChange(false); }; }, []);
  const blocked = busy || draft.status.state === "conflict" || draft.status.state === "error";
  const saveRef = useRef(save); saveRef.current = save;
  const next = useCallback(() => { if (alive.current) void saveRef.current(); }, []);
  useEffect(() => { onState?.({ canNext: !blocked && !!draft.value.body.trim(), busy,
    summary: draft.value.body.trim().slice(0, 180), statusText: busy ? "正在保存稿件" : draft.value.body.trim() ? "下一步保存正文" : "请填写正文", next });
  }, [blocked, busy, draft.value.body, next, onState]);

  async function save() {
    if (locked.current || blocked || !draft.value.body.trim()) return;
    const input = { title: draft.value.title.trim() || draft.value.body.trim().split('\n')[0].slice(0, 40), body: draft.value.body };
    const payload = JSON.stringify(input);
    const requestId = draft.value.requestPayload === payload && draft.value.requestId ? draft.value.requestId : crypto.randomUUID();
    const submitted = { ...draft.value, requestId, requestPayload: payload };
    if (!draft.update(submitted)) return;
    locked.current = true; setBusy(true); onBusyChange(true); setError("");
    try {
      const result = await api<{ project: VideoCopyProject }>("/video-copy/manual-projects", {
        method: "POST", body: JSON.stringify({ request_id: requestId, ...input }),
      });
      if (!result.project?.id || !result.project.current_creation_id || !result.project.script_origin)
        throw new Error("保存结果尚未确认，请保留当前稿件并重试。");
      if (!alive.current) return;
      draft.discard("稿件已保存。", submitted);
      onSaved(result.project);
    } catch (failure) {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
      else setError(failure instanceof Error ? failure : "保存尚未完成，当前稿件仍保留，请重试。");
    } finally {
      locked.current = false;
      if (alive.current) { setBusy(false); onBusyChange(false); }
    }
  }

  return <section className="panel manual-script-start" aria-labelledby="manual-script-heading">
    <header><div><h3 id="manual-script-heading">已有稿直接开始</h3></div><span>我的稿件</span></header>
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <label htmlFor="manual-script-body">口播正文</label><ScriptEditor id="manual-script-body" label="已有稿正文" rows={12} value={draft.value.body} disabled={busy}
        onChange={value => draft.update(previous => ({ ...previous, body: value }))} placeholder="把已有稿件粘贴到这里，也可以直接从第一句话开始写。" />
      {error && <p className="alert error" role="alert">{error}</p>}
      {draft.status.state === "conflict" || draft.status.state === "error" ? <p className="alert error" role="alert">{draft.status.message} 请先复制需要保留的文字，再重新读取。<button type="button" className="text-button" onClick={draft.reload}>重新读取草稿</button></p> : null}
      {showContinue && <footer><div><p>保存正文后继续；标题和封面在视频完成后处理。</p><small>{draft.status.message}</small></div><button type="submit" className="primary" disabled={blocked || !draft.value.body.trim()}>{busy ? "正在保存稿件…" : "继续"}</button></footer>}
    </form>
  </section>;
}
