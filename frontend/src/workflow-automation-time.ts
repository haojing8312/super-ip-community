/** Interpret the saved wall-clock input in its displayed IANA zone. */
export function scheduledInstant(value: string, timezone: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value);
  if (!match) throw new Error("请选择完整的计划提交时间。");
  const [year, month, day, hour, minute] = match.slice(1).map(Number);
  const wall = Date.UTC(year, month - 1, day, hour, minute);
  const format = new Intl.DateTimeFormat("en-CA", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const localAt = (instant: number) => {
    const parts = Object.fromEntries(format.formatToParts(new Date(instant)).map(part => [part.type, part.value]));
    return Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day), Number(parts.hour), Number(parts.minute));
  };
  let instant = wall;
  for (let i = 0; i < 4; i++) { const delta = wall - localAt(instant); if (!delta) break; instant += delta; }
  if (localAt(instant) !== wall) throw new Error("该时区在此时间存在夏令时调整，请选择其他时间。");
  return new Date(instant).toISOString();
}
