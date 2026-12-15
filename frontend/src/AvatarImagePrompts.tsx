import { useFeedbackNotice } from "./Notifications";
import { useRef, useState } from "react";
import "./avatar-image-prompts.css";
import { avatarScenes as scenes, avatarScenePrompt } from "./avatar-scene-prompts";
import AvatarSceneGeneration, { type AvatarSceneGenerationProps } from "./AvatarSceneGeneration";

export type AvatarImagePromptsProps = AvatarSceneGenerationProps & { mode?: "prompts" | "generate" };

/** Usage: <AvatarImagePrompts mode="generate" active={active} onAssetsChanged={refresh} /> */
export default function AvatarImagePrompts({ mode = "prompts", ...props }: AvatarImagePromptsProps) {
  return mode === "generate" ? <AvatarSceneGeneration {...props} /> : <PromptReference />;
}

function PromptReference() {
  const [sceneId, setSceneId] = useState<string>("study");
  const [ratio, setRatio] = useState("portrait");
  const [message, setMessage] = useFeedbackNotice(true);
  const [copying, setCopying] = useState(false);
  const text = useRef<HTMLTextAreaElement>(null);
  const prompt = avatarScenePrompt(sceneId, ratio === "portrait" ? "9:16" : "16:9");
  async function copy() {
    setCopying(true); setMessage("");
    try { await navigator.clipboard.writeText(prompt); setMessage("已复制，请连同参考人物图一起发送。"); }
    catch { text.current?.focus(); text.current?.select(); setMessage.failure("未能自动复制，已选中提示词，请手动复制。"); }
    finally { setCopying(false); }
  }
  return <details className="avatar-image-prompts">
    <summary>生图提示词</summary>
    <div className="avatar-image-prompts-body">
      <p>复制后，在 Codex 或豆包中附上参考人物图生成；保存满意的图片，再通过“上传人物照片”或“添加形象”使用。</p>
      <div className="avatar-image-prompts-fields">
        <label>场景<select aria-label="场景" value={sceneId} onChange={event => { setSceneId(event.target.value); setMessage(""); }} disabled={copying}>{scenes.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
        <label>画幅<select aria-label="画幅" value={ratio} onChange={event => { setRatio(event.target.value); setMessage(""); }} disabled={copying}><option value="portrait">竖版 9:16</option><option value="landscape">横版 16:9</option></select></label>
      </div>
      <textarea ref={text} aria-label="人物生图提示词" readOnly value={prompt} rows={8} />
      <div className="avatar-image-prompts-actions"><button type="button" disabled={copying} onClick={() => void copy()}>{copying ? "正在复制…" : "复制提示词"}</button><span role="status">{message}</span></div>
    </div>
  </details>;
}
