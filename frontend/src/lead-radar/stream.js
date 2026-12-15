// A deterministic public-comment fixture. The pre-roll supplies the counters at frame zero.
export const duration = 21,
  period = 0.7,
  flight = 2.63,
  beat = 0.025;
export const labels = ["高意向", "待复核", "普通互动"];
export const colors = ["#56ffcf", "#ff9288", "#ffe770"];
export const pink = "#ff327d";
export const clamp = (x, a = 0, b = 1) => Math.max(a, Math.min(b, x));
export const smooth = (x) => ((x = clamp(x)), x * x * (3 - 2 * x));
export const mix = (a, b, t) => a + (b - a) * t;
export const timecode = (t) => "00:" + String(Math.floor(clamp(t, 0, duration))).padStart(2, "0");
export function seed(n) {
  return () => {
    n = (Math.imul(n, 1664525) + 1013904223) >>> 0;
    return n / 4294967296;
  };
}
const rows = [
  ["普通电脑能跑吗？", "电脑", 1],
  ["怎么预约上门？", "上门", 0],
  ["企业部署怎么收费？", "部署", 0, "收费"],
  ["想看安装教程。", "教程", 2],
  ["这个方案支持离线吗？", "离线", 1],
  ["可以远程安装吗？", "远程", 0],
  ["有体验版吗？", "体验版", 1],
  ["支持多人协作吗？", "协作", 1],
  ["需要多大显存？", "显存", 1],
  ["能提供报价吗？", "报价", 0],
  ["私有化部署可以吗？", "部署", 0],
  ["有没有使用案例？", "案例", 2],
  ["可以先试用吗？", "试用", 1],
  ["期待下一期。", "下一期", 2],
  ["怎么安排演示？", "演示", 0],
  ["能导出高清成片吗？", "高清", 1],
  ["已经收藏了。", "收藏", 2],
  ["什么时候有直播？", "直播", 2],
  ["请发一份方案。", "方案", 0],
  ["这个剪辑好丝滑。", "剪辑", 2],
  ["想看完整流程。", "流程", 2],
  ["能接入知识库吗？", "知识库", 1],
  ["已经成功安装了。", "安装", 2],
  ["期待更新。", "更新", 2],
  ["可以帮忙调试吗？", "调试", 0],
  ["分享给同事了。", "分享", 2],
  ["等一个手机版。", "手机版", 2],
  ["我也来试试看。", "试试", 2],
  ["如何切换模型？", "模型", 1],
  ["讲得很清楚。", "清楚", 2],
  ["想看更多作品。", "作品", 2],
  ["支持中文配音吗？", "配音", 1],
  ["这个选题太棒了。", "选题", 2],
  ["我想了解套餐。", "套餐", 0],
  ["坐等下集。", "下集", 2],
  ["有横屏模板吗？", "横屏", 1],
  ["这段转场不错。", "转场", 2],
  ["学到了。", "学到", 2],
  ["可以批量处理吗？", "批量", 1],
  ["麻烦发个价格表。", "价格表", 0],
  ["字幕怎么改？", "字幕", 1],
  ["跟着做完了。", "做完", 2],
];
const visible = [4, 6, 8, 10, 8, 7, 6, 5, 3, 9, 1, 2, 4, 5, 6, 8, 9, 10, 11, 12, 13, 15, 16, 18, 19, 21, 23];
const pool = labels.map((_, n) => rows.filter((x) => x[2] === n));
const target = [18, 32, 78];
const toRow = ([text, key, type, other], i) => ({
  text,
  key,
  type,
  other,
  channel: i % 3 === 1 || i % 5 === 3 ? "小红书" : "抖音",
  id: i,
});
const simulation = Array.from({ length: 30 }, (_, k) => {
  const i = k - 3,
    row = i < 0 ? [7, 5, 3][k] : visible[i];
  const r = toRow(rows[row], row);
  return { ...r, id: 117 + k, row, i, start: i * period + beat, land: i * period + beat + flight };
});
const bag = target.flatMap((n, t) =>
  Array(n - simulation.filter((x) => x.type === t && x.land <= 8).length).fill(t),
);
const random = seed(63);
for (let i = bag.length - 1; i > 0; i--) {
  const j = Math.floor(random() * (i + 1));
  [bag[i], bag[j]] = [bag[j], bag[i]];
}
export const events = [
  ...bag.map((t, i) => ({
    ...toRow(pool[t][Math.floor(random() * pool[t].length)], i),
    land: -100 + i * 0.7,
  })),
  ...simulation,
];
export const list = rows.map((r, i) => toRow(r, i));
export function samples(filter) {
  if (!filter) return { all: events, moves: simulation, rows: list };
  const all = events.filter((x) => x.channel === filter);
  const feed = list.filter((e) => e.channel === filter);
  const moves = simulation
    .filter((e) => e.channel === filter)
    .map((e) => ({ ...e, row: feed.findIndex((q) => q.id === e.row) }));
  return { all, moves, rows: feed };
}
export const offset = (t) => (t < 11 ? 0 : Math.min(16, (t - 11) * 1.65));
export function moment(data, t) {
  const step = clamp(Math.floor((t - beat) / period), 0, 26);
  const count = [0, 0, 0],
    done = [];
  for (const e of data.all) {
    if (e.land > t) break;
    done.push(e);
    count[e.type]++;
  }
  let active = data.moves.length - 1;
  while (active > 0 && data.moves[active].start > t) active--;
  const current = data.moves[Math.max(0, active)],
    prev = data.moves[Math.max(0, active - 1)];
  const shift =
    data.all === events
      ? offset(t)
      : clamp(
          ((t - 10) * Math.max(0, data.rows.length - 14)) / 15,
          0,
          Math.min(current.row, Math.max(0, data.rows.length - 12)),
        );
  return { step, count, done, current, prev, phase: clamp((t - current.start) / period), offset: shift };
}
