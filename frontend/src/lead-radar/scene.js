import { frame, dotColor } from "./records.js";
import { weave, automaton, fly, pulses, targets } from "./motion.js";
import { colors, pink, clamp, moment, timecode, seed, smooth } from "./stream.js";
export const W = 1672,
  H = 941;
export const paper = "#f4f6f4",
  muted = "#a2a9aa",
  border = "#444e50",
  bg = "#070a0b";
const font = (sz, wt = 400) =>
  wt + " " + sz + 'px "Microsoft YaHei UI","Microsoft YaHei","Noto Sans SC",sans-serif';
const num = (sz, wt = 400) => wt + " " + sz + 'px "Segoe UI",sans-serif';
const counter = (sz) => "bold " + sz + 'px "Bahnschrift","Segoe UI",sans-serif';
function line(c, color, width, x, y, x1, y1) {
  c.strokeStyle = color;
  c.lineWidth = width;
  c.beginPath();
  c.moveTo(x, y);
  c.lineTo(x1, y1);
  c.stroke();
}
function label(c, message, x, y, f, color = paper, align = "left") {
  c.textBaseline = "middle";
  c.textAlign = align;
  c.fillStyle = color;
  c.font = f;
  c.fillText(message, x, y);
}
function dot(c, x, y, r, color) {
  c.beginPath();
  c.arc(x, y, r, 0, Math.PI * 2);
  c.fillStyle = color;
  c.fill();
}
const rowTop = 162,
  step = 42.5;
export const rowY = (i, shift) => rowTop + (i - shift) * step;
export const position = (x, y, w, h) => ({
  left: (x / W) * 100 + "%",
  top: (y / H) * 100 + "%",
  width: (w / W) * 100 + "%",
  height: (h / H) * 100 + "%",
});
function drawComment(c, row, i, y, focus, hover) {
  const start = 107,
    size = 25;
  c.font = font(size, 400);
  const pre = row.text.slice(0, row.text.indexOf(row.key));
  const tx = start + c.measureText(pre).width + 1;
  const w = c.measureText(row.key).width + 6;
  if (focus || hover) {
    const g = c.createLinearGradient(0, 0, 451, 0);
    g.addColorStop(0, focus ? "#371322" : "#1c2525");
    g.addColorStop(1, "#121d1f00");
    c.fillStyle = g;
    c.fillRect(0, y - 21, 450, 42);
  }
  label(c, String(i + 1).padStart(3, "0"), 40, y, num(19), focus ? "#d99eb9" : "#a6adad");
  label(c, pre, start, y, font(size, 400));
  c.fillStyle = focus ? pink : colors[0];
  c.fillRect(tx, y - 14, w, 29);
  label(c, row.key, tx + 3, y, font(size, 750), "#061310");
  let after = row.text.slice(pre.length + row.key.length),
    ex = tx + w + 3;
  if (row.other) {
    const [p, q] = after.split(row.other);
    label(c, p, ex, y, font(size, 500));
    ex += c.measureText(p).width + 2;
    const len = c.measureText(row.other).width + 6;
    c.fillStyle = colors[0];
    c.fillRect(ex, y - 14, len, 29);
    label(c, row.other, ex + 3, y, font(size, 750), "#08120d");
    ex += len + 2;
    after = q;
  }
  label(c, after, ex, y, font(size, 400));
  return { x: tx + w / 2, y, w };
}
function header(c, a, s) {
  line(c, border, 1, 0, 56.5, W, 56.5);
  c.save();
  c.beginPath();
  c.roundRect(34, 9, 37, 37, 7);
  c.clip();
  c.drawImage(a.logo, 34, 9, 37, 37);
  c.restore();
  label(c, "超级 IP", 90, 27, font(29, 800));
  line(c, "#b3b4ab", 1, 223, 14, 223, 42);
  label(c, "获客雷达", 249, 27, font(28, 650));
  for (const [i, l] of [..."CAPTURE"].entries()) label(c, l, 406 + i * 22, 29, num(19, 400), muted, "center");
}
function readout(c, a, m, t, s, data) {
  for (let i = 0; i < 3; i++) {
    const y = targets[i],
      color = colors[i],
      n = m.count[i];
    const last = data.moves
        .slice()
        .reverse()
        .find((e) => e.type === i && e.land <= t),
      age = last ? t - last.land : 10;
    const pulse = 1 - smooth(age / 0.39);
    if (s.hover === "lane" + i) {
      c.fillStyle = "#eef7ff08";
      c.fillRect(1332, y - 58, 333, 122);
    }
    c.drawImage(a["arrow" + i], 1335, y - 30, 31, 31);
    label(c, data.labels[i], 1374, y - 16, font(27, 750));
    c.fillStyle = color + "4c";
    c.fillRect(1340, y + 18, 180, 10);
    c.fillStyle = color;
    c.fillRect(1340, y + 18, (180 * n) / Math.max(1, m.done.length), 10);
    c.save();
    c.translate(1649, y + 9);
    c.scale(1 + pulse * 0.045, 1 + pulse * 0.045);
    if (pulse > 0.01) {
      c.shadowBlur = 18 * pulse;
      c.shadowColor = color;
    }
    label(c, String(n), 0, 0, counter(Math.min(100, 195 / String(n).length)), color, "right");
    c.restore();
  }
}
const noise = seed(657),
  samples = Array.from({ length: 200 }, () => noise());
