/** Display only: never round the numbers used for template admission. */
export function templateTimeLabel(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "时长未知";
  const rounded = Number(seconds.toFixed(2));
  const minutes = Math.floor(rounded / 60);
  const remainder = Number((rounded % 60).toFixed(2));
  if (!minutes) return `${remainder} 秒`;
  return remainder ? `${minutes} 分 ${remainder} 秒` : `${minutes} 分钟`;
}

/** Missing duration bounds are unknown, never a literal null in customer copy. */
export function templateDurationLabel(item: {min_seconds?: number | null; max_seconds?: number | null}): string {
  const valid = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value) && value > 0;
  const min = valid(item.min_seconds) ? item.min_seconds : null;
  const max = valid(item.max_seconds) ? item.max_seconds : null;
  if (min !== null && max !== null) return min === max ? templateTimeLabel(min) : `至少 ${templateTimeLabel(min)}，最长 ${templateTimeLabel(max)}`;
  if (min !== null) return `${templateTimeLabel(min)}起`;
  if (max !== null) return `最长 ${templateTimeLabel(max)}`;
  return "";
}

/** Normalize the catalog's fixed-picture timing without rewriting other notes. */
export function templateSampleNote(note: string): string {
  return note.replace(/固定画面\s+(\d+(?:\.\d+)?)\s*秒/g, (_, seconds: string) => `固定画面 ${templateTimeLabel(Number(seconds))}`);
}

/** Only unsent drafts follow a newer version of the same platform template. */
export function latestTemplateSelections(ids: string[], catalog: {id: string}[]): string[] {
  return ids.map(id => {
    if (!id.startsWith("tpl.") || catalog.some(item => item.id === id)) return id;
    const base = id.slice(0, id.lastIndexOf("."));
    const matches = catalog.filter(item => item.id.slice(0, item.id.lastIndexOf(".")) === base);
    return matches.length === 1 ? matches[0].id : id;
  });
}
