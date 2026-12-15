export const defaultEditInstruction = "使用 video-talkcraft 将当前口播制作成适合对外展示的成片。保留原声、事实和完整表达，根据内容自主设计分镜、人物布局、素材、动效、转场和配乐，预览并修正明显问题后交付，由用户最终审片。";
export const legacyEditInstruction = "保留原片观点和人物，剪掉明显长停顿，自动编排清晰字幕、章节标题与少量关键词强调，按内容选择本机已有配乐并压低音量。保持原片比例和原声，完成后保存成片。";

export function resolveEditInstruction(value: unknown): string {
  const text = typeof value === "string" ? value.trim() : "";
  return !text || text === legacyEditInstruction ? defaultEditInstruction : text;
}
