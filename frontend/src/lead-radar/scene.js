// The silk is background art. Only confirmed running jobs illuminate the orbit of a stage.
import { stages } from "./records";
const { sin, cos, PI } = Math;
const tau = PI * 2;
const lifts = [0.02, -0.09, 0.03, -0.06, 0.05, -0.035];
export function anchor(i) {
  return [(i + 0.5) / stages.length, 0.455 + lifts[i]];
}
function base(x) {
  const index = x * 6 - 0.5;
  const lo = Math.max(0, Math.min(4, Math.floor(index)));
  const t = index - lo;
  const f = t < 0 ? t : t > 1 ? t : 0.5 - 0.5 * cos(PI * t);
  return 0.455 + lifts[lo] + (lifts[lo + 1] - lifts[lo]) * f;
}
function band(c, w, h, t, n, thickness, phase, gradient) {
  c.strokeStyle = gradient;
  for (let k = 0; k < n; k++) {
    const u = k / (n - 1);
    const angle = phase + u * 1.9;
    c.beginPath();
    for (let i = 0; i <= 200; i++) {
      const x = i / 200,
        dist = x * 6 - 0.5;
      const swell = Math.abs(sin(PI * dist));
      const a = cos(dist * 2.04 + angle + 0.56 * t),
        b = sin(dist * 1.8 + phase - 0.37 * t + u * 2.6);
      const amp = (0.045 + 0.94 * swell) * thickness;
      const y = base(x) + amp * (0.53 * a + 0.38 * b + (u - 0.5) * cos(dist * 2.78 + 0.41 * t + phase));
      c.lineTo(x * w, y * h);
    }
    c.lineWidth = k % 12 === 0 ? 1.15 : 0.6;
    c.globalAlpha = (k % 12 === 0 ? 0.41 : 0.095) + 0.045 * sin(5 * u + t + phase);
    c.stroke();
  }
  c.globalAlpha = 1;
}
function ambient(c, w, h) {
  const gradient = c.createLinearGradient(0, 0, w, 0);
  for (let i = 0; i < 6; i++) {
    const [u, v] = anchor(i),
      color = stages[i].hue;
    const x = u * w,
      y = v * h,
      r = Math.min(w / 6.4, h * 0.69);
    const light = c.createRadialGradient(x, y, 0, x, y, r);
    light.addColorStop(0, color + "4a");
    light.addColorStop(0.43, color + "1b");
    light.addColorStop(1, color + "00");
    c.fillStyle = light;
    c.fillRect(x - r, y - r, 2 * r, 2 * r);
    gradient.addColorStop(u, color);
  }
  return gradient;
}
function paint(c, w, h, t, activity, still) {
  c.clearRect(0, 0, w, h);
  const gradient = ambient(c, w, h);
  c.save();
  c.globalCompositeOperation = "lighter";
  band(c, w, h, t, 48, 0.163, 0.4, gradient);
  band(c, w, h, t, 37, 0.134, 3.35, gradient);
  band(c, w, h, t, 16, 0.245, 1.96, gradient);
  for (let i = 0; i < 6; i++) {
    const [u, v] = anchor(i),
      x = u * w,
      y = v * h,
      active = activity[i],
      r = Math.min(w * 0.046, h * 0.169);
    const color = stages[i].hue;
    c.save();
    c.translate(x, y);
    for (let k = 0; k < 3; k++) {
      c.beginPath();
      c.ellipse(0, 0, r * (1.1 + 0.11 * k), r * (0.94 + 0.05 * k), 0.57 * k + t * 0.095, 0, tau);
      c.strokeStyle = color + (active ? "87" : "30");
      c.lineWidth = 0.8;
      c.stroke();
    }
    if (active) {
      c.strokeStyle = color;
      c.shadowBlur = 10;
      c.shadowColor = color;
      const a = still ? 0 : t * 2;
      c.beginPath();
      c.arc(0, 0, r * 1.24, a, a + 1.6);
      c.lineWidth = 2;
      c.stroke();
      c.beginPath();
      c.arc(r * 1.24 * cos(a + 1.6), r * 1.24 * sin(a + 1.6), 3, 0, tau);
      c.fillStyle = color;
      c.fill();
    }
    c.restore();
  }
  c.restore();
}
export function mountArt(canvas, getState) {
  const ctx = canvas.getContext("2d");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let raf,
    last = 0,
    t = 0,
    prior = "",
    dirty = true,
    visible = !document.hidden;
  let w = 0,
    h = 0;
  const measure = () => {
    const box = canvas.getBoundingClientRect();
    w = box.width;
    h = box.height;
    const ratio = Math.min(1.6, devicePixelRatio);
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    dirty = true;
  };
  const visibility = () => {
    visible = !document.hidden;
    last = 0;
  };
  const draw = (ms) => {
    raf = requestAnimationFrame(draw);
    const { frozen, running } = getState();
    if (!visible || !w || !h) {
      last = 0;
      return;
    }
    const tag = running.join("");
    const staticFrame = frozen || motion.matches;
    if (staticFrame && !dirty && tag === prior) {
      last = 0;
      return;
    }
    if (!dirty && ms - last < 40) return;
    if (last && !staticFrame) t += Math.min(100, ms - last) / 1000;
    paint(ctx, w, h, t, running, motion.matches);
    prior = tag;
    last = ms;
    dirty = false;
  };
  const obs = new ResizeObserver(measure);
  obs.observe(canvas);
  measure();
  document.addEventListener("visibilitychange", visibility);
  raf = requestAnimationFrame(draw);
  return () => {
    obs.disconnect();
    cancelAnimationFrame(raf);
    document.removeEventListener("visibilitychange", visibility);
  };
}
