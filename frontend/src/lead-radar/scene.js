import { automaton } from "./motion.js";
import { bins, excerpt } from "./records.js";
import body from "./assets/body.png";
import limbs from "./assets/limbs.png";

const { sin, cos, PI } = Math;
const tau = PI * 2;
const art = {};
for (const [key, url] of Object.entries({ body, limbs })) {
  const img = new Image();
  img.onload = () => {
    art[key] = img;
  };
  img.src = url;
}
function arc(c, x, y, r, a, b, stroke, width = 1) {
  c.strokeStyle = stroke;
  c.lineWidth = width;
  c.beginPath();
  c.arc(x, y, r, a, b);
  c.stroke();
}
function point(c, x, y, r, color) {
  c.fillStyle = color;
  c.beginPath();
  c.arc(x, y, r, 0, tau);
  c.fill();
}
const anchors = [
  [340, 97],
  [370, 191],
  [342, 288],
];
const color = "#60f4ef";

// Ring graduations are decoration. Only real records generate data paths.
export function paintWeb(canvas, rows, t, active, newKeys) {
  const c = canvas.getContext("2d");
  const W = canvas.width,
    H = canvas.height;
  c.setTransform(W / 640, 0, 0, H / 380, 0, 0);
  c.fillStyle = "#080b14";
  c.fillRect(0, 0, 640, 380);
  const glow = c.createRadialGradient(160, 180, 15, 160, 180, 310);
  glow.addColorStop(0, "#103039");
  glow.addColorStop(1, "#080b14");
  c.fillStyle = glow;
  c.fillRect(0, 0, 640, 380);
  const cx = 50,
    cy = 190;
  for (let i = 0; i < 10; i++) arc(c, cx, cy, 152 + 21 * i, -1.45, 1.45, "#25506380");
  for (let i = -65; i <= 65; i++) {
    const a = i * 0.012;
    const r = i % 5 === 0 ? 342 : 332;
    c.strokeStyle = i % 5 === 0 ? "#60dfdcd0" : "#459ba766";
    c.lineWidth = i % 5 === 0 ? 2 : 0.9;
    c.beginPath();
    c.moveTo(cx + 323 * cos(a), cy + 323 * sin(a));
    c.lineTo(cx + r * cos(a), cy + r * sin(a));
    c.stroke();
    if (i % 2 === 0) arc(c, cx, cy, 354, a, a + 0.009, i % 6 === 0 ? "#ff4f9c" : "#663353", 6);
  }
  // An idle lattice stays visible even for an empty inbox; it never contributes to counts.
  for (let i = 0; i < 44; i++) {
    const a = (i * tau) / 44;
    const b = a + 1.9 + 0.15 * sin(i);
    c.strokeStyle = "#3454607d";
    c.lineWidth = 0.72;
    c.beginPath();
    c.moveTo(124 + 192 * cos(a), 192 + 189 * sin(a));
    c.quadraticCurveTo(160, 147 + (i % 10) * 10, 120 + 229 * cos(b), 190 + 217 * sin(b));
    c.stroke();
  }
  c.font = '600 16px "Microsoft YaHei UI", sans-serif';
  c.textBaseline = "middle";
  for (let i = 0; i < rows.length; i++) {
    const { item, type } = rows[i],
      col = bins[type].color,
      [x, y] = anchors[type];
    const angle = i * 2.39996;
    const sx = 109 + cos(angle) * 190,
      sy = 183 + sin(angle) * 169;
    const by = sy + sin(angle * 2) * 78;
    c.beginPath();
    c.moveTo(sx, sy);
    c.bezierCurveTo(201, by, 244, y + (sy - y) * 0.5, x, y);
    c.strokeStyle = col + (i < 3 ? "dd" : "60");
    c.lineWidth = i < 3 ? 1.45 : 0.85;
    c.stroke();
    point(c, sx, sy, i < 3 ? 3.4 : 1.7, col);
    if (newKeys.has(item.id)) {
      const v = Math.min(1, t / 2.2),
        u = 1 - v;
      if (v < 1) {
        const X = sx * u ** 3 + 603 * u * u * v + 732 * u * v * v + x * v ** 3;
        const Y = sy * u ** 3 + 3 * by * u * u * v + 3 * (y + (sy - y) * 0.5) * u * v * v + y * v ** 3;
        c.shadowColor = col;
        c.shadowBlur = 12;
        point(c, X, Y, 4, "white");
        // Label only new arrivals. Older paths remain as context without replay.
        if (i < 3 && X > 10 && Y > 55 && Y < 315 && v < 0.85) {
          const tag = excerpt(item.text);
          const width = c.measureText(tag).width + 14;
          c.shadowBlur = 0;
          c.fillStyle = col;
          c.fillRect(X - width / 2, Y - 12, width, 24);
          c.fillStyle = "#060913";
          c.fillText(tag, X - width / 2 + 7, Y);
        }
        c.shadowBlur = 0;
      }
    }
  }
  anchors.forEach(([x, y], i) => {
    const col = bins[i].color;
    const latest = rows.find((r) => r.type === i);
    const label = latest ? excerpt(latest.item.text) : "";
    if (label) {
      const w = c.measureText(label).width + 13;
      c.fillStyle = col;
      c.fillRect(x - w - 15, y - 12, w, 24);
      c.fillStyle = "#07141b";
      c.fillText(label, x - w - 9, y);
    }
    arc(c, x, y, 7, 0, tau, col);
    if (latest) {
      c.shadowBlur = 10;
      c.shadowColor = col;
      point(c, x, y, 4, col);
      c.shadowBlur = 0;
    }
  });
  if (art.body && art.limbs) {
    const time = active ? t : 0;
    c.save();
    c.translate(161 + sin(time * 0.8) * 28, 208 + sin(time * 1.3) * 38);
    c.rotate(-0.27);
    c.scale(0.48, 0.48);
    c.translate(-534, -393);
    automaton(c, art, time, { x: 196, y: 210 }, { x: 250, y: 390 }, (time * 0.9) % 1);
    c.restore();
  }
  for (let j = 0; j < 3; j++) {
    const [x, y] = anchors[j];
    c.strokeStyle = bins[j].color + "8c";
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(x + 8, y);
    c.lineTo(420, y);
    c.stroke();
  }
}

