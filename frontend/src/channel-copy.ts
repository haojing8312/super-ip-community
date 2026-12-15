export type ChannelCopy = { title: string; description: string; short_title: string; tags?: string[] };
export type ChannelRule = { name: string; revision: string; title_max: number; title_field: boolean; body_max?: number | null; body_length_unit?: string; tag_mode: "inline" | "separate"; tag_min?: number; tag_max?: number | null; tag_text_max?: number; short_title_min?: number; short_title_max?: number; short_title_required?: boolean; short_title_pattern?: string };
export const canonicalChannel = (channel: string) => ({ xhs: "xiaohongshu", wxSph: "wechat_channels" } as Record<string,string>)[channel] || channel;
export function bodyLength(body: string, rule?: Pick<ChannelRule, "body_length_unit">): number {
  return rule?.body_length_unit === "wechat-weighted" ? body.replace(/[^\x00-\xff]/g, "aa").length / 2 : body.length;
}
export function composeTopics(description: string, tags: string[]): string {
  const missing = tags.map(tag => tag.replace(/^[#＃]+/u, "").trim()).filter(Boolean).filter((tag, i, all) => all.indexOf(tag) === i)
    .filter(tag => !new RegExp(`(?:^|\\s)[#＃]${tag.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?=\\s|$)`, "u").test(description));
  return description + (description && missing.length ? "\n\n" : "") + missing.map(tag => "#" + tag).join(" ");
}
export function effectiveChannelCopy(copy: Partial<ChannelCopy> | undefined, base: { title: string; description: string; tags: string[] }): ChannelCopy {
  return { title: copy?.title?.trim() || base.title, description: copy?.description?.trim() || base.description,
    short_title: copy?.short_title || "", tags: copy && Object.hasOwn(copy, "tags") ? copy.tags || [] : base.tags };
}
export function channelIssues(copy: ChannelCopy, rule?: ChannelRule): string[] {
  if (!rule) return [];
  const issues: string[] = [], tags = [...new Set(copy.tags || [])];
  if (rule.title_field && (!copy.title.trim() || copy.title.length > rule.title_max)) issues.push(`标题须为1至${rule.title_max}个字符`);
  if (copy.short_title && rule.short_title_max) {
    if (copy.short_title.length < (rule.short_title_min || 0) || copy.short_title.length > rule.short_title_max) issues.push(`短标题填写时须为${rule.short_title_min}至${rule.short_title_max}个字符，也可留空`);
    if (rule.short_title_pattern && !new RegExp(rule.short_title_pattern, "u").test(copy.short_title)) issues.push("短标题包含官方不支持的字符，请调整符号或留空");
  }
  if (tags.some(tag => !tag.trim() || tag !== tag.trim() || /[#＃\r\n\t]/u.test(tag))) issues.push("标签须为不带话题标记的独立文字");
  if (rule.tag_mode === "inline" && tags.some(tag => /\s/u.test(tag))) issues.push("此渠道话题内不能含空格，请单独调整话题文字");
  if (rule.tag_max != null && tags.length > rule.tag_max) issues.push(`标签最多${rule.tag_max}个`);
  if (rule.tag_text_max && tags.map(tag=>"#"+tag).join(" ").length>rule.tag_text_max) issues.push(`标签文字合计最多${rule.tag_text_max}个字符`);
  if (tags.length < (rule.tag_min || 0)) issues.push("请至少填写一个投稿标签");
  const body = rule.tag_mode === "inline" ? composeTopics(copy.description, tags) : copy.description;
  if (rule.body_max != null && bodyLength(body, rule) > rule.body_max) issues.push(`简介和附带话题合计最多${rule.body_max}个字符`);
  return issues;
}
export function mergeGeneratedCopies(current: Record<string, ChannelCopy>, generated: Record<string, ChannelCopy>, replace: string[] = []): Record<string, ChannelCopy> {
  const next = { ...current };
  for (const [channel, copy] of Object.entries(generated)) if (!Object.hasOwn(next, channel) || replace.includes(channel)) next[channel] = copy;
  return next;
}
