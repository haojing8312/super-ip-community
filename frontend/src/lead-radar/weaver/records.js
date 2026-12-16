import { capture, period, flight, clamp, colors } from "./stream.js";

export const liveLabels = ["高意向", "中低·待判", "互动·无关"];
const bucket = { 高意向: 0, 中意向: 1, 低意向: 1, 待判断: 1, 普通互动: 2, 无关: 2 };
export const laneOf = (intent) => bucket[intent] ?? 1;
const names = { douyin: "抖音", xhs: "小红书" };
const maxReplay = 26;

// The tag is a visual excerpt of the comment. It never changes the saved verdict.
export function snippet(raw) {
  const content = String(raw || "")
    .replace(/\s+/gu, " ")
    .trim();
  const cue = content.match(
    /报价|价格|费用|收费|多少钱|预约|安装|上门|远程|报名|部署|体验|教程|试用|咨询|购买|合作|套餐|到店|培训|课程|推荐|联系|怎么买|求价|地址|[a-zA-Z]{2,4}/iu,
  );
  const chars = Array.from(content);
  const at = cue ? Array.from(content.slice(0, cue.index)).length : 0;
  const start = clamp(at - 2, 0, Math.max(0, chars.length - 8));
  return {
    text: (start ? "…" : "") + chars.slice(start, start + 8).join("") + (start + 8 < chars.length ? "…" : ""),
    key: cue ? cue[0] : chars.slice(0, 2).join(""),
  };
}

export function channelName(key) {
  return names[key] || "";
}
export function records(input, platform, account) {
  const selected = input.filter(
    (x) =>
      (!platform || platform === x.platform) &&
      (!account || (account === ":local" ? !x.binding : x.binding === account)),
  );
  const all = selected
    .map((item) => ({
      item,
      channel: channelName(item.platform),
      type: laneOf(item.intent),
      created: Date.parse(item.created_at) || 0,
    }))
    .sort((a, b) => a.created - b.created || a.item.id.localeCompare(b.item.id));
  const count = [0, 0, 0];
  for (const e of all) count[e.type]++;
  const moves = all
    .filter((e) => e.item.text?.trim())
    .slice(-maxReplay)
    .map((e, i) => ({
      ...e,
      ...snippet(e.item.text),
      row: i,
      i,
      start: period * i,
      launch: period * i + capture,
      land: period * i + capture + flight,
    }));
  const end = Math.ceil((moves.at(-1)?.land || 0) + 0.45);
  return { all, count, rows: moves, moves, labels: liveLabels, duration: end };
}
// Keep the same grab in progress when polling appends rows or slides the replay window.
export function resumeTime(previous, next, t, ended) {
  if (!previous.moves.length) return next.moves.length ? 0 : t;
  if (!next.moves.length) return 0;
  const anchor = previous.moves[clamp(Math.floor(t / period), 0, previous.moves.length - 1)];
  const index = next.moves.findIndex((move) => move.item.id === anchor.item.id);
  if (ended || index === -1) {
    // An expired or deleted anchor must not rewind the surviving history.
    return (
      next.moves.find(
        (move) =>
          move.created > anchor.created ||
          (move.created === anchor.created && move.item.id.localeCompare(anchor.item.id) > 0),
      )?.start ?? next.duration
    );
  }
  // The last launch may still be flying when a new row arrives.
  if (next.moves[index + 1] && t - anchor.start >= period) return next.moves[index + 1].start;
  return Math.min(next.duration, next.moves[index].start + (t - anchor.start));
}
export function frame(data, t) {
  const currentIndex = clamp(Math.floor(t / period), 0, data.moves.length - 1);
  const current = data.moves[currentIndex];
  if (!current) return { done: data.all, count: data.count, offset: 0, current: null, arrived: 0 };
  const arrived = data.moves.filter((x) => x.land <= t).length;
  const shift = clamp(t / period - 6, 0, Math.max(0, data.moves.length - 12));
  return {
    done: data.all,
    arrived,
    count: data.count,
    current,
    prev: data.moves[Math.max(0, currentIndex - 1)],
    phase: clamp((t - current.start) / period),
    offset: shift,
  };
}
export function dotColor(event) {
  return event ? colors[event.type] : "#283034";
}
