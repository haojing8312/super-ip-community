import { leg } from "../weaver/motion.js";
import { clamp, mix, smooth } from "../weaver/stream.js";

// World coordinates in the studio's 800 × 520 glass panel. No business data
// is read here. Silk and inspection stops are entirely inside the web.
const cycle = 11;
const tau = Math.PI * 2;
const path = [
  // seconds, thorax x / y, tilt
  [0, 250, 213, -0.12],
  [0.65, 260, 190, -0.2],
  [1.7, 333, 354, 0.25],
  [2.45, 232, 314, -0.2],
  [3.3, 307, 242, -0.13],
  [4.6, 379, 266, -0.03],
  [5.2, 359, 272, 0.1],
  [6.4, 394, 298, 0.22],
  [7.1, 356, 265, 0.07],
  [8.7, 228, 334, -0.24],
  [9.8, 316, 246, 0.12],
  [cycle, 250, 213, -0.12],
];
const pin = { x: 177, y: 94 };
const stops = [
  { x: 554, y: 151 },
  { x: 557, y: 374 },
];
const ramp = (t, a, b) => smooth((t - a) / (b - a));
const blend = (a, b, k) => ({ x: mix(a.x, b.x, k), y: mix(a.y, b.y, k) });

function position(t) {
  const next = path.findIndex((row) => row[0] > t);
  const a = path[next - 1],
    b = path[next];
  const k = ramp(t, a[0], b[0]);
  return { x: mix(a[1], b[1], k), y: mix(a[2], b[2], k), angle: mix(a[3], b[3], k) };
}

// The host smooths the mouse position. Let go after the pointer stops, even
// when it stays inside the canvas. A paused clock always returns the same pose.
export function patrolFrame(state, seconds, aim) {
  if (state.seconds === seconds) return state.pose;
  const dt = clamp(seconds - (state.seconds ?? seconds), 0, 0.12);
  state.seconds = seconds;
  if (aim && (!state.target || Math.hypot(aim.x - state.target.x, aim.y - state.target.y) > 3)) {
    state.target = { x: aim.x, y: aim.y };
    state.moved = seconds;
  }
  const tracking = aim && seconds - state.moved < 1.5;
  const follow = mix(state.follow ?? 0, tracking ? 1 : 0, 1 - Math.exp(-dt * (tracking ? 8 : 4)));
  state.follow = follow < 0.001 ? 0 : follow;

  const t = seconds % cycle;
  const pose = position(t);
  const target = state.target ?? pose;
  const cursor = { x: clamp(target.x, 48, 565), y: clamp(target.y, 100, 440) };
  const body = blend(pose, { x: clamp(cursor.x, 211, 391), y: clamp(cursor.y, 195, 345) }, state.follow);
  const phase = t * tau;
  body.y += 3 * Math.sin(phase);
  body.angle =
    mix(pose.angle, clamp((cursor.y - body.y) * 0.0018, -0.24, 0.24), state.follow) + 0.034 * Math.sin(phase);
  const cast = ramp(t, 0, 0.52) * (1 - ramp(t, 2.7, 3.28));
  const check = [
    ramp(t, 3.55, 4.45) * (1 - ramp(t, 5.15, 5.92)),
    ramp(t, 5.53, 6.23) * (1 - ramp(t, 7, 7.67)),
  ];
  // In stance, keep the foot planted on the strand. During the opposite half
  // of the gait, swing towards the next contact patch. Free the feet while hanging.
  const contact = [0, 0.5].map((offset) => {
    const stride = (t + offset) % 1;
    const center = (t - stride - 0.25 + cycle) % cycle;
    const plant = blend(position(center), position((center + 1) % cycle), smooth(stride * 2));
    const lock = (1 - cast) * (1 - state.follow);
    return { x: clamp(plant.x - pose.x, -34, 34) * lock, y: clamp(plant.y - pose.y, -32, 32) * lock };
  });
  const feet = [];
  for (const side of [-1, 1]) {
    for (let k = 0; k < 4; k++) {
      // Alternating tetrapods. The raised foot reaches forward as its
      // opposing partner bears the weight. Keep clear of the title and KPIs.
      const pair = (k + (side === 1 ? 1 : 0)) % 2;
      const beat = phase + pair * Math.PI;
      const lift = Math.max(0, Math.sin(beat));
      const x = [-171, -82, 37, 141][k] + contact[pair].x + 16 * Math.cos(beat) * cast;
      const y = side * ([116, 161, 151, 106][k] - 30 * lift) + contact[pair].y;
      let foot = {
        x: clamp(body.x + x - y * body.angle, 43, 565),
        y: clamp(body.y + y + x * body.angle, 100, 440),
      };
      const probe = k === 3 ? check[side === -1 ? 0 : 1] * (1 - state.follow) : 0;
      const node = stops[side === -1 ? 0 : 1];
      if (probe) foot = blend(foot, node, probe);
      feet.push({ side, k, beat, foot, probe, node });
    }
  }
  state.pose = { body, feet, cast: cast * (1 - state.follow), cursor, follow: state.follow, phase };
  return state.pose;
}

