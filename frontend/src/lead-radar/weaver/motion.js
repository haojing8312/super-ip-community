import { smooth, clamp, mix, colors, pink, seed, flight } from "./stream.js";
const sin = Math.sin,
  cos = Math.cos,
  pi = Math.PI;
function path(c, stroke, w, x, y, a, b, d, e, u, v) {
  c.beginPath();
  c.moveTo(x, y);
  c.bezierCurveTo(a, b, d, e, u, v);
  c.strokeStyle = stroke;
  c.lineWidth = w;
  c.stroke();
}
const at = (i, a, b, c, d) => {
  const r = 1 - i;
  return a * r * r * r + 3 * b * r * r * i + 3 * c * r * i * i + d * i * i * i;
};
function halo(c, x, y, r, color, alpha = 1) {
  c.save();
  c.globalAlpha *= alpha;
  c.globalCompositeOperation = "lighter";
  const g = c.createRadialGradient(x, y, 0, x, y, r);
  g.addColorStop(0, color);
  g.addColorStop(0.22, color + "77");
  g.addColorStop(1, color + "00");
  c.fillStyle = g;
  c.fillRect(x - r, y - r, 2 * r, 2 * r);
  c.restore();
}
export const targets = [170, 372, 573];
const loom = (x) => 1240 + 47 * ((x - 368) / 320) ** 2;
// The physical strands are cached at display resolution; pulses move on the same cubic splines.
export function weave(c) {
  const random = seed(703),
    traces = [];
  c.save();
  for (let j = 0; j < 6; j++) {
    const y0 = [134, 211, 360, 635, 780, 980][j],
      scatter = 200 + random() * 240;
    for (let k = 0; k < 92; k++) {
      const h = k / 92;
      const y = y0 + sin(h * 7 + j) * 170 - random() * 38;
      const dy = (j % 2 ? 1 : -1) * scatter;
      const x = 295 + random() * 390;
      path(
        c,
        "rgba(174,198,201," + (0.039 + random() * 0.11) + ")",
        0.55 + random() * 0.36,
        x,
        y,
        680 + h * 180,
        y + dy * (1.3 - h),
        900 + h * 90,
        520 + dy * sin(h * 5 + j),
        980 + random() * 255,
        1000 * h - 165,
      );
    }
  }
  for (let i = 0; i < 216; i++) {
    let v = i / 215;
    const y = 70 + v * 689;
    path(
      c,
      "rgba(184,208,222," + (0.04 + random() * 0.082) + ")",
      0.62,
      400 + random() * 120,
      y + sin(v * 16) * 88,
      725 + v * 253,
      320 + sin(v * 15) * 320,
      838 + v * 70,
      850 - v * 900,
      1010 + random() * 110,
      y - 94,
    );
  }
  for (let i = 0; i < 145; i++) {
    let f = i / 144,
      u = 720 + f * 545;
    path(
      c,
      "rgba(177,199,212," + (0.065 + random() * 0.15) + ")",
      0.66,
      u - 70 + random() * 50,
      0,
      u + 80 + 42 * sin(f * 21),
      275,
      u - 84,
      420,
      u - 12 + random() * 86,
      789,
    );
  }
  for (let i = 0; i <= 124; i++) {
    const y = 32 + 5.7 * i,
      x = loom(y);
    const lane = y < 269 ? 0 : y < 463 ? 1 : 2,
      color = colors[lane],
      ty = targets[lane];
    const y0 = y + (y - 380) * 0.56 + sin(i / 12) * 29;
    const a = 815 + random() * 104,
      b = 1095 + random() * 58;
    const active = i % 4 === 1 || random() < 0.055;
    path(
      c,
      active ? color + "b8" : "#b1ced23b",
      active ? 1.1 : 0.55,
      a,
      y0,
      1025,
      y + sin(i * 0.1) * 38,
      b,
      y,
      x,
      y,
    );
    path(c, active ? color + "9d" : "#adc3cb26", active ? 0.93 : 0.5, x, y, x + 37, y, 1274, ty, 1320, ty);
    if (active) {
      traces.push({ a, b, y0, y, x, ty, lane, i, s: random() });
      c.fillStyle = color;
      c.fillRect(x - 2.3, y - 2.3, 4.6, 4.6);
      c.fillStyle = color + "80";
      c.fillRect(a - 1.7, y0 - 1.7, 3.4, 3.4);
    }
  }
  path(c, "#adc7d43d", 1, 1287, 56, 1227, 245, 1217, 528, 1290, 718);
  for (const [i, y] of targets.entries()) {
    halo(c, 1320, y, 22, colors[i], 0.44);
    c.fillStyle = colors[i];
    c.fillRect(1316, y - 4, 8, 8);
  }
  c.restore();
  return traces;
}
export function pulses(c, lines, t) {
  for (const l of lines) {
    let u = (l.s + t * (0.26 + 0.03 * (l.i % 5))) % 1;
    const x = u <= 0.8 ? at(u / 0.8, l.a, 1025, l.b, l.x) : at((u - 0.8) * 5, l.x, l.x + 37, 1274, 1320);
    const y =
      u <= 0.8
        ? at(u / 0.8, l.y0, l.y + sin(l.i * 0.1) * 38, l.y, l.y)
        : at((u - 0.8) * 5, l.y, l.y, l.ty, l.ty);
    c.fillStyle = colors[l.lane];
    c.globalAlpha = 0.33 + 0.55 * sin(u * pi);
    c.fillRect(x - 1.4, y - 1.4, 2.8, 2.8);
    if (l.i % 3 === 0) halo(c, x, y, 7, colors[l.lane], 0.45);
  }
  c.globalAlpha = 1;
}
// The shoulder, elbow, wrist and foot are articulated independently; each motor
// follows a phase-shifted gait. The closest two feet lock to the selected word.
const segments = [
  [336, 137, 864, 193, 93, 96, 678],
  [80, 465, 1376, 110, 54, 55, 1268],
  [32, 708, 1472, 196, 99, 99, 1341],
];
function bone(c, img, j, p, q, width) {
  const [x, y, w, h, hx, hy, len] = segments[j];
  const dx = q.x - p.x,
    dy = q.y - p.y,
    sx = Math.hypot(dx, dy) / len,
    sy = width / h;
  c.save();
  c.translate(p.x, p.y);
  c.rotate(Math.atan2(dy, dx));
  c.drawImage(img, x, y, w, h, -hx * sx, -hy * sy, w * sx, h * sy);
  c.restore();
}
function point(x, y) {
  return { x, y };
}
export function leg(c, img, root, foot, bend, sign, gait, w) {
  const d = Math.max(1, Math.hypot(foot.x - root.x, foot.y - root.y));
  const dx = (foot.x - root.x) / d,
    dy = (foot.y - root.y) / d;
  const off = bend * (0.78 + 0.18 * sin(gait)) * Math.min(1, d / 154);
  // A knee and wrist along the bowed leg. Telescoping stroke stays bounded.
  const knee = point(root.x + dx * d * 0.37 - dy * off, root.y + dy * d * 0.37 + dx * off);
  const wrist = point(
    root.x + dx * d * 0.7 - dy * off * 0.83 + cos(gait) * 6,
    root.y + dy * d * 0.7 + dx * off * 0.83 + sign * sin(gait) * 4,
  );
  bone(c, img, 2, wrist, foot, 13 * w);
  bone(c, img, 1, knee, wrist, 12 * w);
  bone(c, img, 0, root, knee, 18 * w);
}
export function automaton(c, assets, t, focus, last, phase, idle = null) {
  const u = smooth((phase - 0.01) / 0.41),
    fy = mix(last.y, focus.y, u),
    fx = mix(last.x, focus.x, u);
  const reach = smooth(phase / 0.34) * (1 - smooth((phase - 0.68) / 0.32));
  const beat = Math.pow(0.5 + 0.5 * cos((phase - 0.4) * 2 * pi), 6);
  const cy = idle?.y ?? 387 + (fy - 390) * 0.37 + 12 * sin(2.4 * t);
  const cx = idle?.x ?? 567 + 19 * sin(t * 1.34) + 12 * cos(t * 1.96) - 12 * reach;
  const theta = idle ? idle.angle : 0.085 * sin(t * 1.53) - 0.045;
  const grip = clamp((cy - fy) / 47, -1, 1);
  const outlet = point(cx + 188 + 8 * sin(t * 5), cy - 130 - 10 * sin(t * 3) + 10 * beat);
  const lower = point(cx + 195 + sin(t * 4) * 18, cy + 157 + cos(4 * t) * 22);
  c.save();
  c.translate(cx, cy);
  c.rotate(theta);
  const toLocal = (p) =>
    point(
      (p.x - cx) * cos(theta) + (p.y - cy) * sin(theta),
      (p.y - cy) * cos(theta) - (p.x - cx) * sin(theta),
    );
  // Alternating pairs plant, pivot, and lift. Art is rigid at each pivot.
  for (const side of [-1, 1]) {
    const phaseShift = side > 0 ? pi : 0;
    for (const k of [1, 2, 0, 3]) {
      const gait = t * 4.4 + phaseShift + k * pi + sin(k * 3 + t);
      const step = Math.max(0, sin(gait));
      let p = point([-23, -9, 9, 24][k], side * [30, 37, 37, 30][k]);
      let dest = point(
        [-180, -96, 44, 187][k] + 18 * cos(gait),
        side * ([155, 223, 206, 131][k] - 21 * step) + 9 * sin(t * 3 + k),
      );
      const amount = idle ? 0 : smooth((-grip * side + 0.45) / 1.31);
      if (k === 0 && !idle) {
        const aim = toLocal(point(Math.max(fx + 47, 331) + 46 * (1 - reach), fy + (1 - reach) * side * 21));
        dest.x = mix(dest.x, aim.x, amount);
        dest.y = mix(dest.y, aim.y, amount);
      }
      if (k === 3 && !idle) dest = toLocal(side < 0 ? outlet : lower);
      if (idle) {
        dest.x += 25 * sin(gait);
        dest.y -= step * side * 22;
      }
      if (k === 1) {
        dest.y = side * Math.min(Math.abs(dest.y), side > 0 ? 697 - cy : cy - 95);
        dest.x += 26 * sin(gait / 2);
      }
      if (k === 2) dest.y = side * Math.min(Math.abs(dest.y), side > 0 ? 694 - cy : cy - 82);
      c.globalAlpha = k === 2 ? 0.83 : 1;
      leg(
        c,
        assets.limbs,
        p,
        dest,
        side * [mix(36, -70, amount), -62, -49, 38][k],
        side,
        gait,
        k === 0 ? 1.03 : 1.16,
      );
    }
  }
  c.globalAlpha = 1;
  const s = 0.145;
  c.drawImage(assets.body, -1368 * s, -440 * s, 1751 * s, 898 * s);
  halo(c, -734 * s, 0, 27 + beat * 35, "#ff005f", 0.32 + 0.67 * beat);
  halo(c, -734 * s, 0, 5 + beat * 8, "#fff0ff", 0.64);
  c.restore();
  if (idle) return { outlet, cy, cx };
  // Capture filament is anchored to the same text run as the actual comment.
  c.save();
  c.globalAlpha = 0.45 + 0.5 * reach;
  path(c, pink, 1.4, focus.x, focus.y, focus.x + 94, focus.y - 24, cx - 152, cy - 118, cx - 106, cy);
  halo(c, focus.x + 26, focus.y, 12 + reach * 12, pink, 0.75);
  const phase2 = smooth((phase - 0.32) / 0.54);
  if (phase2 > 0 && phase2 < 1)
    halo(
      c,
      at(phase2, focus.x, focus.x + 94, cx - 152, cx - 106),
      at(phase2, focus.y, focus.y - 24, cy - 118, cy),
      17,
      pink,
      0.95,
    );
  const kick = smooth((phase - 0.4) / 0.5);
  path(c, "#ff236c88", 1.2, cx - 106, cy, cx + 80, cy, cx + 90, outlet.y, outlet.x, outlet.y);
  halo(
    c,
    at(kick, cx - 67, cx + 80, cx + 90, outlet.x),
    at(kick, cy, cy, outlet.y, outlet.y),
    13,
    pink,
    0.72,
  );
  halo(c, outlet.x, outlet.y, 13 + beat * 17, pink, 0.86);
  c.restore();
  return { outlet, cy, cx };
}
export function fly(c, e, t, outlet, font) {
  const u = (t - e.launch) / flight;
  if (u < 0 || u > 1.095) return;
  const v = clamp(u),
    y1 = targets[e.type],
    end = 1320;
  if (u >= 1) {
    halo(c, end, y1, 48, colors[e.type], 1 - (u - 1) * 10);
    return;
  }
  const ox = outlet.x,
    oy = outlet.y;
  const a = 881,
    b = 1102,
    ay = oy - 108 + (e.type === 2 ? 56 : 0),
    by = 259 + e.type * 89 + ((e.i % 3) - 1) * 39;
  const x = at(v, ox, a, b, end),
    y = at(v, oy, ay, by, y1);
  c.save();
  const opacity = 0.24 + 0.45 * (1 - v);
  path(c, "rgba(255,41,121," + opacity + ")", 1.85, ox, oy, a, ay, b, by, end, y1);
  path(c, "rgba(255,60,125,.28)", 0.8, ox, oy - 2, a + 19, ay - 37, b, by + 8, end, y1);
  c.shadowColor = pink;
  c.shadowBlur = 9;
  c.lineWidth = 2.3;
  c.strokeStyle = "#ff93bb";
  c.beginPath();
  for (let j = 0; j <= 13; j++) {
    let track = Math.max(0, v - 0.22 * (1 - j / 13));
    c.lineTo(at(track, ox, a, b, end), at(track, oy, ay, by, y1));
  }
  c.stroke();
  c.shadowBlur = 0;
  const jitter = seed(433 + e.i * 745);
  for (let j = 0; j < 22; j++) {
    let p = clamp(v - (jitter() - 0.12) * 0.21),
      dx = at(p, ox, a, b, end),
      dy = at(p, oy, ay, by, y1);
    const r = 1.5 + jitter() * 5;
    c.fillStyle = pink;
    c.globalAlpha = jitter() * 0.7 + 0.21;
    c.fillRect(dx + jitter() * 19 - 8, dy + (jitter() - 0.5) * 57, r, r);
  }
  const k = (1.09 - 0.25 * v) * (0.18 + 0.82 * smooth(v / 0.075)) * (1 - smooth((v - 0.86) / 0.14));
  c.globalAlpha = 1;
  c.translate(x, y);
  const rot = Math.atan2(at(v + 0.01, oy, ay, by, y1) - y, at(v + 0.01, ox, a, b, end) - x);
  c.rotate(clamp(rot * 0.49, -0.23, 0.19) + 0.052 * sin(t * 5 + e.i));
  c.scale(k, k);
  c.font = font(30, 850);
  c.textAlign = "center";
  c.textBaseline = "middle";
  const w = c.measureText(e.key).width + 22;
  c.fillStyle = pink;
  c.shadowColor = "#ff1167";
  c.shadowBlur = 19;
  c.beginPath();
  c.roundRect(-w / 2, -21, w, 42, 6);
  c.fill();
  c.shadowBlur = 0;
  c.fillStyle = "#0c0d12";
  c.fillText(e.key, 0, 0);
  c.restore();
}

// Extract a copy of the highlighted word, pull it into the gem and
// pass it to the opposite leg before the outgoing classification flight.
export function pickUp(c, event, t, from, pose, font) {
  const u = (t - event.start) / (event.launch - event.start);
  if (u <= 0.22 || u >= 1) return;
  const { cx, cy, outlet } = pose;
  const p = smooth((u - 0.22) / 0.78);
  const x = at(p, from.x, cx - 181, cx - 45, outlet.x);
  const y = at(p, from.y, from.y - 18, cy + 30, outlet.y);
  c.save();
  c.translate(x, y);
  c.rotate(-0.12 * sin(p * pi));
  const scale = 0.78 + 0.19 * sin(p * pi);
  c.scale(scale, scale);
  c.font = font(28, 750);
  c.textAlign = "center";
  c.textBaseline = "middle";
  const w = c.measureText(event.key).width + 16;
  c.shadowColor = pink;
  c.shadowBlur = 15;
  c.fillStyle = pink;
  c.beginPath();
  c.roundRect(-w / 2, -19, w, 38, 5);
  c.fill();
  c.shadowBlur = 0;
  c.fillStyle = "#111320";
  c.fillText(event.key, 0, 0);
  c.restore();
}