function monitor(c, t, m, data) {
  const section = 718;
  c.fillStyle = "#080c0d";
  c.fillRect(0, section, W, H - section);
  line(c, border, 1, 0, section + 0.5, W, section + 0.5);
  for (const x of [588, 1118, 1468]) line(c, border, 1.2, x, 738, x, 837);
  const latest = m.done.at(-1);
  const ev = m.current;
  const airborne = data.moves.filter((x) => x.start <= t && x.land > t).reverse();
  const info = data.demo
    ? [
        ["识别评论意图", ev.other ? "「" + ev.key + "」「" + ev.other + "」" : ev.text, colors[0]],
        ["提取高价值关键词", airborne.length ? airborne.map((x) => x.key).join("、") : "本轮已完成", pink],
        ["路由至对应线索池", data.labels[latest.type] + "（+1）", colors[latest.type]],
      ]
    : [
        ["回放评论", ev.text, colors[0]],
        ["原始判定", ev.item.intent, colors[ev.type]],
        ["评论来源", ev.channel + " · " + ev.item.source, paper],
      ];
  for (let i = 0; i < 3; i++) {
    const y = 751 + i * 33.3;
    label(c, timecode(data.demo ? Math.max(t - 2 + i, 0) : ev.start), 42, y, num(18, 400), muted);
    const prefix = info[i][0] + "：";
    label(c, prefix, 139, y, font(20, 400));
    const sx = 139 + c.measureText(prefix).width + 5;
    c.save();
    c.font = font(20, 600);
    const sc = Math.min(1, (570 - sx) / c.measureText(info[i][1]).width);
    c.translate(sx, y);
    c.scale(sc, 1);
    label(c, info[i][1], 0, 0, font(20, 500), info[i][2]);
    c.restore();
  }
  const last = m.done.slice(-96);
  for (let j = 0; j < 96; j++) {
    const e = last[j % last.length],
      v = samples[j] + 0.11 * Math.cos(t * 4 + j);
    const color = data.demo
      ? e.type === 0
        ? pink
        : e.type === 1
          ? colors[0]
          : v > 0.85
            ? colors[0]
            : v > 0.65
              ? pink
              : "#3a4546"
      : dotColor(last[j]);
    const x = 622 + (j % 24) * 20.66,
      y = 751 + Math.floor(j / 24) * 20.6;
    c.globalAlpha = data.demo ? (v < 0.17 ? 0.42 : v < 0.31 ? 0.56 : 1) : 1;
    dot(c, x, y, 5.2, color);
  }
  c.globalAlpha = 1;
  const pts = [];
  if (!data.demo) {
    // Cumulative share of high-intent comments in the last 24 records, not a fabricated confidence score.
    let high = 0;
    const tail = last.slice(-24);
    label(c, "近 " + tail.length + " 条 · 高意向占比", 1153, 749, font(17), muted);
    tail.forEach((row, i) => {
      if (row.type === 0) high++;
      pts.push([1153 + (i * 295) / Math.max(1, tail.length - 1), 826 - (57 * high) / (i + 1)]);
    });
  } else
    for (let i = 0; i < 24; i++) {
      const j = clamp(m.done.length - 24 + i, 0, 199);
      const p = last.at(i - 24)?.type ?? 2;
      pts.push([1153 + i * 12.85, 811 - samples[j] * 38 - (2 - p) * 12 - 4 * Math.sin(t * 2 + i)]);
    }
  c.beginPath();
  for (const [x, y] of pts) c.lineTo(x, y);
  c.lineJoin = "round";
  c.strokeStyle = pink;
  c.lineWidth = 1.65;
  c.shadowColor = "#ff1177";
  c.shadowBlur = 6;
  c.stroke();
  c.shadowBlur = 0;
  c.lineTo(pts.at(-1)[0], 831);
  c.lineTo(1153, 831);
  c.closePath();
  const g = c.createLinearGradient(0, 747, 0, 831);
  g.addColorStop(0, "#ff116756");
  g.addColorStop(1, "#ff116700");
  c.fillStyle = g;
  c.fill();
  for (const [x, y] of pts) {
    dot(c, x, y, 3, pink);
    dot(c, x, y, 1.55, paper);
  }
  label(c, data.demo ? "已分析" : "评论总数", 1494, 751, font(22, 530));
  label(
    c,
    String(m.done.length),
    1640,
    804,
    counter(Math.min(76, 235 / String(m.done.length).length)),
    paper,
    "right",
  );
}
function transport(c, a, t, s, duration) {
  line(c, border, 1, 0, 854.5, W, 854.5);
  c.drawImage(s.playing ? a.pause : a.play, 37, 874, 42, 42);
  label(c, timecode(t) + "  /  " + timecode(duration), 108, 895, num(21, 500));
  c.lineCap = "round";
  line(c, "#394042", 7, 293, 894, 1522, 894);
  const x = 293 + (1229 * t) / duration;
  line(c, colors[0], 7, 293, 894, x, 894);
  dot(c, x, 894, s.hover === "progress" ? 11 : 8.6, colors[0]);
  c.lineCap = "butt";
  label(
    c,
    s.speed.toFixed(s.speed === 0.75 ? 2 : 1) + "×",
    1603,
    894,
    num(22),
    s.hover === "speed" ? colors[0] : paper,
    "right",
  );
  c.drawImage(a.chevron, 1623, 882, 25, 25);
}
export function render(c, assets, cache, data, t, state) {
  const m = data.demo ? moment(data, t) : frame(data, t);
  c.fillStyle = bg;
  c.fillRect(0, 0, W, H);
  header(c, assets, state);
  c.save();
  c.beginPath();
  c.rect(0, 57, W, 661);
  c.clip();
  c.drawImage(cache.canvas, 0, 0, W, H);
  pulses(c, cache.lines, t);
  label(c, "评论流", 41, 103, font(38, 830));
  label(c, "抖音", 198, 105, font(22), state.filter === "抖音" ? colors[0] : "#c5caca");
  label(c, "/", 256, 106, num(27, 900), pink);
  label(c, "小红书", 285, 105, font(22), state.filter === "小红书" ? colors[0] : "#c5caca");
  const max = data.rows.length;
  const area = (i) => {
    const row = data.rows[i],
      before = row.text.split(row.key)[0];
    c.font = font(25, 400);
    return { x: 111 + c.measureText(before).width + c.measureText(row.key).width / 2, y: rowY(i, m.offset) };
  };
  c.save();
  c.beginPath();
  c.rect(0, 136, 465, 514);
  c.clip();
  if (!m) {
    c.restore();
    c.restore();
    return null;
  }
  const active = area(m.current.row),
    prior = area(m.prev.row);
  for (let i = Math.floor(m.offset); i < Math.min(max, m.offset + 12); i++) {
    const y = rowY(i, m.offset),
      current = i === m.current.row;
    const p = drawComment(c, data.rows[i], i, y, current, state.hover === "row" + i);
    if (current) {
      c.drawImage(assets.pointer, 84, y - 12, 23, 24);
      for (let k = 0; k < 2; k++) {
        c.beginPath();
        c.ellipse(
          p.x,
          y,
          p.w * 0.6 + 7 + k * 3 + Math.cos(t * 8),
          21 + k * 3,
          k === 0 ? -0.14 : 0.09,
          0,
          Math.PI * 2,
        );
        c.strokeStyle = k ? "#ff77a585" : pink;
        c.lineWidth = 1.15;
        c.stroke();
      }
    }
  }
  c.restore();
  const { outlet } = automaton(c, assets, t, active, prior, m.phase);
  for (const e of data.moves) fly(c, e, t, outlet, font);
  readout(c, assets, m, t, state, data);
  c.restore();
  monitor(c, t, m, data);
  transport(c, assets, t, state, data.duration);
  return m;
}
export function prepare(canvas, scale = 1) {
  canvas.width = Math.round(W * scale);
  canvas.height = Math.round(H * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  return { canvas, lines: weave(ctx) };
}