function thread(c, start, end, sag) {
  c.beginPath();
  c.moveTo(start.x, start.y);
  c.quadraticCurveTo((start.x + end.x) / 2, (start.y + end.y) / 2 + sag, end.x, end.y);
  c.stroke();
}
function glint(c, p, r) {
  c.beginPath();
  c.moveTo(p.x - r, p.y);
  c.lineTo(p.x + r, p.y);
  c.moveTo(p.x, p.y - r);
  c.lineTo(p.x, p.y + r);
  c.stroke();
  c.beginPath();
  c.arc(p.x, p.y, r * 0.33, 0, tau);
  c.fill();
}
function silk(c, { body, cast, feet, phase, cursor, follow }) {
  c.save();
  c.lineWidth = 1.6;
  c.strokeStyle = "#bffaff";
  c.fillStyle = "#fff";
  c.shadowColor = "#5cdfff";
  c.shadowBlur = 8;
  const abdomen = { x: body.x - 89 * Math.cos(body.angle), y: body.y - 89 * Math.sin(body.angle) };
  if (cast) {
    const tip = blend(abdomen, pin, cast);
    thread(c, abdomen, tip, cast * (1 - cast) * 130);
    glint(c, tip, 7 + 3 * Math.sin(phase));
  }
  if (follow) {
    c.globalAlpha = follow;
    thread(c, abdomen, cursor, 36 + 8 * Math.cos(phase));
    glint(c, cursor, 9);
  }
  for (const { node, foot, probe } of feet) {
    if (!probe) continue;
    c.globalAlpha = probe;
    thread(c, foot, node, 24 * (1 - probe));
    glint(c, node, 10 + 3 * Math.cos(phase * 2));
    // Flex the strands at the tip. No flashes or traces on the intent lanes.
    c.globalAlpha = probe * 0.56;
    c.lineWidth = 1;
    for (let j = 0; j < 6; j++) {
      const a = (j * tau) / 6;
      thread(
        c,
        node,
        { x: node.x + 48 * Math.cos(a), y: node.y + 48 * Math.sin(a) },
        6 * Math.sin(phase * 2),
      );
    }
  }
  c.restore();
}

export function drawPatrol(c, images, frame) {
  const { body, feet, phase } = frame;
  silk(c, frame);
  c.save();
  c.translate(body.x, body.y);
  c.rotate(body.angle);
  const cos = Math.cos(body.angle),
    sin = Math.sin(body.angle);
  for (const { side, k, foot, beat, probe } of feet) {
    const dx = foot.x - body.x,
      dy = foot.y - body.y;
    const to = { x: cos * dx + sin * dy, y: cos * dy - sin * dx };
    const root = { x: [-22, -12, 8, 21][k], y: side * [24, 31, 31, 24][k] };
    c.globalAlpha = k === 2 ? 0.85 : 1;
    leg(c, images.limbs, root, to, [35, -43, -30, 27][k] * side, side, beat, 0.91 + probe * 0.12);
  }
  c.globalAlpha = 1;
  const s = 0.12;
  c.drawImage(images.body, -1368 * s, -440 * s, 1751 * s, 898 * s);
  c.shadowColor = "#ff519f";
  c.shadowBlur = 14;
  c.fillStyle = "#fff1fb";
  c.beginPath();
  c.arc(-734 * s, 0, 3.4 + Math.sin(phase), 0, tau);
  c.fill();
  c.restore();
}
