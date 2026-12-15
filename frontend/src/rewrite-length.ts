/** One length choice shared by workflow preparation and automatic submission. */
export type RewriteLength = { lengthMode?: "source" | "custom"; lengthUnit?: "words" | "seconds"; words?: string; seconds: string };
export function rewriteLengthIssue(value: RewriteLength): string {
  if (value.lengthMode !== "custom") return "";
  const words = value.lengthUnit === "words";
  const number = Number(words ? value.words : value.seconds);
  return words
    ? Number.isSafeInteger(number) && number > 0 ? "" : "目标字数请填写正整数。"
    : Number.isInteger(number) && number >= 15 && number <= 600 ? "" : "目标时长请填写15至600之间的整数秒。";
}
export function rewriteLengthDirection(value: RewriteLength) {
  if (value.lengthMode !== "custom") return { length_mode: "source" as const };
  return { length_mode: "custom" as const, ...(value.lengthUnit === "words" ? { target_words: Number(value.words) } : { target_seconds: Number(value.seconds) }) };
}
export function rewriteLengthWords(value: RewriteLength): number | undefined {
  if (value.lengthMode !== "custom" || rewriteLengthIssue(value)) return undefined;
  return value.lengthUnit === "words" ? Number(value.words) : Number(value.seconds) * 4;
}
export function rewriteLengthLabel(value: RewriteLength): string {
  return value.lengthMode === "custom" ? value.lengthUnit === "words" ? `约 ${value.words || "—"} 字` : `约 ${value.seconds || "—"} 秒` : "跟随原视频";
}
export function rewriteSectionProgress(sections?: { state: string }[]): string {
  if (!sections || sections.length < 2) return "";
  const done = sections.filter(section => section.state === "completed").length;
  return done === sections.length ? `已完成 ${done}/${sections.length} 部分` : `正在处理第 ${done + 1}/${sections.length} 部分`;
}
