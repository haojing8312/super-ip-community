import { useEffect, useState } from "react";
import { api } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";

type Connection = { service: string; revision: string | null };
const services: Record<string, [string, string]> = {
  runninghub: ["RunningHub", "参考音色配音、照片数字人和媒体生成"],
  aihotbear: ["火爆熊", "声音克隆、普通配音及数字人驱动"],
  volcengine: ["火山语音", "录音转写与字幕打轴需分别开通服务"],
  mixtoken: ["MixToken", "口播形象图片，仅在选用此服务时填写"],
};
const path = "/community/connections";

export default function CommunityKeys() {
  const [rows, setRows] = useState<Connection[]>([]);
  const [draft, setDraft] = useState<Record<string,string>>({});
  const [busy, setBusy] = useState("");
  const [message,setMessage] = useState("");
  const confirm = useConfirmDialog(true);
  useEffect(() => {
    const controller = new AbortController();
    api<Connection[]>(path, {signal: controller.signal}).then(setRows).catch(() => {
      if (!controller.signal.aborted) setMessage("暂时无法读取本机配置，请重新打开此页。");
    });
    return () => controller.abort();
  }, []);
  async function change({service, revision}: Connection, remove = false) {
    if (busy) return;
    const name = services[service][0];
    if (revision && !await confirm({title: (remove ? "移除 " : "更换 ") + name + " 密钥？",
        message: "原来正在处理的任务不能自动切换到其他账户。请先核对已有任务。",
        cancelLabel: "保留原配置", confirmLabel: remove ? "移除" : "更换", tone: "danger"})) return;
    setBusy(service);
    try {
      const next = await api<Connection[]>(path + "/" + service + (remove ? "?revision=" + revision : ""), {
        method: remove ? "DELETE" : "PUT", headers: {"X-Community-Settings": "1"},
        body: remove ? undefined : JSON.stringify({revision, key: draft[service].trim()}),
      });
      setRows(next);
      setDraft(old => ({...old,[service]:""}));
      setMessage(name + (remove ? " 密钥已移除。" : " 密钥已加密保存，尚未验证服务权限。"));
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "操作失败，请重试。");
    } finally { setBusy(""); }
  }
  return <>
    <p role="status" style={{minHeight:24}}>{message || "保存仅检查格式，不会发起生成。AI 写稿与剪辑工具在「AI 与视频工具」中选择。"}</p>
    <div className="integration-list">
      {rows.map(row => {
        const {service,revision} = row;
        const [name, purpose] = services[service];
        const id = "community-" + service;
        return <article key={id} className="integration-card">
          <header className="integration-summary"><div className="integration-identity">
            <span className="provider-mark" aria-hidden="true">{name[0]}</span>
            <div><div className="integration-title"><h2>{name}</h2>
              <span className="integration-status"><i/>{revision ? "已保存" : "未配置"}</span></div>
              <p>{purpose}</p></div></div></header>
          <footer className="integration-footer">
            <div className="settings-field key-field" style={{flex:1}}>
              <input aria-label={name + " API Key"} type="password" autoComplete="new-password"
                spellCheck={false} maxLength={4096} disabled={!!busy} value={draft[service] || ""}
                placeholder={revision ? "输入新 API Key 可替换原密钥" : "填写 " + name + " API Key"}
                onChange={e=>setDraft({...draft,[service]:e.target.value})}/>
            </div>
            <div className="integration-actions">
              {revision && <button className="settings-action danger" disabled={!!busy} onClick={()=>change(row,true)}>移除</button>}
              <button className="settings-action primary" disabled={!!busy || !draft[service]?.trim()} onClick={()=>change(row)}>{busy === service ? "处理中…" : "保存"}</button>
            </div>
          </footer>
        </article>;
      })}
    </div>
  </>;
}
