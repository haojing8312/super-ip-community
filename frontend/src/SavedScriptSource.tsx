import { useEffect, useRef, useState } from "react";
import { api, type CreationListItem, type VideoCopyProject } from "./api";
import type { ManualScriptState } from "./ManualScriptStart";
import { isAuthenticationError } from "./feedback-policy";

export async function listApprovedScripts(signal?: AbortSignal) {
  const result = await api<{ items: CreationListItem[] }>("/creations", { signal });
  return result.items.filter(item => item.format === "script" && item.status === "approved" && item.current_revision !== null);
}

export function SavedScriptSelect({ items, value, onSelect }: {
  items: CreationListItem[]; value: string; onSelect: (item?: CreationListItem) => void;
}) {
  const [query, setQuery] = useState("");
  return <>
    <label>搜索已保存稿件<input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="按标题搜索" /></label>
    <label>选择稿件<select required value={value} onChange={event => onSelect(items.find(item => item.id === event.target.value))}>
      <option value="">{items.length ? "请选择稿件" : "暂无已确认的口播稿"}</option>
      {items.filter(item => item.id === value || item.title.includes(query.trim())).map(item =>
        <option key={item.id} value={item.id}>{item.title}</option>)}
    </select></label>
  </>;
}

export default function SavedScriptSource({ onOpen, onState, onAuthError, onBusyChange }: {
  onOpen: (id: string) => void; onState: (state: ManualScriptState) => void;
  onAuthError: (error: unknown) => void; onBusyChange: (busy: boolean) => void;
}) {
  const [items, setItems] = useState<CreationListItem[]>([]);
  const [selected, select] = useState<CreationListItem>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const alive = useRef(false), opening = useRef(false);
  function fail(reason: unknown) {
    if (isAuthenticationError(reason)) onAuthError(reason);
    else setError(reason instanceof Error ? reason.message : "读取稿件失败，请重新读取。");
  }
  useEffect(() => {
    alive.current = true;
    const controller = new AbortController();
    listApprovedScripts(controller.signal).then(rows => {
      if (!controller.signal.aborted) setItems(rows);
    }).catch(reason => { if (!controller.signal.aborted) fail(reason); });
    return () => { alive.current = false; controller.abort(); onBusyChange(false); };
  }, [reload]);
  async function open() {
    if (!alive.current || !selected || opening.current) return;
    opening.current = true; setBusy(true); onBusyChange(true); setError("");
    try {
      const result = await api<{ project: VideoCopyProject }>("/video-copy/manual-projects", {
        method: "POST", body: JSON.stringify({ request_id: `creation-to-video:${selected.id}:${selected.version}`,
          existing_creation_id: selected.id, expected_version: selected.version }),
      });
      if (alive.current) onOpen(result.project.id);
    } catch (reason) { if (alive.current) fail(reason); }
    finally { opening.current = false; if (alive.current) { setBusy(false); onBusyChange(false); } }
  }
  const latest = useRef(open); latest.current = open;
  useEffect(() => {
    onState({ busy, summary: selected?.title || "", canNext: Boolean(selected && !busy),
      next: () => void latest.current(), statusText: busy ? "正在打开稿件" : selected ? "已选稿件" : "请选择稿件" });
  }, [selected, busy, onState]);
  return <fieldset disabled={busy} className="article-manual article-source">
    <SavedScriptSelect items={items} value={selected?.id || ""} onSelect={select} />
    {error && <div role="alert">{error} <button type="button" onClick={() => {
      select(undefined); setItems([]); setError(""); setReload(value => value + 1);
    }}>重新读取</button></div>}
    <div><button type="button" disabled={!selected} onClick={() => void open()}>使用这份稿件</button></div>
  </fieldset>;
}
