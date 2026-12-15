import { useEffect, useState } from "react";
import { api } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";

type Connection = { service: string; revision: string | null; direct?: boolean };
const services: Record<string, [string, string]> = {
  workbuddy: ["超级 IP API", "配音、数字人、图片与视频生成、语音转写、字幕打轴。实际可用能力以连接检测为准。"],
  runninghub: ["RunningHub", "参考音色配音、照片数字人和媒体生成"],
  aihotbear: ["火爆熊直连（可选）", "仅适用于已有厂商密钥的用户。直连口型合成还需 RunningHub 上传素材。"],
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
        photo_avatar: "照片数字人",
        speech_transcribe: "录音转写",
        speech_align: "字幕打轴",
        image_edit: "图片编辑",
        image_generate: "图片生成",
        video_generate: "视频生成",
        video_transform: "视频编辑",
        audio_generate: "音频生成",
        audio_transform: "音频编辑",
        media_analyze: "媒体分析",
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
  async function switchRoute(row: Connection) {
    if (!row.revision || busy) return;
    if (
      !(await confirm({
        title: row.direct ? "恢复使用超级 IP API？" : "优先使用第三方密钥？",
        message: row.direct
          ? "后续任务将优先使用资源站积分。"
          : "该服务后续任务按直连账号计费。原任务保留原服务，切换后请重新获取报价。",
        confirmLabel: "确认切换",
        cancelLabel: "保留原设置",
      }))
    )
      return;
    setBusy(row.service);
    try {
      const next = await api<Connection[]>(
        path +
          "/" +
          row.service +
          "/direct?revision=" +
          encodeURIComponent(row.revision) +
          "&enabled=" +
          !row.direct,
        { method: "PUT", headers: { "X-Community-Settings": "1" } },
      );
      setRows(next);
      setMessage("已保存服务选择。请重新打开制作页面刷新模型。");
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "设置未保存。");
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
          "保存后，媒体生成与语音服务默认使用此密钥，已指定直连的服务除外。准备报价时会上传所需素材，确认生成后使用资源站积分。一键成片及已授权的自动任务会按步骤报价连续执行。",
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
  const hasSite = rows.some((x) => x.service === "workbuddy" && !!x.revision);
  const advanced = rows.filter((x) => x.service !== "workbuddy");
  const selected = advanced.filter((x) => x.revision && (!hasSite || x.direct));
  function card(row: Connection) {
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
        {service !== "workbuddy" && revision && hasSite && (
          <div className="key-route">
            <span>{row.direct ? "当前优先直连" : "当前使用超级 IP API"}</span>
            <button type="button" className="text-button" onClick={() => switchRoute(row)} disabled={!!busy}>
              {row.direct ? "改用超级 IP API" : "优先直连"}
            </button>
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
              <button className="settings-action danger" disabled={!!busy} onClick={() => change(row, true)}>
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
  }
  return (
    <div className="unified-keys">
      <div className="integration-list">{rows.filter((x) => x.service === "workbuddy").map(card)}</div>
      <p role="status" className="key-status">
        {message || "保存仅检查格式。写稿和剪辑使用「AI 与视频工具」中选择的 CodeBuddy 或 Codex。"}
      </p>
      <details className="key-advanced">
        <summary>
          高级设置 · 第三方 API Key <span>{selected.length ? selected.length + " 项直连" : "可选"}</span>
        </summary>
        <p>
          没有配置超级 IP API
          时使用已保存的第三方密钥。两者均已保存时，可按服务选择优先直连。发生错误不会自动换服务扣费。
        </p>
        <div className="integration-list">{advanced.map(card)}</div>
      </details>
    </div>
  );
}
