// The watch spider is idle unless the collector is running or new records arrive.
const sin = Math.sin,
  cos = Math.cos,
  pi = Math.PI;
const clamp = (x, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, x));
const smooth = (x) => ((x = clamp(x)), x * x * (3 - 2 * x));
const mix = (a, b, p) => a + (b - a) * p;
function halo(c, x, y, r, color, intensity) {
  c.save();
  c.globalAlpha *= intensity;
  const g = c.createRadialGradient(x, y, 0, x, y, r);
  g.addColorStop(0, color);
  g.addColorStop(1, color + "00");
  c.fillStyle = g;
  c.fillRect(x - r, y - r, 2 * r, 2 * r);
  c.restore();
}
const segments = [
  [372, 140, 792, 158, 79, 79, 634],
  [176, 452, 1184, 130, 64, 65, 1056],
  [158, 760, 1224, 128, 63, 64, 1151],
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
function leg(c, img, root, foot, bend, sign, gait, w) {
  const d = Math.hypot(foot.x - root.x, foot.y - root.y);
  const dx = (foot.x - root.x) / d,
    dy = (foot.y - root.y) / d;
  const off = bend * (0.78 + 0.18 * sin(gait)) * Math.min(1, d / 154);
  // A knee and wrist along the bowed leg. Telescoping stroke stays bounded.
  const knee = point(root.x + dx * d * 0.37 - dy * off, root.y + dy * d * 0.37 + dx * off);
  const wrist = point(
    root.x + dx * d * 0.7 - dy * off * 0.83 + cos(gait) * 6,
    root.y + dy * d * 0.7 + dx * off * 0.83 + sign * sin(gait) * 4,
  );
  bone(c, img, 2, wrist, foot, 11 * w);
  bone(c, img, 1, knee, wrist, 17 * w);
  bone(c, img, 0, root, knee, 20 * w);
}
export function automaton(c, assets, t, focus, last, phase) {
  const u = smooth((phase - 0.01) / 0.41),
    fy = mix(last.y, focus.y, u),
    fx = mix(last.x, focus.x, u);
  const reach = smooth(phase / 0.34) * (1 - smooth((phase - 0.68) / 0.32));
  const beat = Math.pow(0.5 + 0.5 * cos((phase - 0.4) * 2 * pi), 6);
  const cy = 389 + 53 * sin((t - 6) * 0.73) + 11 * sin(2.4 * t);
  const cx = 562 + 14 * sin(t * 1.34) + 14 * cos(t * 1.96);
  const theta = 0.068 * sin(t * 1.53) - 0.03;
  const grip = clamp((cy - fy) / 78, -1, 1);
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
      let p = point([-35, -17, 14, 35][k], side * [16, 38, 38, 16][k]);
      let dest = point(
        [-197, -107, -12, 199][k] + 18 * cos(gait),
        side * ([150, 254, 244, 139][k] - 21 * step) + 9 * sin(t * 3 + k),
      );
      const amount = smooth((-grip * side + 0.45) / 1.31);
      if (k === 0) {
        const aim = toLocal(point(Math.max(fx + 47, 331) + 46 * (1 - reach), fy + (1 - reach) * side * 21));
        dest.x = mix(dest.x, aim.x, amount);
        dest.y = mix(dest.y, aim.y, amount);
      }
      if (k === 3) dest = toLocal(side < 0 ? outlet : lower);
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
        side * [mix(38, -76, amount), -37, -19, 21][k],
        side,
        gait,
        k === 0 ? 1.03 : 1.16,
      );
    }
  }
  c.globalAlpha = 1;
  const s = 0.162;
  c.drawImage(assets.body, -1380 * s, -426 * s, 1836 * s, 856 * s);
  halo(c, -419 * s, 0, 27 + beat * 35, "#ff005f", 0.32 + 0.67 * beat);
  halo(c, -419 * s, 0, 5 + beat * 8, "#fff0ff", 0.64);
  c.restore();
}
