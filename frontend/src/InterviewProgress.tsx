import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, CreatorInterview, IpFields, IpProfileResponse, IpWorking } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";

const prompt = "请使用 superip-ip-positioning-interview Skill，读取工作台中我的 IP 草稿，继续完善 IP 定位。";
const labels: [keyof IpFields, string][] = [
  ["display_name", "你的称呼"], ["business", "业务与产品"],
  ["background", "经历与优势"], ["goals", "希望达成的目标"],
  ["audience", "客户与受众"], ["positioning", "一句话定位"],
  ["evidence", "资料与事实依据"], ["boundaries", "不做什么"],
  ["voice", "表达偏好（可选）"], ["columns", "已有栏目（可选）"],
  ["open_questions", "待明确内容（不要求填满）"],
];
const emptyFields = () => Object.fromEntries(labels.map(([key]) => [key, ""])) as IpFields;
const listLabels = { facts: "你提供的事实", suggestions: "AI 建议，待你确认", unknowns: "尚不明确的信息" };
type Notes = Record<keyof typeof listLabels, string>;
const notesOf = (value: IpWorking): Notes => ({ facts: value.facts.join("\n"), suggestions: value.suggestions.join("\n"), unknowns: value.unknowns.join("\n") });

export default function InterviewProgress({ active = true, onAuthError, profileVersion, onConfirmed, onStartAgent }: {
  active?: boolean;
  onAuthError: (error: unknown) => void;
  profileVersion: number;
  onConfirmed?: () => void;
  onStartAgent?: () => void;
}) {
  const confirmDialog = useConfirmDialog(active);
  const [working, setWorking] = useState<IpWorking | null>(null);
  const [editProfileVersion, setEditProfileVersion] = useState<number | null>(null);
  const [fields, setFields] = useState<IpFields>(emptyFields);
  const [notes, setNotes] = useState<Notes>({ facts: "", suggestions: "", unknowns: "" });
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [editing, setEditing] = useState(false);
  const [guide, setGuide] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [conflict, setConflict] = useState(false);
  const alive = useRef(false);
  const sequence = useRef(0);
  const paused = useRef(false);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const confirmationEpoch = useRef(new AbortController());
  useEffect(() => {
    const controller = new AbortController();
    confirmationEpoch.current = controller;
    return () => controller.abort();
  }, [active, profileVersion, working?.version, working?.is_stale]);
  paused.current = dirty || editing || busy;
  const apply = useCallback((value: IpWorking | null) => {
    setWorking(value);
    setEditProfileVersion(value?.base_version ?? null);
    setFields(value?.fields ?? emptyFields());
    setNotes(value ? notesOf(value) : { facts: "", suggestions: "", unknowns: "" });
    setDirty(false);
    setConflict(false);
  }, []);
  const fail = useCallback((failure: unknown) => {
    if (!alive.current) return;
    if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
    else if (failure instanceof ApiError && failure.status === 409) {
      setConflict(true);
      setError("草稿已被更新，你输入的内容仍保留在这里。请复制需要保留的修改，再读取最新草稿后调整；不会覆盖其他更新。");
    } else setError(failure instanceof Error ? failure : "操作未完成，请重试。");
  }, [onAuthError]);
  const load = useCallback(async (silent = false) => {
    if (paused.current) return;
    const id = ++sequence.current;
    if (!silent) setLoading(true);
    try {
      const result = await api<{ working: IpWorking | null }>("/ip/working");
      if (!alive.current || id !== sequence.current || paused.current) return;
      apply(result.working);
      setError("");
    } catch (failure) { if (id === sequence.current) fail(failure); }
    finally { if (alive.current && id === sequence.current) setLoading(false); }
  }, [apply, fail]);
  useEffect(() => {
    alive.current = true;
    void load();
    const timer = window.setInterval(() => void load(true), 5000);
    return () => { alive.current = false; sequence.current++; window.clearInterval(timer); };
  }, [load, profileVersion]);
  async function refresh() {
    if (dirty && !await confirmDialog({
      title: "放弃未保存的修改？",
      message: "读取最新草稿后，当前尚未保存的输入会丢失。",
      note: "需要保留的文字请先复制。",
      confirmLabel: "放弃修改",
      cancelLabel: "继续编辑",
      tone: "danger",
      signal: confirmationEpoch.current.signal,
    })) return;
    setEditing(false); setDirty(false); paused.current = false;
    await load();
  }
  function start() {
    if (busy || loading || working?.is_stale) return;
    if (onStartAgent) { onStartAgent(); return; }
    // The Skill reads legacy records before its first save. Do not shadow them
    // by creating an empty working draft just to reveal the instruction.
    setGuide(true);
  }
  async function recoverFromOfficial() {
    if (busy || !working?.is_stale) return;
    const signal = confirmationEpoch.current.signal;
    if (!await confirmDialog({
      title: "用正式档案重建草稿？",
      message: "将以最新正式档案重新建立草稿。",
      details: ["替换当前草稿及其中的事实、建议和未保存的输入。", "正式档案不会改变。"],
      note: "需要保留的文字请先复制。",
      confirmLabel: "替换草稿",
      cancelLabel: "保留当前草稿",
      tone: "danger",
      signal,
    }) || signal.aborted || !alive.current) return;
    setBusy(true); paused.current = true; sequence.current++; setError("");
    try {
      const result = await api<{ working: IpWorking }>("/ip/working/reset", {
        method: "POST", body: JSON.stringify({ expected_version: working.version, from_profile: true }),
      });
      if (!alive.current) return;
      apply(result.working); setEditing(false); setGuide(true);
      setNotice("已用最新正式档案重新建立草稿。现在可以直接编辑，或让 WorkBuddy 继续完善。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function edit() {
    if (busy || loading) return;
    setBusy(true); paused.current = true; sequence.current++; setError("");
    try {
      const current = await api<{ working: IpWorking | null }>("/ip/working");
      if (!alive.current) return;
      if (current.working) {
        // A deliberately reset, empty draft is still authoritative.
        apply(current.working);
      } else {
        const [profileResult, interviewResult] = await Promise.all([
          api<IpProfileResponse>("/ip/profile"),
          api<{ interview: CreatorInterview | null }>("/creator/interview"),
        ]);
        if (!alive.current) return;
        const latestDraft = profileResult.drafts
          .filter(draft => draft.status === "pending" && draft.base_version === (profileResult.profile?.version ?? 0))
          .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
        const baseline = latestDraft?.fields ?? profileResult.profile?.fields;
        const legacy = !baseline && !interviewResult.interview?.is_stale ? interviewResult.interview : null;
        const initialFields = { ...(baseline ?? emptyFields()) };
        if (legacy?.summary && !initialFields.evidence) initialFields.evidence = legacy.summary;
        setWorking(null); setEditProfileVersion(profileResult.profile?.version ?? 0); setFields(initialFields);
        setNotes({ facts: legacy?.facts.join("\n") ?? "", suggestions: legacy?.suggestions.join("\n") ?? "", unknowns: legacy?.unknowns.join("\n") ?? "" });
        setDirty(false); setConflict(false);
      }
      setEditing(true);
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function save() {
    if (busy || conflict || working?.is_stale) return;
    setBusy(true); paused.current = true; sequence.current++; setError("");
    try {
      const result = await api<{ working: IpWorking }>("/ip/working", {
        method: "PUT", body: JSON.stringify({ expected_version: working?.version ?? 0, expected_profile_version: working?.base_version ?? editProfileVersion ?? 0, fields,
          ...Object.fromEntries(Object.entries(notes).map(([key, value]) => [key, value.split("\n").map(line => line.trim()).filter(Boolean)])),
        }),
      });
      if (!alive.current) return;
      apply(result.working); setEditing(false); setNotice("草稿已保存。WorkBuddy 继续访谈时会读取这些信息；正式定位尚未改变。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function reset() {
    if (busy || loading) return;
    const signal = confirmationEpoch.current.signal;
    if (!await confirmDialog({
      title: "清空草稿，重新访谈？",
      message: "将清空当前草稿、事实和建议，包括尚未保存的修改。",
      note: "已确认的正式 IP 档案会保留，直到你确认新的定位。",
      confirmLabel: "清空并重新访谈",
      cancelLabel: "保留当前草稿",
      tone: "danger",
      signal,
    }) || signal.aborted || !alive.current) return;
    setBusy(true); paused.current = true; sequence.current++; setError("");
    try {
      const result = await api<{ working: IpWorking }>("/ip/working/reset", { method: "POST", body: JSON.stringify({ expected_version: working?.version ?? 0 }) });
      if (!alive.current) return;
      apply(result.working); setEditing(false); setGuide(true); setNotice("草稿已清空，可以重新介绍业务。请在 WorkBuddy 新建任务，避免旧聊天影响本次整理。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function confirm() {
    if (!working || dirty || busy || working.is_stale) return;
    const signal = confirmationEpoch.current.signal;
    if (!await confirmDialog({
      title: "确认这份 IP 定位？",
      message: "当前草稿将成为正式 IP 档案，后续寻找对标账号会使用这份定位。",
      confirmLabel: "确认定位",
      cancelLabel: "再看看",
      signal,
    }) || signal.aborted || !alive.current) return;
    setBusy(true); paused.current = true; sequence.current++; setError("");
    try {
      const result = await api<{ working: IpWorking }>("/ip/working/confirm", { method: "POST", body: JSON.stringify({ expected_version: working.version }) });
      if (!alive.current) return;
      apply(result.working); setNotice("IP 定位已确认。下一步寻找并确认对标账号，再进行对标分析和选题。"); onConfirmed?.();
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function copy() {
    try { await navigator.clipboard.writeText(prompt); setNotice("已复制，请在 WorkBuddy 中发送。"); }
    catch { promptRef.current?.closest("details")?.setAttribute("open", ""); promptRef.current?.focus(); promptRef.current?.select(); setNotice("请在指令框按 Ctrl+C 复制。"); }
  }
  return <section className="panel ip-guide interview-progress">
    <div className="discovery-heading interview-header"><div>
      <h2>{working?.confirmed ? "继续完善定位" : working ? "待确认的定位草稿" : "建立 IP 定位"}</h2>
      <p className="muted">{working?.confirmed ? "继续访谈或编辑草稿，重新确认后才会更新正式档案。" : "先介绍业务与客户，再检查 AI 整理的草稿并确认。"}</p>
    </div><button className="text-button" disabled={busy || loading} onClick={() => void refresh()}>{loading ? "正在读取…" : "读取最新草稿"}</button></div>
    {error && <div className="alert error" role="alert">{error}</div>}
    {notice && <div className="alert notice" role="status">{notice}</div>}
    {working?.is_stale && <div className="alert notice"><p>正式档案已更新，当前草稿基于旧定位，暂时不能保存或确认。可以先复制要保留的内容，再以最新正式档案重新完善；也可以重新访谈，从空白草稿开始。</p><button className="secondary" disabled={busy || loading} onClick={() => void recoverFromOfficial()}>以最新正式档案重新完善</button></div>}
    {!editing && <div className="ip-actions interview-actions interview-toolbar">
      <button className="primary" disabled={busy || loading || working?.is_stale} onClick={start}>{working ? "继续访谈" : "建立我的 IP"}</button>
      <button className="secondary" disabled={busy || loading} onClick={() => void edit()}>编辑草稿</button>
      {working && !working.confirmed && <button className="secondary" disabled={busy || loading || conflict || working.is_stale || !working.fields.display_name.trim() || !working.fields.positioning.trim()} onClick={() => void confirm()}>确认定位</button>}
      {working && <details className="interview-more"><summary>更多操作</summary><button className="text-button" disabled={busy || loading} onClick={() => void reset()}>重新访谈</button></details>}
    </div>}
    {working && !working.confirmed && (!working.fields.display_name.trim() || !working.fields.positioning.trim()) && <p className="footnote">明确称呼和一句话定位后即可确认；其他未知信息可以保留为空。</p>}
    {guide && !editing && !working?.is_stale && <div className="interview-instructions"><h3>在 WorkBuddy 中继续</h3><p className="muted">复制指令，在已连接工作台的 WorkBuddy 中发送。</p><div className="ip-actions"><button className="primary" onClick={() => void copy()}>复制访谈指令</button><button className="text-button" onClick={() => setGuide(false)}>收起</button></div><details className="ip-instruction-details"><summary>查看完整指令</summary><textarea ref={promptRef} className="ip-prompt" aria-label="访谈指令" value={prompt} readOnly rows={2}/></details></div>}
    <div className="interview-body">
      {!working && !loading && !editing && <p className="interview-welcome muted">从你做什么、服务谁、客户常问什么开始。暂时不清楚的内容可以留空。</p>}
      {working && !editing && <details className="interview-draft-preview" open={!working.confirmed || undefined}>
        <summary>{working.confirmed ? "查看上次确认的草稿" : "查看草稿内容"}</summary>
        <p><span className="status-tag">{working.confirmed ? "已确认定位，可继续完善" : "完善中，尚未确认定位"}</span></p>
        <dl className="ip-field-list">{labels.filter(([key]) => working.fields[key]?.trim()).map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{working.fields[key]}</dd></div>)}</dl>
        {!labels.some(([key]) => working.fields[key]?.trim()) && <p className="muted">还没有业务信息。开始访谈，或直接编辑草稿。</p>}
        <details className="interview-records"><summary>访谈依据与待确认事项</summary><div className="interview-facts">{(Object.keys(listLabels) as (keyof Notes)[]).map(key => <div key={key}><h4>{listLabels[key]}</h4>{working[key].length ? <ul>{working[key].map((value, index) => <li key={index}>{value}</li>)}</ul> : <p className="muted">尚未记录</p>}</div>)}</div></details>
      </details>}
      {editing && <form onSubmit={event => { event.preventDefault(); void save(); }}><fieldset className="ip-fieldset" disabled={busy}>
        <p className="muted">不知道的内容可以留空。这里保存的是草稿，确认定位后才供后续流程使用。</p>
        <div className="ip-actions interview-editor-toolbar"><button className="primary" disabled={conflict || working?.is_stale}>{busy ? "正在保存…" : "保存草稿"}</button><button type="button" className="secondary" onClick={async () => {
          if (dirty && !await confirmDialog({
            title: "放弃未保存的修改？",
            message: "关闭编辑后，尚未保存的草稿修改会丢失。",
            confirmLabel: "放弃修改",
            cancelLabel: "继续编辑",
            tone: "danger",
            signal: confirmationEpoch.current.signal,
          })) return;
          apply(working); setEditing(false); setError("");
        }}>取消编辑</button></div>
        <div className="ip-form-grid">{labels.map(([key, label]) => <div key={key} className={["business", "background", "evidence", "positioning"].includes(key) ? "ip-wide" : ""}><label htmlFor={`working-${key}`}>{label}</label><textarea id={`working-${key}`} rows={key === "display_name" ? 1 : key === "business" ? 5 : 3} value={fields[key]} onChange={event => { paused.current = true; setDirty(true); setFields({ ...fields, [key]: event.target.value }); }} /></div>)}</div>
        {(Object.keys(listLabels) as (keyof Notes)[]).map(key => <div key={key}><label htmlFor={`working-${key}`}>{listLabels[key]}（每行一条）</label><textarea id={`working-${key}`} rows={3} value={notes[key]} onChange={event => { paused.current = true; setDirty(true); setNotes({ ...notes, [key]: event.target.value }); }} /></div>)}
      </fieldset></form>}
    </div>
  </section>;
}
