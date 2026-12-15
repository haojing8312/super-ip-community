export type BiliValue = string | number | boolean;
export type BiliOptions = Record<string, BiliValue>;
export type BiliChoice = { value: string | number; label: string; disabled?: boolean; children?: BiliChoice[] };
export type BiliField = { name: string; label: string; required: boolean; value_type: "list" | "tree" | "text" | "number" | "boolean"; min_length?: number; max_length?: number; pattern?: string; choices?: BiliChoice[] };
export const commonBiliFields = ["category", "human_type2", "copyright"];

export function splitBiliTags(value: string): string[] {
  const text = value.trim();
  const parts = /^[#＃]/u.test(text)
    ? text.split(/(?:^|[\s,，]+)[#＃]/u).flatMap(part => part.split(/[,，]+/u))
    : text.split(/[,，\s]+/u);
  return [...new Set(parts.map(part => part.trim()).filter(Boolean))];
}

export function bodyBiliTags(body: string): string[] {
  return [...new Set(body.split(/\r?\n/u).flatMap(line => {
    const match = /(?:^|\s)[#＃]/u.exec(line);
    return match ? splitBiliTags(line.slice(match.index).trim().split(/[。！？!?；;]/u, 1)[0]) : [];
  }))];
}

export function biliOptions(platform: string, accountId: string, option: BiliOptions, body: string): BiliOptions {
  return platform === "bilibili" && accountId.startsWith("browser:") && !Object.hasOwn(option, "tags")
    ? { ...option, tags: bodyBiliTags(body).map(tag => "#" + tag).join(" ") } : option;
}

function choiceEntry(choices: BiliChoice[] | undefined, value: BiliValue | undefined): BiliChoice | undefined {
  for (const choice of choices || []) {
    if (choice.children?.length) { const entry = choiceEntry(choice.children, value); if (entry) return entry; }
    else if (!choice.disabled && value !== undefined && String(choice.value) === String(value)) return choice;
  }
}

export function biliChoice(choices: BiliChoice[] | undefined, value: BiliValue | undefined): string | undefined {
  return choiceEntry(choices, value)?.label;
}

/** Merge only absent, still-valid settings. Explicit manuscript edits always win. */
export function mergeBiliPreferences(option: BiliOptions, saved: BiliOptions, fields: BiliField[]): BiliOptions {
  const next = { ...option };
  for (const name of commonBiliFields) {
    const field = fields.find(field => field.name === name);
    const entry = choiceEntry(field?.choices, saved[name]);
    if (!Object.hasOwn(next, name) && entry) next[name] = entry.value;
  }
  return next;
}

export function biliTagIssue(option: BiliOptions): string {
  const count = splitBiliTags(String(option.tags ?? "")).length;
  if(count===0&&String(option.tags??"").trim())return "投稿标签须填写有效文字，不能只有话题标记。";
  return count > 10 ? `投稿标签共${count}个，最多10个，请展开标签设置删减。` : "";
}
