type Props = {
  value: string;
  defaultPrompt: string;
  disabled: boolean;
  onChange: (value: string) => void;
};

export default function WalkingPromptEditor({ value, defaultPrompt, disabled, onChange }: Props) {
  return <section className="replica-panel">
    <h2>走动与镜头提示词</h2>
    <label>提示词<textarea aria-label="走动与镜头提示词" rows={4} value={value} disabled={disabled}
      placeholder={defaultPrompt || "正在读取默认内容…"} onChange={event => onChange(event.target.value)} /></label>
    <button type="button" className="text-button" disabled={disabled || !defaultPrompt}
      onClick={() => onChange(defaultPrompt)}>{value.trim() ? "恢复默认提示词" : "填入默认提示词"}</button>
    <p className="replica-muted">留空使用框内的默认内容；说话内容由所选配音决定。</p>
  </section>;
}
