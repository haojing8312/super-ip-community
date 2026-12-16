import { automaton, fly, pickUp, weave, pulses, targets } from "../weaver/motion.js";
import { frame } from "../weaver/records.js";
import { colors, clamp } from "../weaver/stream.js";
import body from "../weaver/assets/body.png";
import limbs from "../weaver/assets/limbs.png";

const font = (n, weight = 700) => weight + " " + n + 'px "Microsoft YaHei UI",sans-serif';
export async function loadSpider() {
  const images = [body, limbs].map((url) => {
    const image = new Image();
    image.src = url;
    return image;
  });
  await Promise.all(images.map((i) => i.decode()));
  return { body: images[0], limbs: images[1] };
}
function network(ctx) {
  ctx.translate(-104, 5);
  ctx.scale(0.55, 0.625);
}
export function web() {
  const layer = document.createElement("canvas");
  layer.width = 1600;
  layer.height = 1040;
  const c = layer.getContext("2d");
  c.scale(2, 2);
  network(c);
  const lines = weave(c);
  return { lines, layer };
}
function excerpt(c, row) {
  const key = row.key;
  const [prefix] = row.text.split(key);
  const suffix = row.text.slice(prefix.length + key.length);
  c.save();
  c.font = font(22);
  c.textBaseline = "middle";
  const left = c.measureText(prefix).width;
  const width = c.measureText(key).width + 14;
  const length = left + width + c.measureText(suffix).width;
  const scale = Math.min(1, 239 / length);
  c.translate(24, 106);
  c.scale(scale, 1);
  c.fillStyle = "#071b31e8";
  c.strokeStyle = "#d2fffd99";
  c.lineWidth = 1.7;
  c.beginPath();
  c.roundRect(0, -24, length + 24, 48, 13);
  c.fill();
  c.stroke();
  c.fillStyle = "#f7ffff";
  c.fillText(prefix, 12, 0);
  c.fillText(suffix, left + width + 12, 0);
  c.fillStyle = "#ff4087";
  c.beginPath();
  c.roundRect(12 + left, -17, width, 34, 6);
  c.fill();
  c.fillStyle = "#121329";
  c.fillText(key, 19 + left, 0);
  c.restore();
  return { x: 24 + scale * (12 + left + width / 2), y: 106 };
}
function point(p) {
  return { x: (p.x + 215) / 0.82, y: (p.y - 44) / 0.82 };
}
export function drawRadar(c, images, cache, data, t, seconds, aim) {
  c.clearRect(0, 0, 800, 520);
  c.drawImage(cache.layer, 0, 0, 800, 520);
  const m = frame(data, t),
    active = m.current && t < data.duration;
  if (active) {
    c.save();
    network(c);
    pulses(c, cache.lines, t);
    for (const e of data.moves) {
      const age = t - e.land;
      if (age >= 0 && age < 0.5) {
        c.save();
        c.strokeStyle = colors[e.type];
        c.lineWidth = 4;
        c.globalAlpha = 1 - age * 2;
        c.beginPath();
        c.arc(1320, targets[e.type], 10 + age * 116, 0, 2 * Math.PI);
        c.stroke();
        c.restore();
      }
    }
    c.restore();
  }
  const anchor = active ? point(excerpt(c, m.current)) : null;
  c.save();
  c.translate(-215, 44);
  c.scale(0.82, 0.82);
  if (!active) {
    const x = aim?.x ?? 303 + Math.sin(seconds * 0.78) * 77;
    const y = aim?.y ?? 298 + Math.sin(seconds * 1.23) * 44;
    const idle = point({ x: clamp(x, 205, 421), y: clamp(y, 238, 344) });
    idle.angle = Math.sin(seconds * 1.13) * 0.105;
    automaton(c, images, seconds, idle, idle, (seconds * 1.25) % 1, idle);
    c.restore();
    if (aim) {
      c.beginPath();
      c.moveTo(clamp(x, 205, 421), clamp(y, 238, 344));
      c.quadraticCurveTo(x, y + 55, x, y);
      c.strokeStyle = "#95ffdfaa";
      c.lineWidth = 1.6;
      c.stroke();
    }
    return;
  }
  const pose = automaton(c, images, t, anchor, anchor, m.phase);
  pickUp(c, m.current, t, anchor, pose, font);
  c.restore();
  const source = { x: (pose.outlet.x * 0.82 - 215 + 104) / 0.55, y: (pose.outlet.y * 0.82 + 44 - 5) / 0.625 };
  c.save();
  network(c);
  for (const e of data.moves) fly(c, e, t, source, (n, w) => font(n * 1.31, w));
  c.restore();
}
