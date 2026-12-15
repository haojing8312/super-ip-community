import { useEffect, useState } from "react";
import { api } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";

type Connection = { service: string; revision: string | null };
const services: Record<string, [string, string]> = {
  workbuddy: ["超级 IP API", "声音克隆、普通配音、视频口型合成。使用此服务时无需另配 RunningHub。"],
  runninghub: ["RunningHub", "参考音色配音、照片数字人和媒体生成"],
  aihotbear: ["火爆熊直连（可选）", "仅适用于已有厂商密钥的用户。配置超级 IP API 后优先使用资源站。"],
  volcengine: ["火山语音", "录音转写与字幕打轴需分别开通服务"],
  mixtoken: ["MixToken", "口播形象图片，仅在选用此服务时填写"],
};
const applyUrl = "https://workbuddy.taoofagi.com/api-keys/";
const path = "/community/connections";

export default function CommunityKeys() {
  const [rows, setRows] = useState<Connection[]>([]);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const confirm = useConfirmDialog(true);
  useEffect(() => {
    const controller = new AbortController();
    api<Connection[]>(path, { signal: controller.signal })
      .then(setRows)
      .catch(() => {
        if (!controller.signal.aborted) setMessage("暂时无法读取本机配置，请重新打开此页。");
      });
    return () => controller.abort();
  }, []);
  async function openApplication() {
    try {
      const bridge = (
        window as unknown as { pywebview?: { api?: { open_community_api_keys?: () => Promise<boolean> } } }
      ).pywebview?.api;
      if (bridge?.open_community_api_keys) {
        if (await bridge.open_community_api_keys()) return;
      } else {
        window.open(applyUrl, "_blank", "noopener,noreferrer");
        return;
      }
    } catch {
      /* Keep the fixed link available for manual opening. */
    }
    setMessage("请在浏览器打开 " + applyUrl);
  }
  async function verify(revision: string) {
    if (busy) return;
    setBusy("workbuddy");
    setMessage("正在检查密钥和可用服务，不会发起生成…");
    try {
      const { operations } = await api<{ operations: string[] }>(
        path + "/workbuddy/test?revision=" + encodeURIComponent(revision),
        { method: "POST", headers: { "X-Community-Settings": "1" } },
      );
      const names: Record<string, string> = {
        tts: "普通配音",
        lip_sync: "视频口型合成",
        voice_clone: "声音克隆",
      };
      setMessage(
        operations.length
          ? "连接成功，可用服务有" + operations.map((x) => names[x]).join("、") + "。"
          : "密钥有效，当前没有开通的媒体服务。",
      );
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "暂时无法检测，请稍后重试。");
    } finally {
      setBusy("");
    }
  }
  async function change({ service, revision }: Connection, remove = false) {
    if (busy) return;
    const name = services[service][0];
    if (
      !remove &&
      service === "workbuddy" &&
      !revision &&
      !(await confirm({
        title: "使用超级 IP API？",
        message:
          "保存后，声音克隆、普通配音和视频口型合成将优先使用此密钥。准备报价时会上传所需素材，确认生成后使用资源站积分。一键成片及已授权的自动任务会按步骤报价连续执行。",
        note: "连接失败不会改用其他密钥扣费。保存本身不产生调用。",
        confirmLabel: "确认保存",
        cancelLabel: "返回",
      }))
    )
      return;
    if (
      revision &&
      !(await confirm({
        title: (remove ? "移除 " : "更换 ") + name + " 密钥？",
        message: "原来正在处理的任务不能自动切换到其他账户。请先核对已有任务。",
        cancelLabel: "保留原配置",
        confirmLabel: remove ? "移除" : "更换",
        tone: "danger",
      }))
    )
      return;
    setBusy(service);
    try {
      const next = await api<Connection[]>(path + "/" + service + (remove ? "?revision=" + revision : ""), {
        method: remove ? "DELETE" : "PUT",
        headers: { "X-Community-Settings": "1" },
        body: remove ? undefined : JSON.stringify({ revision, key: draft[service].trim() }),
      });
      setRows(next);
      setDraft((old) => ({ ...old, [service]: "" }));
      setMessage(name + (remove ? " 密钥已移除。" : " 密钥已加密保存，尚未验证服务权限。"));
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "操作失败，请重试。");
    } finally {
      setBusy("");
    }
  }
  return (
    <>
      <p role="status" style={{ minHeight: 24 }}>
        {message || "保存仅检查格式，不会发起生成。AI 写稿与剪辑工具在「AI 与视频工具」中选择。"}
      </p>
      <div className="integration-list">
        {[...rows]
          .sort((a, b) => Number(b.service === "workbuddy") - Number(a.service === "workbuddy"))
          .map((row) => {
            const { service, revision } = row;
            const [name, purpose] = services[service];
            const id = "community-" + service;
            return (
              <article key={id} className="integration-card">
                <header className="integration-summary">
                  <div className="integration-identity">
                    <span className="provider-mark" aria-hidden="true">
                      {service === "workbuddy" ? "IP" : name[0]}
                    </span>
                    <div>
                      <div className="integration-title">
                        <h2>{name}</h2>
                        <span className="integration-status">
                          <i />
                          {revision ? "已保存" : "未配置"}
                        </span>
                      </div>
                      <p>{purpose}</p>
                    </div>
                  </div>
                </header>
                {service === "workbuddy" && (
                  <div
                    className="community-keys-hint"
                    style={{
                      display: "flex",
                      alignItems: "center",
                      flexWrap: "wrap",
                      gap: 12,
                      padding: "12px 24px",
                    }}
                  >
                    <button type="button" className="text-button" onClick={openApplication}>
                      WorkBuddy 资源站申请 Key ↗
                    </button>
                    <span style={{ color: "var(--muted)", fontSize: 13, flex: "1 1 220px" }}>
                      复制后粘贴到下方。生成会消耗资源站积分，价格和充值请在站内查看。
                    </span>
                  </div>
                )}
                <footer className="integration-footer">
                  <div className="settings-field key-field" style={{ flex: 1 }}>
                    <input
                      aria-label={service === "workbuddy" ? "超级 IP API Key" : name + " API Key"}
                      type="password"
                      autoComplete="new-password"
                      spellCheck={false}
                      maxLength={4096}
                      disabled={!!busy}
                      value={draft[service] || ""}
                      placeholder={
                        revision
                          ? "输入新 API Key 可替换原密钥"
                          : service === "workbuddy"
                            ? "粘贴以 wb_ 开头的密钥"
                            : "填写 " + name + " API Key"
                      }
                      onChange={(e) => setDraft({ ...draft, [service]: e.target.value })}
                    />
                  </div>
                  <div className="integration-actions">
                    {service === "workbuddy" && revision && (
                      <button className="settings-action" disabled={!!busy} onClick={() => verify(revision)}>
                        测试连接
                      </button>
                    )}
                    {revision && (
                      <button
                        className="settings-action danger"
                        disabled={!!busy}
                        onClick={() => change(row, true)}
                      >
                        移除
                      </button>
                    )}
                    <button
                      className="settings-action primary"
                      disabled={!!busy || !draft[service]?.trim()}
                      onClick={() => change(row)}
                    >
                      {busy === service ? "处理中…" : "保存"}
                    </button>
                  </div>
                </footer>
              </article>
            );
          })}
      </div>
    </>
  );
}
