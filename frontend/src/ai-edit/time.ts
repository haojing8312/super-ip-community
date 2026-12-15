import type { KeptInterval, TimeRange } from "./types";

export function formatTime(seconds: number, fraction = false): string {
  const safe = Math.max(0, Number.isFinite(seconds) ? seconds : 0);
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor(safe % 3600 / 60);
  const wholeSeconds = Math.floor(safe % 60);
  const centiseconds = Math.min(99, Math.floor((safe % 1) * 100 + 0.00001));
  const prefix = hours ? `${hours.toString().padStart(2, "0")}:` : "";
  return `${prefix}${minutes.toString().padStart(2, "0")}:${wholeSeconds.toString().padStart(2, "0")}${fraction ? `.${centiseconds.toString().padStart(2, "0")}` : ""}`;
}

function readTime(value: string): number | null {
  const parts = value.split(":").map(Number);
  if (parts.length !== 2 && parts.length !== 3) return null;
  if (parts.some(part => !Number.isFinite(part) || part < 0) || parts.at(-1)! >= 60 || parts.length === 3 && parts[1] >= 60) return null;
  return parts.length === 3 ? parts[0] * 3600 + parts[1] * 60 + parts[2] : parts[0] * 60 + parts[1];
}

export function parseCutInstruction(value: string, duration: number): { range: TimeRange | null; message: string } {
  const instruction = value.trim();
  if (!instruction) return { range: null, message: "输入想剪除的时间，例如：删除 00:12 到 00:18。" };
  if (!/(删除|剪掉|剪除|去掉|移除)/.test(instruction)) return { range: null, message: "当前仅支持明确的删除指令，请写出原片起止时间。" };
  const matches = [...instruction.matchAll(/(?<!\d)(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d{1,3})?(?!\d)/g)].map(match => match[0]);
  if (matches.length !== 2) return { range: null, message: "请只给出一段明确的起止时间，例如：剪掉 00:12 到 00:18。" };
  const start = readTime(matches[0]);
  const end = readTime(matches[1]);
  if (start === null || end === null || end <= start || end > duration + 0.001) return { range: null, message: "时间范围无效或超出原片，请检查起点和终点。" };
  return { range: { start, end }, message: `将剪除原片 ${formatTime(start)}–${formatTime(end)}，预计缩短 ${formatTime(end - start)}。先核对预览，再明确应用。` };
}

export function removedIntervals(kept: KeptInterval[], duration: number): TimeRange[] {
  if (!duration) return [];
  const sorted = [...kept].sort((a, b) => a.source_start - b.source_start);
  const removed: TimeRange[] = [];
  let cursor = 0;
  for (const interval of sorted) {
    if (interval.source_start > cursor + 0.005) removed.push({ start: cursor, end: interval.source_start });
    cursor = Math.max(cursor, interval.source_end);
  }
  if (cursor < duration - 0.005) removed.push({ start: cursor, end: duration });
  return removed;
}

export function alreadyRemoved(range: TimeRange, kept: KeptInterval[]): boolean {
  return !kept.some(interval => interval.source_start < range.end - 0.005 && interval.source_end > range.start + 0.005);
}
