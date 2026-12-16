// Local geometry for the illustrated sets. All motion comes from four pausable clocks.
const { sin, cos, PI } = Math;
const turn = 2 * PI;
const wave = (t) => (1 + sin(t)) * 0.5;
const ease = (t) => {
  t = Math.max(0, Math.min(1, t));
  return t * t * (3 - 2 * t);
};
function windowed(t, a, b, fade) {
  return ease((t - a) / fade) * ease((b - t) / fade);
}
function colorRamp(c, x, y, u, v, ...colors) {
  const g = c.createLinearGradient(x, y, u, v);
  colors.forEach((color, i) => g.addColorStop(i / (colors.length - 1), color));
  return g;
}
function oval(c, x, y, u, v, color) {
  c.beginPath();
  c.ellipse(x, y, u, v, 0, 0, turn);
  c.fillStyle = color;
  c.fill();
}
function halo(c, x, y, r, color) {
  const g = c.createRadialGradient(x, y, 0, x, y, r);
  g.addColorStop(0, color);
  g.addColorStop(1, color.slice(0, 7) + "00");
  c.fillStyle = g;
  c.fillRect(x - r, y - r, 2 * r, 2 * r);
}
function path(c, points, color, w) {
  c.beginPath();
  for (let i = 0; i < points.length; i += 2) c.lineTo(points[i], points[i + 1]);
  if (w) {
    c.strokeStyle = color;
    c.lineWidth = w;
    c.stroke();
  } else {
    c.closePath();
    c.fillStyle = color;
    c.fill();
  }
}
function star(c, x, y, r, color) {
  const a = r * 0.24;
  path(
    c,
    [x, y - r, x + a, y - a, x + r, y, x + a, y + a, x, y + r, x - a, y + a, x - r, y, x - a, y - a],
    color,
  );
}
function eyes(c, x, y, t, tilt, dist, look) {
  c.save();
  c.translate(x, y);
  c.rotate(tilt);
  const blink = windowed(t % 4.3, 3.8, 4.04, 0.1);
  const smile = windowed(t % 8.1, 1.8, 3.0, 0.19);
  const glance = 2.8 * sin(2.1 * t) * look;
  const w = dist * 0.5 + 5.6;
  c.beginPath();
  c.roundRect(-w - 4, -10, w * 2 + 8, 20, 9);
  c.fillStyle = colorRamp(c, 0, -10, 0, 10, "#172041", "#041429", "#141737");
  c.fill();
  for (const sign of [-1, 1]) {
    const u = glance + sign * dist * 0.5;
    const h = (1 - blink) * 5.4;
    halo(c, u, 0, 10, "#19fceb78");
    if (smile > 0.35) {
      c.beginPath();
      c.moveTo(u - 4, 1);
      c.quadraticCurveTo(u, -8 * smile, u + 4, 1);
      c.strokeStyle = "#58fff8";
      c.lineWidth = 2.7;
      c.stroke();
    } else {
      oval(c, u, 0, 3.9, h + 1, "#24f7fd");
      oval(c, u - 1, -h * 0.4, 1.7, h * 0.36, "#f0ffff");
    }
  }
  c.restore();
}
// Lit porcelain sleeves with a mechanical brass coupling at the moving joint.
function joint(c, x, y, r, metal = false) {
  const g = c.createRadialGradient(x - r * 0.4, y - r * 0.53, 0.3, x, y, r);
  const stops = metal ? ["#fff9d9", "#ffce73", "#994827"] : ["#fffcf5", "#ebdcf1", "#9573a0"];
  stops.forEach((col, i) => g.addColorStop(i * 0.5, col));
  oval(c, x, y, r, r, g);
}
function sleeve(c, x, y, ex, ey, r) {
  const dx = ex - x,
    dy = ey - y,
    d = Math.hypot(dx, dy) || 1;
  const qx = (dy / d) * r,
    qy = (-dx / d) * r;
  const paint = colorRamp(
    c,
    x + qx,
    y + qy,
    x - qx,
    y - qy,
    "#ffca85",
    "#fff8e6",
    "#efe1f3",
    "#ad8fad",
    "#784767",
  );
  path(c, [x, y, ex, ey], "#66324d85", r * 2 + 1.5);
  path(c, [x, y, ex, ey], paint, r * 2);
}
function arm(c, x, y, hx, hy, direction, r) {
  // Two equal-length links; the elbow stays on the outside of the wrist path.
  const d = Math.hypot(hx - x, hy - y) || 1;
  const l = Math.max(16, r * 2.96);
  const k = (direction * Math.sqrt(Math.max(0, l * l - d * d * 0.25))) / d;
  const ex = (x + hx) * 0.5 + (hy - y) * k,
    ey = (y + hy) * 0.5 - (hx - x) * k;
  sleeve(c, x, y, ex, ey, r);
  joint(c, ex, ey, r + 0.8, true);
  sleeve(c, ex, ey, hx, hy, r * 0.86);
  joint(c, hx, hy, r * 0.85, true);
  joint(c, hx + 1, hy - 1, r * 0.87);
}
function steam(c, x, y, t) {
  c.save();
  for (let i = 0; i < 3; i++) {
    const p = (t * 0.51 + i / 3) % 1;
    const fx = x + sin(t * 3 + i * 2) * 3,
      fy = y - 4 - 35 * p;
    c.globalAlpha = sin(p * PI) * 0.55;
    c.beginPath();
    c.moveTo(fx, fy);
    c.bezierCurveTo(fx - 8, fy - 8, fx + 9, fy - 12, fx, fy - 20);
    c.strokeStyle = "#fff7e9";
    c.lineWidth = 1.4 + p * 2;
    c.stroke();
  }
  c.restore();
}
function artSet(c, t, busy) {
  // Desk lamp slowly turns, sweeping its cone across the sketches and tablet.
  const glow = wave(t * 1.7);
  const beam = colorRamp(c, 195, 317, 212, 480, "#fff8ce80", "#ffe79830", "#ffce7500");
  const drift = 24 * sin(t * 1.4);
  path(c, [180, 338, 229, 316, 354 + drift, 445, 167 + drift, 502], beam);
  halo(c, 201, 329, 55 + glow * 60, "#fff5a87a");
  const x = 352 + 21 * sin(t * 1.9),
    y = 398 + 13 * sin(t * 3.8);
  c.save();
  path(c, [320, 362, 396, 370, 367, 434, 296, 423], "#fcefffea");
  c.clip();
  const ink = busy ? "#9e46e8" : "#bf78e9";
  halo(c, x, y, 34, "#94faffb0");
  c.beginPath();
  for (let i = 0; i <= 28; i++) {
    const s = t - i * 0.034;
    c.lineTo(352 + 21 * sin(s * 1.9), 398 + 13 * sin(s * 3.8));
  }
  c.strokeStyle = ink;
  c.lineWidth = 2.6;
  c.stroke();
  for (let i = 0; i < 4; i++) star(c, 324 + i * 17, 377 + i * 1.8, 2 + wave(t * 4 - i) * 3, ink);
  c.restore();
  eyes(c, 296, 389, t, -0.15, 17, 1);
  const hx = 317 + 6.7 * sin(t * 1.9),
    hy = 418 + 6 * sin(3.8 * t);
  arm(c, 282, 422, hx, hy, -1, 7.6);
  path(c, [hx - 7, hy + 5, x, y], "#54264a", 4);
  path(c, [hx, hy, x, y], "#ffb654", 2.8);
  joint(c, hx, hy, 5);
  star(c, x, y, 5.5 + wave(t * 5) * 3, "#ffffff");
  halo(c, x, y, 13, "#fffadbcc");
}
function voiceBooth(c, t, busy) {
  eyes(c, 659, 362, t * 0.87, -0.12, 15, 1);
  const ear = windowed(t % 5.8, 1.4, 4.5, 0.7);
  const hx = 625 - 15 * ear,
    hy = 416 - 36 * ear + 3 * cos(t * 3);
  arm(c, 621, 400, hx, hy, 1, 5.7);
  joint(c, hx - 2, hy - 2, 5.2);
  // The earpiece catches the light as the singer checks the monitor mix.
  const pulse = wave(3 * t);
  halo(c, 604, 365, 20 + 14 * pulse, "#ffc43487");
  c.strokeStyle = "#fff5ba";
  c.lineWidth = 1.7;
  c.beginPath();
  c.ellipse(604, 365, 10, 13, -0.14, t * 3, t * 3 + 4.5);
  c.stroke();
  if (busy) {
    const x = 676 + 5 * sin(t * 2.8),
      y = 398 + 8 * sin(t * 4);
    arm(c, 654, 396, x, y, -1, 5.2);
    for (let j = 0; j < 3; j++) {
      const size = 4 + ((t * 16 + j * 4) % 12);
      c.beginPath();
      c.arc(675, 369, size, -0.72, 0.72);
      c.strokeStyle = "#fff9b9d6";
      c.lineWidth = 1.25;
      c.stroke();
    }
  }
  // A low-amplitude violet idle visual; high-amplitude bars follow real voice activity.
  c.save();
  c.transform(1, 0.045, 0, 1, 736, 315);
  c.fillStyle = colorRamp(c, 0, -24, 0, 24, "#332246", "#6b3784", "#342351");
  c.fillRect(0, -23, 58, 47);
  halo(c, 29, 0, 33, "#cf6cff99");
  for (let i = 0; i < 17; i++) {
    const height = busy
      ? 3 + 16 * wave(t * 10 + i * 0.8) * wave(t * 7 + i * 1.3)
      : 2 + 11 * wave(t * 3.4 - i * 0.47) * (1 - Math.abs(i - 8) / 10);
    path(c, [2 + 3.35 * i, -height, 2 + 3.35 * i, height], i % 3 ? "#f1aeff" : "#ffefff", 2.2);
  }
  c.restore();
  for (let i = 0; i < 3; i++) {
    const p = (t * 0.43 + i / 3) % 1;
    const x = 706 + p * 16 + 6 * sin(p * 7),
      y = 351 - 70 * p;
    c.save();
    c.globalAlpha = sin(p * PI);
    c.translate(x, y);
    c.rotate(0.18 * sin(t * 3 + i));
    const color = i === 1 ? "#8cfff2" : "#ffdaa4";
    halo(c, 0, -3, 15, "#ff9ffd7a");
    oval(c, -3, 0, 4.4, 3.1, color);
    path(c, [1, 0, 1, -13, 6, -9], color, 2.1);
    c.restore();
  }
  steam(c, 766, 396, t);
}
function cameraSet(c, t, busy) {
  eyes(c, 339, 590, t * 0.92, -0.12, 19, -1);
  const q = wave(t * 1.6 + 0.3);
  const x = 302 - 15 * q,
    y = 636 - 31 * q;
  arm(c, 313, 630, x, y, -1, 6);
  c.save();
  c.translate(x, y);
  c.rotate(-0.45 + 0.72 * wave(t * 6));
  if (busy) {
    // Clapper and hinge only appear while a capture task really exists.
    c.fillStyle = "#1d1a36";
    c.fillRect(-25, -19, 42, 24);
    path(c, [-24, -12, 16, -12], "#fffbdf", 2);
    path(c, [-19, -7, 2, -7], "#f6e5d4", 1.35);
    c.translate(-25, -19);
    c.rotate(-0.48 * ease(1.3 * sin(t * 3)));
    path(c, [0, -2, 41, -2], "#171731", 6);
    for (let i = 4; i < 40; i += 9) path(c, [i, 0, i + 3, -4], "#fff8d7", 4);
  } else {
    // A small friendly wave from the free hand.
    for (let j = 0; j < 3; j++)
      path(c, [j * 4 - 5, -4, j * 5 - 7, -11 - Math.abs(j % 2) * 3], "#ffedd9", 4);
    joint(c, -1, 0, 7);
    joint(c, 5, -1, 3.6);
  }
  c.restore();
  halo(c, 224, 564, 46 + 69 * q, "#ffe6a66f");
  halo(c, 224, 564, 120, "#ff9d5257");
  c.save();
  c.transform(1, -0.1, 0, 1, 410, 592);
  c.fillStyle = "#233966";
  c.fillRect(0, 0, 26, 23);
  const light = busy ? "#ff695d" : "#63e6ff";
  c.strokeStyle = light;
  c.lineWidth = 1.6;
  c.beginPath();
  c.arc(13, 11, 6 + q * 4, t, t + 5);
  c.stroke();
  path(c, [11, 7, 11, 15, 17, 11], light);
  c.restore();
  halo(c, 423, 602, 28, busy ? "#ff85795c" : "#4ae1ff6c");
  steam(c, 92, 649, t + 0.7);
}
function landscape(c, t) {
  // Procedural miniature landscape on the central monitor.
  c.save();
  c.transform(1, 0.04, 0, 1, 645, 515);
  const dusk = wave(t * 0.88);
  c.fillStyle = colorRamp(c, 0, 0, 0, 48, "#343691", "#b66ce9", "#ffbc7d", "#743e88");
  c.fillRect(0, 0, 76, 48);
  c.beginPath();
  c.rect(0, 0, 76, 48);
  c.clip();
  const x = 40 + 24 * cos(t * 0.42),
    y = 14 + 17 * dusk;
  halo(c, x, y, 33, "#ffad5ec0");
  oval(c, x, y, 7, 7, "#ffedb2");
  for (let i = 0; i < 3; i++) {
    const p = (t * (i + 1) * 4 + 37 * i) % 117;
    path(c, [p - 33, 9 + i * 6, p - 12, 9 + i * 6], "#fff5eb96", 1.7);
  }
  for (let i = 0; i < 3; i++) {
    const points = [0, 48];
    for (let j = 0; j <= 76; j += 2) {
      const p = j + t * (4 + i * 5);
      points.push(j, 29 + i * 6 + sin(p * 0.15) * 4 + sin(p * 0.33) * 2);
    }
    points.push(76, 48);
    path(c, points, ["#a175c1", "#684997", "#282859"][i]);
  }
  c.restore();
}
function editSet(c, t, busy) {
  landscape(c, t);
  const p = wave(t * 1.8);
  halo(c, 550, 573, 48 + p * 29, "#8fa3ff74");
  halo(c, 726, 605, 54, "#59e4ff47");
  c.save();
  c.transform(1, 0.105, 0, 1, 666, 579);
  for (let i = 0; i < 4; i++) {
    const w = 69 + 26 * sin(t * 1.9 - i);
    const color = ["#af93ff", "#ff9bdd", "#71efff", "#8affe6"][i];
    path(c, [1, 5 + i * 7, w, 5 + i * 7], color, 3);
  }
  const cursor = busy ? 102 * ((t * 0.35) % 1) : 7 + 91 * p;
  path(c, [cursor, 0, cursor, 34], "#fff9cf", 1.8);
  path(c, [cursor - 3, 0, cursor + 3, 0, cursor, 5], "#fff6d8");
  c.restore();
  const x = 655 + 9 * p,
    y = 637 + 3 * sin(t * 7);
  arm(c, 628, 647, x, y, -1, 6.5);
  joint(c, x + 3, y - 1, 5.8);
  c.save();
  c.translate(636, 611);
  c.scale(0.82, 1);
  for (let i = 0; i < 2; i++) {
    c.beginPath();
    c.arc(0, 0, 14, i * PI + t * 2, i * PI + t * 2 + 2.35);
    c.strokeStyle = i ? "#cb94ff" : "#5dfaf3";
    c.lineWidth = 2.4;
    c.stroke();
  }
  c.restore();
  halo(c, 636, 611, 35, "#a060ff6d");
  for (let i = 0; i < 8; i++) {
    const x = 524 + 4.3 * i,
      y = 619 - 0.49 * i;
    path(c, [x, y, x, y - 3 - 12 * wave(4 * t + i * 0.85)], i < 4 ? "#8ef3ff" : "#d29aff", 2);
  }
}
export function drawRoom(c, clocks, busy) {
  c.clearRect(0, 250, 820, 480);
  c.lineCap = "round";
  c.lineJoin = "round";
  artSet(c, clocks[0], busy[0]);
  voiceBooth(c, clocks[1], busy[1]);
  cameraSet(c, clocks[2], busy[2]);
  editSet(c, clocks[3], busy[3]);
}
