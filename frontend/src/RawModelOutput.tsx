export default function RawModelOutput({ text, truncated, collapsed = false }: { text?: string; truncated?: boolean; collapsed?: boolean }) {
  if (!text) return null;
  return <details open={!collapsed} className="panel" aria-label="已保留的模型原始结果">
    <summary>已保留的模型原始结果</summary>
    <p>结果尚未整理成可用格式，可查看、选择并复制文字。它不会自动替换原稿或执行操作。</p>
    {truncated && <p>内容较长，这里展示前 30000 个字符。</p>}
    <textarea aria-label="模型原始结果" readOnly value={text} rows={12} style={{ width: "100%", boxSizing: "border-box" }} />
  </details>;
}
