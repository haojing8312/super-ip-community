import { samples, labels, period, flight, clamp, colors } from "./stream.js";

export const liveLabels = ["高意向", "中低·待判", "互动·无关"];
const bucket = { 高意向: 0, 中意向: 1, 低意向: 1, 待判断: 1, 普通互动: 2, 无关: 2 };
const names = { douyin: "抖音", xhs: "小红书" };
const maxReplay = 26;

// The tag is a visual excerpt of the comment. It never changes the saved verdict.
export function snippet(raw) {
  const content =
    String(raw || "")
      .replace(/\s+/gu, " ")
      .trim() || "未记录正文";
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
export function records(input, platform, account, demo) {
  if (demo) return { ...samples(channelName(platform)), demo: true, labels, duration: 21 };
  const selected = input.filter(
    (x) =>
      (!platform || platform === x.platform) &&
      (!account || (account === ":local" ? !x.binding : x.binding === account)),
  );
  const all = selected
    .map((item) => ({
      item,
      channel: channelName(item.platform),
      type: bucket[item.intent] ?? 1,
      created: Date.parse(item.created_at) || 0,
    }))
    .sort((a, b) => a.created - b.created || a.item.id.localeCompare(b.item.id));
  const count = [0, 0, 0];
  for (const e of all) count[e.type]++;
  const moves = all
    .slice(-maxReplay)
    .map((e, i) => ({
      ...e,
      ...snippet(e.item.text),
      row: i,
      i,
      start: period * i,
      land: period * i + flight,
    }));
  const end = Math.ceil((moves.at(-1)?.land || 0) + 0.45);
  return { all, count, rows: moves, moves, labels: liveLabels, demo: false, duration: end };
}
export function frame(data, t) {
  const currentIndex = clamp(Math.floor(t / period), 0, data.moves.length - 1);
  const current = data.moves[currentIndex];
  if (!current) return null;
  const shift = clamp(t / period - 6, 0, Math.max(0, data.moves.length - 12));
  return {
    done: data.all,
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
