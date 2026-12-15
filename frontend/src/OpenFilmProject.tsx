import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { ProductionModal } from "./production/common";

type Render = { id: string; name: string };

export default function OpenFilmProject({ jobId, production, refresh }: { jobId: string; production: boolean; refresh: () => void | Promise<void> }) {
  const [visible, show] = useState(false);
  const [busy, setBusy] = useState(false);
  const [items, setItems] = useState<Render[]>([]);
  const [error, setError] = useState("");
  const [opened, setOpened] = useState(false);
  const [browserUrl, setBrowserUrl] = useState("");
  const base = (production ? "/production/jobs/" : "/ai-edit/effect-jobs/") + encodeURIComponent(jobId) + "/studio";
  const pendingKey = "openfilm-render:" + jobId;
  const [pending, setPending] = useState(() => sessionStorage.getItem(pendingKey) || "");
  const [percent, setPercent] = useState(0);
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  async function exportVersion() {
    setError(""); setBusy(true);
    const id = pending || sessionStorage.getItem(pendingKey + ":request") || crypto.randomUUID().replaceAll("-", "");
    sessionStorage.setItem(pendingKey + ":request", id);
    try {
      await api(base + "/renders/" + id, {method: "POST"});
      sessionStorage.setItem(pendingKey, id); setPending(id);
    } catch (e) { setError(e instanceof Error ? e.message : "导出未能开始"); }
    finally { setBusy(false); }
  }
  useEffect(() => {
    if (!visible) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function update() {
      try {
        const result = await api<{items: Render[]}>(base + "/exports");
        if (live) setItems(result.items);
        if (live && pending) {
          const state = await api<{status: string; export_id?: string; percent?: number}>(base + "/renders/" + pending);
          if (live) setPercent(state.percent ?? 0);
          if (state.status === "done" && state.export_id && live) {
            await api(base + "/exports/" + encodeURIComponent(state.export_id), {method: "POST"});
            if (live) {
              sessionStorage.removeItem(pendingKey); sessionStorage.removeItem(pendingKey + ":request"); setPending("");
              await refreshRef.current(); show(false); return;
            }
          } else if (live && state.status === "failed") {
            sessionStorage.removeItem(pendingKey); sessionStorage.removeItem(pendingKey + ":request"); setPending("");
            setError("本次导出未完成，剪辑草稿已保留。");
          }
        }
      } catch (e) { if (live) setError(e instanceof Error ? e.message : "读取导出记录失败"); }
      if (live) timer = setTimeout(update, 2500);
    }
    void update();
    return () => { live = false; clearTimeout(timer); };
  }, [base, visible, pending, pendingKey]);
  async function open() {
    show(true); setError(""); setBusy(true);
    try {
      const {url} = await api<{url: string}>(base, {method: "POST"});
      if (window.pywebview?.api.open_edit_studio) await window.pywebview.api.open_edit_studio(url);
      else setBrowserUrl(url);
      setOpened(true);
    } catch (e) { setError(e instanceof Error ? e.message : "剪辑工程未能打开"); }
    finally { setBusy(false); }
  }
  async function save(id: string) {
    setBusy(true); setError("");
    try {
      await api(base + "/exports/" + encodeURIComponent(id), {method: "POST"});
      await refresh(); show(false);
    } catch (e) { setError(e instanceof Error ? e.message : "微调版未能保存"); }
    finally { setBusy(false); }
  }
  return <>
    <button type="button" className="pd-secondary" disabled={busy} onClick={() => void open()}>打开剪辑工程</button>
    {visible && <ProductionModal title="剪辑工程" onClose={() => show(false)}>
      {error && <p role="alert" className="ee-error">{error}</p>}
      {busy && <p role="status">正在处理…</p>}
      {opened && <p>调整完成后回到这里导出。原版和微调版都可以在成片列表里选用。</p>}
      {pending && <p role="status">正在导出微调版{percent > 0 ? ` · ${percent}%` : "…"}</p>}
      {opened && <button type="button" className="pd-primary" disabled={busy || !!pending} onClick={() => void exportVersion()}>导出为微调版</button>}
      {items.map(item => <p key={item.id}>{item.name} <button type="button" className="pd-secondary" disabled={busy}
        onClick={() => void save(item.id)}>保存为微调版</button></p>)}
      {browserUrl ? <a className="pd-secondary" href={browserUrl} target="_blank" rel="noopener noreferrer">打开编辑窗口</a>
        : <button type="button" className="pd-secondary" disabled={busy} onClick={() => void open()}>打开编辑窗口</button>}
    </ProductionModal>}
  </>;
}