export function animateWeb(canvas, read) {
  let handle,
    last = -1,
    elapsed = 0,
    marked = 0;
  let previousKey,
    keys = new Set(),
    arrivals = new Set(),
    stamp,
    signature;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const tick = (now) => {
    handle = requestAnimationFrame(tick);
    const s = read();
    if (
      document.hidden ||
      (s.paused &&
        previousKey === s.rows &&
        art.body &&
        art.limbs &&
        stamp?.startsWith(art.body.width + "/" + art.limbs.width + "/"))
    ) {
      last = now;
      return;
    }
    if (last >= 0 && now - last < 45) return;
    if (last >= 0) elapsed += (Math.min(150, now - last) * s.speed) / 1000;
    last = now;
    if (s.rows !== previousKey) {
      arrivals = new Set(
        keys.size || previousKey ? s.rows.filter((r) => !keys.has(r.item.id)).map((r) => r.item.id) : [],
      );
      keys = new Set(s.rows.map((r) => r.item.id));
      previousKey = s.rows;
      signature = s.rows.map((r) => r.type + r.item.id + r.item.text).join("|");
      if (arrivals.size) marked = elapsed;
    }
    const active = !s.paused && !reduced.matches && (s.busy || (arrivals.size && elapsed - marked < 2.3));
    const version = [art.body?.width, art.limbs?.width, signature, active].join("/");
    if (!active && version === stamp) return;
    stamp = version;
    paintWeb(canvas, s.rows, elapsed - marked, active, reduced.matches ? new Set() : arrivals);
  };
  handle = requestAnimationFrame(tick);
  return () => cancelAnimationFrame(handle);
}
