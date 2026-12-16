import { drawPatrol, patrolFrame } from "../studio/patrol.js";
import { frame, dotColor } from "./records.js";
import { weave, automaton, fly, pulses, targets, pickUp } from "./motion.js";
import { colors, pink, clamp, timecode, smooth } from "./stream.js";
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
  const after = row.text.slice(pre.length + row.key.length),
    ex = tx + w + 3;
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
        .slice(s.first)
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
function monitor(c, t, m, data, first) {
  const section = 718;
  c.fillStyle = "#080c0d";
  c.fillRect(0, section, W, H - section);
  line(c, border, 1, 0, section + 0.5, W, section + 0.5);
  for (const x of [588, 1118, 1468]) line(c, border, 1.2, x, 738, x, 837);
  const ev = m.current;
  const airborne = data.moves
    .slice(first)
    .filter((x) => x.launch <= t && x.land > t)
    .reverse();
  const info = ev
    ? [
        ["评论摘录", ev.text, colors[0]],
        [
          t >= data.duration ? "最后词条" : "抓取词条",
          airborne.length ? airborne.map((x) => x.key).join("、") : ev.key,
          pink,
        ],
        ["原始判定", ev.item.intent + " · " + ev.channel, colors[ev.type]],
      ]
    : [];
  if (!ev) {
    label(c, "等待评论", 42, 767, font(24, 600), paper);
    label(c, data.all.length ? "当前记录缺少正文" : "当前范围还没有记录", 42, 808, font(20), muted);
  }
  for (let i = 0; i < info.length; i++) {
    const y = 751 + i * 33.3;
    label(c, timecode(ev.start), 42, y, num(18, 400), muted);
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
    const color = dotColor(last[j]);
    const x = 622 + (j % 24) * 20.66,
      y = 751 + Math.floor(j / 24) * 20.6;

    dot(c, x, y, 5.2, color);
  }
  c.globalAlpha = 1;
  const pts = [];
  if (last.length) {
    // Cumulative share of high-intent comments in the last 24 records, not a fabricated confidence score.
    let high = 0;
    const tail = last.slice(-24);
    label(c, "近 " + tail.length + " 条 · 高意向占比", 1153, 749, font(17), muted);
    tail.forEach((row, i) => {
      if (row.type === 0) high++;
      pts.push([1153 + (i * 295) / Math.max(1, tail.length - 1), 826 - (57 * high) / (i + 1)]);
    });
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
  } else label(c, "暂无高意向趋势", 1290, 787, font(20), muted, "center");
  label(c, "评论总数", 1494, 751, font(22, 530));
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
  label(c, "回放", 37, 894, font(22, 600), s.hover === "restart" ? paper : colors[0]);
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
  const m = frame(data, t);
  c.fillStyle = bg;
  c.fillRect(0, 0, W, H);
  header(c, assets, state);
  c.save();
  c.beginPath();
  c.rect(0, 57, W, 661);
  c.clip();
  c.drawImage(cache.canvas, 0, 0, W, H);
  const active = m.current && t < data.duration;
  if (active) pulses(c, cache.lines, t);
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
  if (!m.current) {
    c.restore();
    label(c, data.all.length ? "暂无可抓取的正文" : "还没有评论", 50, 296, font(36, 650));
    label(c, "采集或导入后，蜘蛛会逐条抓词。", 50, 350, font(22), muted);
    label(c, "也可以切换平台或账号。", 50, 390, font(22), muted);
  } else {
    for (let i = Math.floor(m.offset); i < Math.min(max, m.offset + 12); i++) {
      const y = rowY(i, m.offset),
        current = active && i === m.current.row;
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
  }
  if (active) {
    const focus = area(m.current.row),
      prior = area(m.prev.row);
    const pose = automaton(c, assets, t, focus, prior, m.phase);
    pickUp(c, m.current, t, focus, pose, font);
    for (const e of data.moves.slice(state.first)) fly(c, e, t, pose.outlet, font);
  } else {
    c.save();
    c.translate(450, 26);
    c.scale(1.4, 1.4);
    const cursor = state.aim && { x: (state.aim.x - 450) / 1.4, y: (state.aim.y - 26) / 1.4 };
    drawPatrol(c, assets, patrolFrame(state.patrol, state.seconds, cursor));
    c.restore();
  }
  readout(c, assets, m, t, state, data);
  c.restore();

  monitor(c, t, m, data, state.first);
  if (!m.current) {
    line(c, border, 1, 0, 854.5, W, 854.5);
    label(c, "移动指针或轻触蛛网，让蜘蛛跟随", 42, 895, font(22), muted);
    label(c, "等待新评论", 1616, 895, font(21), colors[0], "right");
    return m;
  }
  const caption = active
    ? "本轮落点  " + Math.max(0, m.arrived - state.first) + " / " + (data.moves.length - state.first)
    : "回放结束 · 等待新评论";
  label(c, caption, 1628, 673, font(19, 500), muted, "right");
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
